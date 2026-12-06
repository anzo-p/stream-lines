use anyhow::{Context, Result, ensure};
use chrono::TimeDelta;
use tempfile::NamedTempFile;
use uuid::Uuid;

use crate::{
    clients::{influx::Influx, s3::Archive},
    models::semi_hourly_bar::{BarWriter, PARQUET_DATASET_DIR},
    parquet::Destination,
    partition::{self, Window},
    release::state::{PartitionFile, Release},
};

pub(crate) async fn run(source: &Influx, window: Window, output: &Destination) -> Result<()> {
    let from = window.start;
    let to = window.end;
    let bars = source.read_bars(window).await?;
    let bytes = output.write(&bars).await?;
    println!(
        "exported {} rows and {bytes} bytes for [{from}, {to}) to {output}",
        bars.len()
    );
    Ok(())
}

pub(super) async fn export_partition(
    source: &Influx,
    archive: &Archive,
    release: &Release,
    window: Window,
    batch_days: u32,
    previous: Option<&PartitionFile>,
) -> Result<PartitionFile> {
    let partition_start = release.partition_start(window.start)?;
    let temporary = NamedTempFile::new().context("create partition Parquet file")?;
    let mut writer =
        BarWriter::new(temporary.as_file()).context("open partition Parquet writer")?;
    let mut rows = 0;
    let mut previous_window_rows = 0;
    let mut start = window.start;
    while start < window.end {
        let end = (start + TimeDelta::days(i64::from(batch_days))).min(window.end);
        let bars = source
            .read_bars(start..end)
            .await
            .with_context(|| format!("read [{start}, {end})"))?;
        writer
            .write(&bars)
            .with_context(|| format!("encode [{start}, {end})"))?;
        rows += bars.len() as u64;
        if let Some(previous) = previous {
            previous_window_rows += bars
                .iter()
                .take_while(|bar| bar.market_timestamp < previous.to)
                .count() as u64;
        }
        start = end;
    }
    if let Some(previous) = previous {
        ensure!(
            previous_window_rows >= previous.rows,
            "previously published window has fewer rows in the source ({previous_window_rows} vs {}). Verify the source and use rebuild for historical deletions.",
            previous.rows
        );
    }
    writer.finish().context("finalize partition Parquet file")?;
    let key = format!(
        "releases/{}/{PARQUET_DATASET_DIR}/{}={partition_start}/{}.parquet",
        release.id,
        partition::KEY,
        Uuid::new_v4()
    );
    archive.upload_parquet(&key, temporary.path()).await?;
    println!(
        "staged {rows} rows for [{}, {}) at {key}",
        window.start, window.end
    );
    Ok(PartitionFile {
        key,
        from: window.start,
        to: window.end,
        rows,
    })
}
