use anyhow::{Context, Result, ensure};
use chrono::{DateTime, TimeDelta, Utc};
use uuid::Uuid;

use crate::{
    clients::{influx::Influx, s3::Archive},
    datasets::Dataset,
    partition::PartitionPeriod,
    release::{publication::commit_checkpoint, state::Release},
};

use super::export::export_partition;

/// Where a sync ends: the given cutoff, or else the scheduled one. A dataset that includes the
/// session in progress ends with the interval in progress, which the next sync exports again.
/// The others stay `lag_minutes` behind, so they export only completed intervals.
pub(crate) fn cutoff(
    given: Option<DateTime<Utc>>,
    now: DateTime<Utc>,
    lag_minutes: u32,
    dataset: &Dataset,
) -> Result<DateTime<Utc>> {
    let latest = latest_cutoff(now, dataset)?;
    let scheduled = if dataset.includes_session_in_progress {
        latest
    } else {
        scheduled_cutoff(now, lag_minutes, dataset.interval_seconds)?
    };
    let cutoff = given.unwrap_or(scheduled);
    ensure!(cutoff <= latest, "cutoff must not be later than {latest}");
    Ok(cutoff)
}

/// The latest cutoff the source can reach: the end of the interval in progress for a dataset that
/// includes it, or else now.
pub(crate) fn latest_cutoff(now: DateTime<Utc>, dataset: &Dataset) -> Result<DateTime<Utc>> {
    if dataset.includes_session_in_progress {
        let in_progress = scheduled_cutoff(now, 0, dataset.interval_seconds)?;
        next_boundary(in_progress, dataset.interval_seconds)
    } else {
        Ok(now)
    }
}

fn next_boundary(boundary: DateTime<Utc>, interval_seconds: i64) -> Result<DateTime<Utc>> {
    boundary
        .checked_add_signed(TimeDelta::seconds(interval_seconds))
        .context("cutoff is out of range")
}

fn scheduled_cutoff(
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

/// `cutoff` comes from [`cutoff`], which checks that the source can reach it.
pub(crate) async fn run(
    source: &Influx,
    archive: &Archive,
    from: Option<DateTime<Utc>>,
    cutoff: DateTime<Utc>,
    settle: TimeDelta,
    batch_days: u32,
    period: PartitionPeriod,
) -> Result<()> {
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
    use crate::release::state::PartitionFile;

    fn at(value: &str) -> DateTime<Utc> {
        value.parse().unwrap()
    }

    fn cap_weight_index() -> Dataset {
        Dataset::load("index-daily-change-regular-hours-cap-weight").unwrap()
    }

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
    fn a_daily_dataset_leaves_out_the_day_in_progress() {
        let economic = Dataset::load("economic-series-daily").unwrap();
        assert_eq!(
            cutoff(None, at("2026-02-04T15:39:00Z"), 120, &economic).unwrap(),
            at("2026-02-04T00:00:00Z")
        );
    }

    #[test]
    fn a_dataset_with_the_session_in_progress_ends_with_the_day_in_progress() {
        // The first and the last sync of the session, at 10:05 and 16:35 New York time.
        for now in ["2026-02-04T15:05:00Z", "2026-02-04T21:35:00Z"] {
            assert_eq!(
                cutoff(None, at(now), 120, &cap_weight_index()).unwrap(),
                at("2026-02-05T00:00:00Z")
            );
        }
    }

    #[test]
    fn the_prices_end_with_the_bar_in_progress_whatever_the_lag() {
        // At 10:35 New York time, the bar from 10:30 is in progress.
        let prices = crate::datasets::semi_hourly_prices();
        assert_eq!(
            cutoff(None, at("2026-02-04T15:35:00Z"), 120, &prices).unwrap(),
            at("2026-02-04T16:00:00Z")
        );
    }

    #[test]
    fn rejects_a_cutoff_later_than_the_data_can_reach() {
        let now = at("2026-02-04T15:39:00Z");
        let economic = Dataset::load("economic-series-daily").unwrap();
        assert_eq!(latest_cutoff(now, &economic).unwrap(), now);
        assert_eq!(
            latest_cutoff(now, &cap_weight_index()).unwrap(),
            at("2026-02-05T00:00:00Z")
        );
        assert!(cutoff(Some(at("2026-02-04T00:00:00Z")), now, 120, &economic).is_ok());
        assert!(cutoff(Some(at("2026-02-05T00:00:00Z")), now, 120, &economic).is_err());
        let index = cap_weight_index();
        assert!(cutoff(Some(at("2026-02-05T00:00:00Z")), now, 120, &index).is_ok());
        assert!(cutoff(Some(at("2026-02-06T00:00:00Z")), now, 120, &index).is_err());
    }

    fn release_of_2026_through(through: DateTime<Utc>) -> Release {
        let start = at("2026-01-01T00:00:00Z");
        let mut release = Release::new("2026".into(), start, cap_weight_index().partition_period);
        release
            .record(PartitionFile {
                key: "exported".into(),
                from: start,
                to: through,
                rows: 1,
            })
            .unwrap();
        release
    }

    #[test]
    fn a_later_sync_of_the_day_exports_the_session_in_progress_again() {
        let index = cap_weight_index();
        let first = cutoff(None, at("2026-02-04T15:05:00Z"), 120, &index).unwrap();
        let later = cutoff(None, at("2026-02-04T21:35:00Z"), 120, &index).unwrap();
        let release = release_of_2026_through(first);
        // The later sync doesn't move the release on, so it refreshes the partition with the day.
        assert_eq!(release.through(), later);
        assert_eq!(release.unsettled(later - TimeDelta::days(2), later), [0]);
    }

    #[test]
    fn the_first_sync_of_a_year_exports_the_last_session_of_the_year_before_again() {
        let index = cap_weight_index();
        // A sync during the session on Thursday 31 December completes the year's file.
        let year_end = cutoff(None, at("2026-12-31T17:35:00Z"), 120, &index).unwrap();
        assert_eq!(year_end, at("2027-01-01T00:00:00Z"));
        let release = release_of_2026_through(year_end);
        // The next sync, on Monday 4 January, is past the settle window and still refreshes it.
        let next = cutoff(None, at("2027-01-04T15:05:00Z"), 120, &index).unwrap();
        assert_eq!(release.unsettled(next - TimeDelta::days(2), next), [0]);
    }
}
