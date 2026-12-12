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
use chrono::Utc;
use clap::Parser;

use crate::{
    cli::{Cli, Command, configured_output},
    clients::{
        glue::{DEFAULT_DATABASE, ManifestTable},
        influx::Influx,
        s3::Archive,
    },
    datasets::{PUBLISHED_DATASET_NAME, semi_hourly_prices},
    workflows::{export, rebuild, sync},
};

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();
    // Refuses to run unless datasets.json describes the prices as floorist exports them.
    let dataset = semi_hourly_prices()?;
    match cli.command {
        Some(Command::Sync {
            target,
            from,
            to,
            lag_minutes,
        }) => {
            let cutoff = match to {
                Some(cutoff) => cutoff,
                None => sync::scheduled_cutoff(Utc::now(), lag_minutes, dataset.interval_seconds)?,
            };
            let output = configured_output(target.output)?;
            let source = Influx::from_env(dataset)?;
            let (archive, aws) = Archive::connect(output).await?;
            sync::run(
                &source,
                &archive,
                from,
                cutoff,
                target.batch_days,
                target.partition_period,
            )
            .await?;
            publish(&archive, &aws, false).await?;
        }

        Some(Command::Rebuild {
            target,
            release,
            from,
            to,
        }) => {
            let output = configured_output(target.output)?;
            let source = Influx::from_env(dataset)?;
            let (archive, aws) = Archive::connect(output).await?;
            rebuild::run(
                &source,
                &archive,
                release,
                from..to,
                target.batch_days,
                target.partition_period,
            )
            .await?;
            publish(&archive, &aws, false).await?;
        }
        Some(Command::PublishManifests { output }) => {
            let (archive, aws) = Archive::connect(configured_output(output)?).await?;
            publish(&archive, &aws, true).await?;
        }
        None => {
            let (window, output) = cli::prepare_export(cli.from, cli.to, cli.output)?;
            let source = Influx::from_env(dataset)?;
            export::run(&source, window, &output).await?;
        }
    }
    Ok(())
}

async fn publish(archive: &Archive, aws: &SdkConfig, require_table: bool) -> Result<()> {
    let (database, require_table) = match env::var("FLOORIST_ATHENA_DATABASE") {
        Ok(database) => (database, true),
        Err(env::VarError::NotPresent) => (DEFAULT_DATABASE.to_owned(), require_table),
        Err(error) => return Err(error).context("read FLOORIST_ATHENA_DATABASE"),
    };
    let publisher = ManifestTable::new(database.clone(), aws)?;
    if !release::publication::publish_manifests(archive, &publisher).await? {
        let message = format!(
            "Glue table {database}.{PUBLISHED_DATASET_NAME} is missing or points to a different archive"
        );
        ensure!(!require_table, "{message}");
        println!("{message}. Published the S3 archive.");
    }
    Ok(())
}
