use std::ops::Range;

use anyhow::{Context, Result, ensure};
use chrono::{DateTime, Datelike, Months, TimeDelta, Utc};
use serde::{Deserialize, Serialize};
use tempfile::NamedTempFile;
use uuid::Uuid;

use crate::{
    archive::{Archive, valid_component},
    bars::BarWriter,
    influx::Influx,
};

type Window = Range<DateTime<Utc>>;

#[derive(Serialize, Deserialize)]
struct MonthFile {
    key: String,
    from: DateTime<Utc>,
    to: DateTime<Utc>,
    rows: u64,
}

#[derive(Serialize, Deserialize)]
struct Release {
    id: String,
    from: DateTime<Utc>,
    files: Vec<MonthFile>,
}

impl Release {
    fn new(id: String, from: DateTime<Utc>) -> Self {
        Self {
            id,
            from,
            files: Vec::new(),
        }
    }

    fn through(&self) -> DateTime<Utc> {
        self.files.last().map_or(self.from, |file| file.to)
    }

    fn next_month(&self, cutoff: DateTime<Utc>) -> Result<Window> {
        let month = month_start(self.through());
        let from = month.max(self.from);
        let to = month
            .checked_add_months(Months::new(1))
            .context("month is out of range")?;
        Ok(from..to.min(cutoff))
    }

    fn record(&mut self, file: MonthFile) -> Result<()> {
        ensure!(
            file.to > self.through(),
            "completed month does not extend the checkpoint"
        );
        if file.from == self.through() {
            self.files.push(file);
        } else {
            let previous = self.files.last_mut().context("missing partial month")?;
            ensure!(
                file.from == previous.from,
                "replacement must cover the existing month"
            );
            *previous = file;
        }
        Ok(())
    }

    async fn publish(&self, archive: &Archive, expected_etag: Option<&str>) -> Result<String> {
        archive
            .publish(
                self,
                self.files.iter().map(|file| file.key.as_str()),
                expected_etag,
            )
            .await
    }
}

#[derive(Serialize, Deserialize)]
struct Rebuild {
    release: Release,
    cutoff: DateTime<Utc>,
    base_etag: Option<String>,
}

pub fn scheduled_cutoff(now: DateTime<Utc>, lag_minutes: u32) -> Result<DateTime<Utc>> {
    let delayed = now
        .checked_sub_signed(TimeDelta::minutes(i64::from(lag_minutes)))
        .context("scheduled cutoff is out of range")?;
    let seconds = delayed.timestamp().div_euclid(1_800) * 1_800;
    DateTime::from_timestamp(seconds, 0).context("scheduled cutoff is out of range")
}

pub async fn sync(
    source: &Influx,
    archive: &Archive,
    from: Option<DateTime<Utc>>,
    cutoff: DateTime<Utc>,
    batch_days: u32,
) -> Result<()> {
    ensure!(cutoff <= Utc::now(), "cutoff must be in the past");
    let (mut release, mut etag) = match archive.published::<Release>().await? {
        Some(active) => {
            ensure!(
                from.is_none_or(|from| from == active.value.from),
                "--from differs from the published start. Use rebuild to change the start."
            );
            (active.value, Some(active.etag))
        }
        None => {
            let from = from.context("provide --from on the first sync")?;
            ensure!(from < cutoff, "--from must be earlier than the cutoff");
            (Release::new(Uuid::new_v4().to_string(), from), None)
        }
    };

    while release.through() < cutoff {
        let month = release.next_month(cutoff)?;
        let previous = release.files.last().filter(|file| file.from == month.start);
        let file = export_month(source, archive, &release.id, month, batch_days, previous).await?;
        release.record(file)?;
        etag = Some(release.publish(archive, etag.as_deref()).await?);
        println!(
            "published release {} through {}",
            release.id,
            release.through()
        );
    }
    println!(
        "release {} is published through {}",
        release.id,
        release.through()
    );
    Ok(())
}

