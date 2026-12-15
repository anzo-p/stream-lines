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
        glue::{DEFAULT_DATABASE, ManifestTable, TableDefinition},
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
            let cutoff = match to {
                Some(cutoff) => cutoff,
                None => sync::scheduled_cutoff(Utc::now(), lag_minutes, dataset.interval_seconds)?,
            };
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
        }

        Some(Command::Rebuild {
            target,
            release,
            from,
            to,
        }) => {
            let output = configured_output(target.output)?;
            let source = Influx::from_env(dataset).await?;
            let (archive, aws) = Archive::connect(output, &table).await?;
            rebuild::run(
                &source,
                &archive,
                release,
                from..to,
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

async fn publish(
    archive: &Archive,
    aws: &SdkConfig,
    definition: TableDefinition,
    require_table: bool,
) -> Result<()> {
    let (database, require_table) = match env::var("FLOORIST_ATHENA_DATABASE") {
        Ok(database) => (database, true),
        Err(env::VarError::NotPresent) => (DEFAULT_DATABASE.to_owned(), require_table),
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
