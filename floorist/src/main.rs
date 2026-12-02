mod archive;
mod bars;
mod coordinator;
mod influx;
mod parquet;

use std::env;

use anyhow::{Context, Result, ensure};
use chrono::{DateTime, TimeDelta, Utc};
use clap::{Args, Parser, Subcommand};

use crate::{archive::Archive, influx::Influx, parquet::Destination};

#[derive(Parser)]
#[command(
    version,
    about = "Export historical 30-minute bars from InfluxDB to Parquet",
    subcommand_negates_reqs = true,
    args_conflicts_with_subcommands = true
)]
struct Cli {
    #[command(subcommand)]
    command: Option<Command>,

    /// Inclusive start, as an RFC 3339 timestamp.
    #[arg(long, required = true)]
    from: Option<DateTime<Utc>>,

    /// Exclusive stop, as an RFC 3339 timestamp.
    #[arg(long, required = true)]
    to: Option<DateTime<Utc>>,

    /// Local file, S3 Parquet key, or S3 staging prefix. Defaults to FLOORIST_OUTPUT.
    #[arg(long)]
    output: Option<Destination>,
}

#[derive(Subcommand)]
enum Command {
    /// Catch up to the cutoff and refresh an unfinished UTC month.
    Sync {
        #[command(flatten)]
        target: Target,
        /// First timestamp to export on an empty destination.
        #[arg(long)]
        from: Option<DateTime<Utc>>,
        /// Exclusive source cutoff. Defaults to the last half-hour boundary after applying the lag.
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
        /// New release identifier. Rerun with the same identifier and dates to resume.
        #[arg(long)]
        release: String,
        /// Inclusive start of the full history.
        #[arg(long)]
        from: DateTime<Utc>,
        /// Exclusive cutoff of the full history.
        #[arg(long)]
        to: DateTime<Utc>,
    },
}

#[derive(Args)]
struct Target {
    /// Managed S3 prefix, for example s3://bucket/parquet. Defaults to FLOORIST_OUTPUT.
    #[arg(long)]
    output: Option<Destination>,
    /// Maximum days in one InfluxDB read. Each output file covers up to one UTC month.
    #[arg(long, default_value_t = 7, value_parser = clap::value_parser!(u32).range(1..=31))]
    batch_days: u32,
}

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();
    match cli.command {
        Some(Command::Sync {
            target,
            from,
            to,
            lag_minutes,
        }) => {
            let cutoff = match to {
                Some(cutoff) => cutoff,
                None => coordinator::scheduled_cutoff(Utc::now(), lag_minutes)?,
            };
            let output = configured_output(target.output)?;
            let source = Influx::from_env()?;
            let archive = Archive::connect(output).await?;
            coordinator::sync(&source, &archive, from, cutoff, target.batch_days).await?;
        }
        Some(Command::Rebuild {
            target,
            release,
            from,
            to,
        }) => {
            let output = configured_output(target.output)?;
            let source = Influx::from_env()?;
            let archive = Archive::connect(output).await?;
            coordinator::rebuild(&source, &archive, release, from..to, target.batch_days).await?;
        }
        None => {
            export(
                cli.from.context("provide --from")?,
                cli.to.context("provide --to")?,
                configured_output(cli.output)?,
            )
            .await?;
        }
    }
    Ok(())
}

fn configured_output(output: Option<Destination>) -> Result<Destination> {
    match output {
        Some(output) => Ok(output),
        None => env::var("FLOORIST_OUTPUT")
            .context("set FLOORIST_OUTPUT or pass --output")?
            .parse()
            .context("invalid FLOORIST_OUTPUT"),
    }
}

async fn export(from: DateTime<Utc>, to: DateTime<Utc>, output: Destination) -> Result<()> {
    ensure!(from < to, "--from must be earlier than --to");
    ensure!(
        to - from <= TimeDelta::days(31),
        "export windows must be 31 days or shorter"
    );
    let output = output.for_single_export()?;
    let source = Influx::from_env()?;
    let bars = source.read_bars(from..to).await?;
    let bytes = output.write(&bars).await?;
    println!(
        "exported {} rows and {bytes} bytes for [{from}, {to}) to {output}",
        bars.len()
    );
    Ok(())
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
            "bars.parquet",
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
        ])
        .unwrap();
        assert!(matches!(rebuild.command, Some(Command::Rebuild { .. })));
        assert!(Cli::try_parse_from(["floorist", "--output", "bars.parquet"]).is_err());
    }
}