pub async fn rebuild(
    source: &Influx,
    archive: &Archive,
    id: String,
    history: Window,
    batch_days: u32,
) -> Result<()> {
    ensure!(
        valid_component(&id),
        "release ID must use letters, digits, dot, underscore, or hyphen"
    );
    ensure!(
        history.start < history.end,
        "--from must be earlier than --to"
    );
    ensure!(history.end <= Utc::now(), "cutoff must be in the past");
    let active = archive.published::<Release>().await?;
    if let Some(active) = &active {
        if active.value.id == id {
            ensure!(
                active.value.from == history.start && active.value.through() >= history.end,
                "release ID is already published with a different range. Use a new release ID."
            );
            println!(
                "release {id} is already published through {}",
                active.value.through()
            );
            return Ok(());
        }
        ensure!(
            history.start <= active.value.from && history.end >= active.value.through(),
            "rebuild range must cover the current published history"
        );
    }
    let base_etag = active.as_ref().map(|active| active.etag.as_str());
    let checkpoint_key = format!("releases/{id}/rebuild.json");
    let (mut checkpoint, mut etag) = match archive.read_json::<Rebuild>(&checkpoint_key).await? {
        Some(stored) => {
            let checkpoint = stored.value;
            ensure!(
                checkpoint.release.id == id
                    && checkpoint.release.from == history.start
                    && checkpoint.cutoff == history.end,
                "rebuild dates differ from the saved checkpoint. Use the original dates or a new release ID."
            );
            ensure!(
                checkpoint.base_etag.as_deref() == base_etag,
                "the published release changed since this rebuild started. Start a new rebuild with sync paused."
            );
            (checkpoint, stored.etag)
        }
        None => {
            let checkpoint = Rebuild {
                release: Release::new(id, history.start),
                cutoff: history.end,
                base_etag: base_etag.map(str::to_owned),
            };
            let etag = archive
                .write_json(&checkpoint_key, &checkpoint, None)
                .await?;
            (checkpoint, etag)
        }
    };

    while checkpoint.release.through() < checkpoint.cutoff {
        let month = checkpoint.release.next_month(checkpoint.cutoff)?;
        let file = export_month(
            source,
            archive,
            &checkpoint.release.id,
            month,
            batch_days,
            None,
        )
        .await?;
        checkpoint.release.record(file)?;
        etag = archive
            .write_json(&checkpoint_key, &checkpoint, Some(&etag))
            .await?;
    }
    ensure!(
        has_rows(&checkpoint.release)
            || active
                .as_ref()
                .is_none_or(|active| !has_rows(&active.value)),
        "rebuild returned no bars for a previously nonempty dataset"
    );
    checkpoint
        .release
        .publish(archive, checkpoint.base_etag.as_deref())
        .await?;
    println!(
        "published rebuilt release {} through {}",
        checkpoint.release.id,
        checkpoint.release.through()
    );
    Ok(())
}

async fn export_month(
    source: &Influx,
    archive: &Archive,
    release: &str,
    month: Window,
    batch_days: u32,
    previous: Option<&MonthFile>,
) -> Result<MonthFile> {
    let temporary = NamedTempFile::new().context("create monthly Parquet file")?;
    let mut writer = BarWriter::new(temporary.as_file()).context("open monthly Parquet writer")?;
    let mut rows = 0;
    let mut previous_window_rows = 0;
    let mut start = month.start;
    while start < month.end {
        let end = (start + TimeDelta::days(i64::from(batch_days))).min(month.end);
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
    writer.finish().context("finalize monthly Parquet file")?;
    let key = format!(
        "releases/{release}/bars_30m/month={}/{}.parquet",
        month.start.format("%Y-%m"),
        Uuid::new_v4()
    );
    archive.upload_parquet(&key, temporary.path()).await?;
    println!(
        "staged {rows} rows for [{}, {}) at {key}",
        month.start, month.end
    );
    Ok(MonthFile {
        key,
        from: month.start,
        to: month.end,
        rows,
    })
}

fn month_start(time: DateTime<Utc>) -> DateTime<Utc> {
    time.date_naive()
        .with_day(1)
        .expect("first day of a month")
        .and_hms_opt(0, 0, 0)
        .expect("midnight")
        .and_utc()
}

fn has_rows(release: &Release) -> bool {
    release.files.iter().any(|file| file.rows > 0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn time(value: &str) -> DateTime<Utc> {
        value.parse().unwrap()
    }

    fn file(key: &str, range: Window) -> MonthFile {
        MonthFile {
            key: key.to_owned(),
            from: range.start,
            to: range.end,
            rows: 1,
        }
    }

    #[test]
    fn grows_the_partial_month_without_adding_a_second_file() {
        let from = time("2026-01-15T12:00:00Z");
        let mid_month = time("2026-01-28T15:00:00Z");
        let february = time("2026-02-01T00:00:00Z");
        let cutoff = time("2026-02-03T00:00:00Z");
        let mut release = Release::new("first".into(), from);
        release.record(file("partial", from..mid_month)).unwrap();
        let refresh = release.next_month(cutoff).unwrap();
        assert_eq!(refresh, from..february);
        release.record(file("complete", refresh)).unwrap();
        assert_eq!(release.files.len(), 1);
        assert_eq!(release.files[0].key, "complete");
        let next = release.next_month(cutoff).unwrap();
        assert_eq!(next, february..cutoff);
        release.record(file("next", next)).unwrap();
        assert_eq!(release.files.len(), 2);
        assert_eq!(release.through(), cutoff);
    }

    #[test]
    fn applies_lag_before_rounding_to_a_completed_bar_boundary() {
        assert_eq!(
            scheduled_cutoff(time("2026-02-04T15:39:00Z"), 120).unwrap(),
            time("2026-02-04T13:30:00Z"),
        );
    }
}
