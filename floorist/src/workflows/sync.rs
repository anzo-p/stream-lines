use anyhow::{Context, Result, ensure};
use chrono::{DateTime, TimeDelta, Utc};
use uuid::Uuid;

use crate::{
    clients::{influx::Influx, s3::Archive},
    partition::PartitionPeriod,
    release::{publication::commit_checkpoint, state::Release},
};

use super::export::export_partition;

pub(crate) fn scheduled_cutoff(
    now: DateTime<Utc>,
    lag_minutes: u32,
    interval_seconds: i64,
) -> Result<DateTime<Utc>> {
    ensure!(
        interval_seconds > 0,
        "aggregation interval must be positive"
    );
    let delayed = now
        .checked_sub_signed(TimeDelta::minutes(i64::from(lag_minutes)))
        .context("scheduled cutoff is out of range")?;
    let seconds = delayed
        .timestamp()
        .div_euclid(interval_seconds)
        .checked_mul(interval_seconds)
        .context("scheduled cutoff is out of range")?;
    DateTime::from_timestamp(seconds, 0).context("scheduled cutoff is out of range")
}

pub(crate) async fn run(
    source: &Influx,
    archive: &Archive,
    from: Option<DateTime<Utc>>,
    cutoff: DateTime<Utc>,
    settle: TimeDelta,
    batch_days: u32,
    period: PartitionPeriod,
) -> Result<()> {
    ensure!(cutoff <= Utc::now(), "cutoff must be in the past");
    let (mut release, mut etag) = match archive.published::<Release>().await? {
        Some(active) => {
            active.value.require_period(period)?;
            ensure!(
                from.is_none_or(|from| from == active.value.from),
                "--from differs from the published start. Use rebuild to change the start."
            );
            (active.value, Some(active.etag))
        }
        None => {
            let from = from.context("provide --from on the first sync")?;
            ensure!(from < cutoff, "--from must be earlier than the cutoff");
            (Release::new(Uuid::new_v4().to_string(), from, period), None)
        }
    };

    // Late data and rewrites reach the source after export, so recent partitions are exported again.
    let settle_from = cutoff
        .checked_sub_signed(settle)
        .context("settle window is out of range")?;
    for index in release.unsettled(settle_from, cutoff) {
        let previous = &release.files()[index];
        let window = previous.from..previous.to;
        let file = export_partition(
            source,
            archive,
            &release,
            window.clone(),
            batch_days,
            Some(previous),
        )
        .await?;
        release.replace(index, file)?;
        etag = Some(commit_checkpoint(archive, &release, etag.as_deref()).await?);
        println!(
            "refreshed [{}, {}) of release {}",
            window.start, window.end, release.id
        );
    }

    while release.through() < cutoff {
        let window = release.next_partition(cutoff)?;
        let previous = release
            .files()
            .last()
            .filter(|file| file.from == window.start);
        let file =
            export_partition(source, archive, &release, window, batch_days, previous).await?;
        release.record(file)?;
        etag = Some(commit_checkpoint(archive, &release, etag.as_deref()).await?);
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn applies_lag_before_rounding_to_a_completed_interval_boundary() {
        assert_eq!(
            scheduled_cutoff(
                "2026-02-04T15:39:00Z".parse().unwrap(),
                120,
                crate::datasets::semi_hourly_prices().interval_seconds
            )
            .unwrap(),
            "2026-02-04T13:30:00Z".parse::<DateTime<Utc>>().unwrap(),
        );
        assert_eq!(
            scheduled_cutoff("2026-02-04T15:19:00Z".parse().unwrap(), 120, 900).unwrap(),
            "2026-02-04T13:15:00Z".parse::<DateTime<Utc>>().unwrap(),
        );
    }

    #[test]
    fn daily_cutoff_leaves_out_the_current_day() {
        let daily = crate::datasets::Dataset::load("index-daily-change-regular-hours-cap-weight")
            .unwrap()
            .interval_seconds;
        assert_eq!(
            scheduled_cutoff("2026-02-04T15:39:00Z".parse().unwrap(), 120, daily).unwrap(),
            "2026-02-04T00:00:00Z".parse::<DateTime<Utc>>().unwrap(),
        );
    }
}
