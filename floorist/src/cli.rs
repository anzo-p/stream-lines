use std::{env, ops::Range};

use anyhow::{Context, Result, ensure};
use chrono::{DateTime, TimeDelta, Utc};
use clap::{Args, Parser, Subcommand};

use crate::{parquet::Destination, partition::PartitionPeriod};

#[derive(Parser)]
#[command(
    version,
    about = "Export historical 30-minute price aggregates from InfluxDB to Parquet",
    subcommand_negates_reqs = true,
    args_conflicts_with_subcommands = true
)]
pub(crate) struct Cli {
    #[command(subcommand)]
    pub(crate) command: Option<Command>,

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
        #[arg(long)]
        to: Option<DateTime<Utc>>,

        /// Minutes to stay behind the current time when --to is omitted.
        #[arg(long, default_value_t = 120)]
        lag_minutes: u32,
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

        /// Exclusive cutoff of the full history.
        #[arg(long)]
        to: DateTime<Utc>,
    },

    /// Publish Athena partition manifests from the active checkpoint.
    PublishManifests {
        /// Managed S3 prefix. Defaults to FLOORIST_OUTPUT.
        #[arg(long)]
        output: Option<Destination>,
    },
}

#[derive(Args)]
pub(crate) struct Target {
    /// Managed S3 prefix, for example s3://bucket/parquet. Defaults to FLOORIST_OUTPUT.
    #[arg(long)]
    pub(crate) output: Option<Destination>,

    /// Maximum days in one InfluxDB read.
    #[arg(long, default_value_t = 7, value_parser = clap::value_parser!(u32).range(1..=31))]
    pub(crate) batch_days: u32,

    /// Period per Parquet file and Athena manifest. Use 'month' or a length such as '7d'.
    /// Defaults to the saved period, or a calendar month for a new archive.
    #[arg(long)]
    pub(crate) partition_period: Option<PartitionPeriod>,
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
) -> Result<(Range<DateTime<Utc>>, Destination)> {
    let from = from.context("provide --from")?;
    let to = to.context("provide --to")?;
    let output = configured_output(output)?;
    ensure!(from < to, "--from must be earlier than --to");
    ensure!(
        to - from <= TimeDelta::days(31),
        "export windows must be 31 days or shorter"
    );
    Ok((from..to, output.for_single_export()?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_the_original_export_and_new_subcommands() {
        let original = Cli::try_parse_from([
            "floorist",
            "--from",
            "2026-01-01T00:00:00Z",
            "--to",
            "2026-01-02T00:00:00Z",
            "--output",
            "prices.parquet",
        ])
        .unwrap();
        assert!(original.command.is_none());
        assert!(matches!(original.output, Some(Destination::Local(_))));
        let sync =
            Cli::try_parse_from(["floorist", "sync", "--output", "s3://bucket/floorist"]).unwrap();
        assert!(matches!(sync.command, Some(Command::Sync { .. })));
        let rebuild = Cli::try_parse_from([
            "floorist",
            "rebuild",
            "--release",
            "new",
            "--from",
            "2026-01-01T00:00:00Z",
            "--to",
            "2026-03-01T00:00:00Z",
            "--output",
            "s3://bucket/floorist",
            "--partition-period",
            "7d",
        ])
        .unwrap();
        assert!(
            matches!(rebuild.command, Some(Command::Rebuild { target, .. }) if target.partition_period == Some("7d".parse().unwrap()))
        );
        let manifests = Cli::try_parse_from(["floorist", "publish-manifests"]).unwrap();
        assert!(matches!(
            manifests.command,
            Some(Command::PublishManifests { .. })
        ));
        assert!(Cli::try_parse_from(["floorist", "sync", "--partition-period", "0d"]).is_err());
        assert!(Cli::try_parse_from(["floorist", "--output", "prices.parquet"]).is_err());
    }
}
