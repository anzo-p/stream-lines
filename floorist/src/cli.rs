use std::{env, ops::Range};

use anyhow::{Context, Result, ensure};
use chrono::{DateTime, TimeDelta, Utc};
use clap::{Args, Parser, Subcommand};

use crate::parquet::Destination;

#[derive(Parser)]
#[command(
    version,
    about = "Export datasets from InfluxDB to Parquet for Athena",
    subcommand_negates_reqs = true,
    args_conflicts_with_subcommands = true
)]
pub(crate) struct Cli {
    #[command(subcommand)]
    pub(crate) command: Option<Command>,

    /// Dataset id in protocol/datasets/datasets.json, for example securities-semi-hourly-prices.
    #[arg(long, required = true)]
    pub(crate) dataset: Option<String>,

    /// Inclusive start, as an RFC 3339 timestamp.
    #[arg(long, required = true)]
    pub(crate) from: Option<DateTime<Utc>>,

    /// Exclusive stop, as an RFC 3339 timestamp.
    #[arg(long, required = true)]
    pub(crate) to: Option<DateTime<Utc>>,

    /// Local file, S3 Parquet key, or S3 staging prefix. Defaults to FLOORIST_OUTPUT.
    #[arg(long)]
    pub(crate) output: Option<Destination>,
}

#[derive(Subcommand)]
pub(crate) enum Command {
    /// Catch up to the cutoff and refresh the unfinished partition.
    Sync {
        #[command(flatten)]
        target: Target,

        /// First timestamp to export on an empty destination.
        #[arg(long)]
        from: Option<DateTime<Utc>>,

        /// Exclusive source cutoff. Defaults to the last completed aggregation boundary after applying the lag.
        /// A dataset that includes the session in progress ends with the interval in progress instead.
        #[arg(long)]
        to: Option<DateTime<Utc>>,

        /// Minutes to stay behind the current time when --to is omitted.
        #[arg(long, default_value_t = 120)]
        lag_minutes: u32,

        /// Days before the cutoff in which the source may still change. Partitions that end
        /// within them are exported again on every sync.
        #[arg(long, default_value_t = 2)]
        settle_days: u32,
    },

    /// Replay history into a new release, then publish it in one step.
    Rebuild {
        #[command(flatten)]
        target: Target,

        /// Release name. Floorist appends the UTC date (YYYYMMDD) to new names.
        /// Use the printed release ID and the original dates to resume.
        #[arg(long)]
        release: String,

        /// Inclusive start of the full history.
        #[arg(long)]
        from: DateTime<Utc>,

        /// Exclusive cutoff of the full history. No later than now, or than the end of the interval in
        /// progress for a dataset that includes the session in progress.
        #[arg(long)]
        to: DateTime<Utc>,
    },

    /// Publish Athena partition manifests from the active checkpoint.
    PublishManifests {
        /// Dataset id in protocol/datasets/datasets.json.
        #[arg(long)]
        dataset: String,

        /// Managed S3 prefix. Defaults to FLOORIST_OUTPUT.
        #[arg(long)]
        output: Option<Destination>,
    },
}

#[derive(Args)]
pub(crate) struct Target {
    /// Dataset id in protocol/datasets/datasets.json, for example securities-semi-hourly-prices.
    #[arg(long)]
    pub(crate) dataset: String,

    /// Managed S3 prefix, for example s3://bucket/parquet. Defaults to FLOORIST_OUTPUT.
    #[arg(long)]
    pub(crate) output: Option<Destination>,

    /// Maximum days in one InfluxDB read.
    #[arg(long, default_value_t = 7, value_parser = clap::value_parser!(u32).range(1..=31))]
    pub(crate) batch_days: u32,
}

impl Cli {
    /// The dataset the command works on.
    pub(crate) fn dataset_id(&self) -> Result<&str> {
        match &self.command {
            Some(Command::Sync { target, .. } | Command::Rebuild { target, .. }) => {
                Ok(&target.dataset)
            }
            Some(Command::PublishManifests { dataset, .. }) => Ok(dataset),
            None => self.dataset.as_deref().context("provide --dataset"),
        }
    }
}

pub(crate) fn configured_output(output: Option<Destination>) -> Result<Destination> {
    match output {
        Some(output) => Ok(output),
        None => env::var("FLOORIST_OUTPUT")
            .context("set FLOORIST_OUTPUT or pass --output")?
            .parse()
            .context("invalid FLOORIST_OUTPUT"),
    }
}

pub(crate) fn prepare_export(
    from: Option<DateTime<Utc>>,
    to: Option<DateTime<Utc>>,
    output: Option<Destination>,
    table: &str,
) -> Result<(Range<DateTime<Utc>>, Destination)> {
    let from = from.context("provide --from")?;
    let to = to.context("provide --to")?;
    let output = configured_output(output)?;
    ensure!(from < to, "--from must be earlier than --to");
    ensure!(
        to - from <= TimeDelta::days(31),
        "export windows must be 31 days or shorter"
    );
    Ok((from..to, output.for_single_export(table)?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_the_original_export_and_new_subcommands() {
        let original = Cli::try_parse_from([
            "floorist",
            "--dataset",
            "securities-semi-hourly-prices",
            "--from",
            "2026-01-01T00:00:00Z",
            "--to",
            "2026-01-02T00:00:00Z",
            "--output",
            "prices.parquet",
        ])
        .unwrap();
        assert!(original.command.is_none());
        assert_eq!(
            original.dataset_id().unwrap(),
            "securities-semi-hourly-prices"
        );
        assert!(matches!(original.output, Some(Destination::Local(_))));
        let sync = Cli::try_parse_from([
            "floorist",
            "sync",
            "--dataset",
            "index-daily-change-regular-hours-cap-weight",
            "--output",
            "s3://bucket/floorist",
        ])
        .unwrap();
        assert!(matches!(
            sync.command,
            Some(Command::Sync { settle_days: 2, .. })
        ));
        assert_eq!(
            sync.dataset_id().unwrap(),
            "index-daily-change-regular-hours-cap-weight"
        );
        let rebuild = Cli::try_parse_from([
            "floorist",
            "rebuild",
            "--dataset",
            "securities-semi-hourly-prices",
            "--release",
            "new",
            "--from",
            "2026-01-01T00:00:00Z",
            "--to",
            "2026-03-01T00:00:00Z",
            "--output",
            "s3://bucket/floorist",
        ])
        .unwrap();
        assert!(matches!(rebuild.command, Some(Command::Rebuild { .. })));
        let manifests = Cli::try_parse_from([
            "floorist",
            "publish-manifests",
            "--dataset",
            "securities-semi-hourly-prices",
        ])
        .unwrap();
        assert!(matches!(
            manifests.command,
            Some(Command::PublishManifests { .. })
        ));
        assert!(Cli::try_parse_from(["floorist", "--output", "prices.parquet"]).is_err());
        assert!(
            Cli::try_parse_from(["floorist", "sync", "--output", "s3://bucket/floorist"]).is_err()
        );
        assert!(Cli::try_parse_from(["floorist", "publish-manifests"]).is_err());
    }
}
