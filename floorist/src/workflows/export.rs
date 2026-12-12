use anyhow::{Context, Result, ensure};
use chrono::TimeDelta;
use tempfile::NamedTempFile;
use uuid::Uuid;

use crate::{
    clients::{influx::Influx, s3::Archive},
    datasets::PUBLISHED_DATASET_NAME,
    parquet::{Destination, RowWriter},
    partition::{self, Window},
    release::state::{PartitionFile, Release},
};

pub(crate) async fn run(source: &Influx, window: Window, output: &Destination) -> Result<()> {
    let from = window.start;
    let to = window.end;
    let rows = source.read_rows(window).await?;
    let bytes = output.write(source.dataset(), &rows).await?;
    println!(
        "exported {} rows and {bytes} bytes for [{from}, {to}) to {output}",
        rows.len()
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
    let mut writer = RowWriter::new(temporary.as_file(), source.dataset())
        .context("open partition Parquet writer")?;
    let mut rows = 0;
    let mut previous_window_rows = 0;
    let mut start = window.start;
    while start < window.end {
        let end = (start + TimeDelta::days(i64::from(batch_days))).min(window.end);
        let batch = source
            .read_rows(start..end)
            .await
            .with_context(|| format!("read [{start}, {end})"))?;
        writer
            .write(&batch)
            .with_context(|| format!("encode [{start}, {end})"))?;
        rows += batch.len() as u64;
        if let Some(previous) = previous {
            previous_window_rows += batch
                .iter()
                .take_while(|row| row.time < previous.to)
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
        "releases/{}/{PUBLISHED_DATASET_NAME}/{}={partition_start}/{}.parquet",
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
