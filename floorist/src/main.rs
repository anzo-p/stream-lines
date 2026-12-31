mod cli;
mod clients;
mod datasets;
mod parquet;
mod partition;
mod release;
mod workflows;

use std::env;

use anyhow::{Context, Result, ensure};
use aws_config::SdkConfig;
use chrono::{TimeDelta, Utc};
use clap::Parser;

use crate::{
    cli::{Cli, Command, configured_output},
    clients::{
        glue::{ManifestTable, TableDefinition},
        influx::Influx,
        s3::Archive,
    },
    datasets::Dataset,
    workflows::{export, rebuild, sync},
};

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();
    // Refuses to run unless datasets.json describes the dataset as floorist exports it.
    let dataset = Dataset::load(cli.dataset_id()?)?;
    let table = dataset.table.clone();
    let definition = TableDefinition::new(&dataset)?;
    let period = dataset.partition_period;
    match cli.command {
        Some(Command::Sync {
            target,
            from,
            to,
            lag_minutes,
            settle_days,
        }) => {
            let cutoff = sync::cutoff(to, Utc::now(), lag_minutes, &dataset)?;
            let output = configured_output(target.output)?;
            let source = Influx::from_env(dataset).await?;
            let (archive, aws) = Archive::connect(output, &table).await?;
            sync::run(
                &source,
                &archive,
                from,
                cutoff,
                TimeDelta::days(settle_days.into()),
                target.batch_days,
                period,
            )
            .await?;
            publish(&archive, &aws, definition, false).await?;
            remove_superseded(&archive).await;
        }

        Some(Command::Rebuild {
            target,
            release,
            from,
            to,
        }) => {
            let latest_cutoff = sync::latest_cutoff(Utc::now(), &dataset)?;
            let output = configured_output(target.output)?;
            let source = Influx::from_env(dataset).await?;
            let (archive, aws) = Archive::connect(output, &table).await?;
            rebuild::run(
                &source,
                &archive,
                release,
                from..to,
                latest_cutoff,
                target.batch_days,
                period,
            )
            .await?;
            publish(&archive, &aws, definition, false).await?;
        }
        Some(Command::PublishManifests { output, .. }) => {
            let (archive, aws) = Archive::connect(configured_output(output)?, &table).await?;
            publish(&archive, &aws, definition, true).await?;
        }
        None => {
            let (window, output) = cli::prepare_export(cli.from, cli.to, cli.output, &table)?;
            let source = Influx::from_env(dataset).await?;
            export::run(&source, window, &output).await?;
        }
    }
    Ok(())
}

async fn remove_superseded(archive: &Archive) {
    match release::prune::run(archive, Utc::now()).await {
        Ok(0) => {}
        Ok(removed) => println!("removed {removed} superseded files"),
        Err(error) => eprintln!("could not remove superseded files: {error:#}"),
    }
}

async fn publish(
    archive: &Archive,
    aws: &SdkConfig,
    definition: TableDefinition,
    require_table: bool,
) -> Result<()> {
    let (database, require_table) = match env::var("FLOORIST_ATHENA_DATABASE") {
        Ok(database) => (database, true),
        Err(env::VarError::NotPresent) => (definition.database().to_owned(), require_table),
        Err(error) => return Err(error).context("read FLOORIST_ATHENA_DATABASE"),
    };
    let table = definition.name().to_owned();
    let publisher = ManifestTable::new(database.clone(), definition, aws)?;
    if !release::publication::publish_manifests(archive, &publisher).await? {
        let message = format!("Glue table {database}.{table} reads a different archive");
        ensure!(!require_table, "{message}");
        println!("{message}. Published the S3 archive.");
    }
    Ok(())
}
