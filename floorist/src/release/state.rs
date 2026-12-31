use anyhow::{Context, Result, ensure};
use chrono::{DateTime, NaiveDate, Utc};
use serde::{Deserialize, Serialize};

use crate::partition::{PartitionPeriod, Window};

#[derive(Serialize, Deserialize)]
pub(crate) struct PartitionFile {
    pub(crate) key: String,
    pub(crate) from: DateTime<Utc>,
    pub(crate) to: DateTime<Utc>,
    pub(crate) rows: u64,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Release {
    pub(crate) id: String,
    pub(crate) from: DateTime<Utc>,
    pub(crate) period: PartitionPeriod,
    files: Vec<PartitionFile>,
}

impl Release {
    pub(crate) fn new(id: String, from: DateTime<Utc>, period: PartitionPeriod) -> Self {
        Self {
            id,
            from,
            period,
            files: Vec::new(),
        }
    }

    /// Fails if datasets.json now partitions the dataset differently from this release.
    pub(crate) fn require_period(&self, period: PartitionPeriod) -> Result<()> {
        ensure!(
            period == self.period,
            "datasets.json partitions the dataset by {period}, but release {} uses {}. Rebuild into a new release to change it.",
            self.id,
            self.period
        );
        Ok(())
    }

    pub(crate) fn files(&self) -> &[PartitionFile] {
        &self.files
    }

    pub(crate) fn through(&self) -> DateTime<Utc> {
        self.files.last().map_or(self.from, |file| file.to)
    }

    pub(crate) fn partition_start(&self, timestamp: DateTime<Utc>) -> Result<NaiveDate> {
        self.period
            .start(self.from.date_naive(), timestamp.date_naive())
    }

    pub(crate) fn next_partition(&self, cutoff: DateTime<Utc>) -> Result<Window> {
        self.period.window(self.from, self.through(), cutoff)
    }

    /// Files whose source data may still change: they end after `settle_from`, or they are the newest
    /// file, whose last interval the last sync may have exported in progress.
    /// Leaves out the partial last partition when exporting up to `cutoff` redoes it anyway.
    pub(crate) fn unsettled(
        &self,
        settle_from: DateTime<Utc>,
        cutoff: DateTime<Utc>,
    ) -> Vec<usize> {
        let through = self.through();
        let redone = (through < cutoff)
            .then(|| self.next_partition(cutoff).ok())
            .flatten()
            .map(|window| window.start);
        self.files
            .iter()
            .enumerate()
            .filter(|(_, file)| {
                (file.to > settle_from || file.to == through) && Some(file.from) != redone
            })
            .map(|(index, _)| index)
            .collect()
    }

    /// Swaps in a fresh export of the same partition window.
    pub(crate) fn replace(&mut self, index: usize, file: PartitionFile) -> Result<()> {
        let current = self
            .files
            .get_mut(index)
            .context("no partition file to replace")?;
        ensure!(
            file.from == current.from && file.to == current.to,
            "a refreshed partition must cover the same window"
        );
        *current = file;
        Ok(())
    }

    pub(crate) fn record(&mut self, file: PartitionFile) -> Result<()> {
        ensure!(
            file.to > self.through(),
            "completed partition does not extend the checkpoint"
        );
        if file.from == self.through() {
            self.files.push(file);
        } else {
            let previous = self.files.last_mut().context("missing partial partition")?;
            ensure!(
                file.from == previous.from,
                "replacement must cover the existing partition"
            );
            *previous = file;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn time(value: &str) -> DateTime<Utc> {
        value.parse().unwrap()
    }

    fn file(key: &str, range: Window) -> PartitionFile {
        PartitionFile {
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
        let mut release = Release::new("first".into(), from, PartitionPeriod::Month);
        release.record(file("partial", from..mid_month)).unwrap();
        let refresh = release.next_partition(cutoff).unwrap();
        assert_eq!(refresh, from..february);
        release.record(file("complete", refresh)).unwrap();
        assert_eq!(release.files.len(), 1);
        assert_eq!(release.files[0].key, "complete");
        let next = release.next_partition(cutoff).unwrap();
        assert_eq!(next, february..cutoff);
        release.record(file("next", next)).unwrap();
        assert_eq!(release.files.len(), 2);
        assert_eq!(release.through(), cutoff);
    }

    #[test]
    fn keeps_fixed_day_partitions_aligned_across_months_and_syncs() {
        let from = time("2024-02-27T12:00:00Z");
        let partial = time("2024-02-29T15:00:00Z");
        let boundary = time("2024-03-01T00:00:00Z");
        let cutoff = time("2024-03-03T11:00:00Z");
        let mut release = Release::new("days".into(), from, "P3D".parse().unwrap());
        release.record(file("partial", from..partial)).unwrap();
        let refresh = release.next_partition(cutoff).unwrap();
        assert_eq!(refresh, from..boundary);
        assert_eq!(
            release.partition_start(refresh.start).unwrap(),
            from.date_naive()
        );
        release.record(file("complete", refresh)).unwrap();
        assert_eq!(release.files.len(), 1);
        assert_eq!(release.next_partition(cutoff).unwrap(), boundary..cutoff);
        assert_eq!(
            release.partition_start(boundary).unwrap(),
            boundary.date_naive()
        );
        let resumed: Release =
            serde_json::from_slice(&serde_json::to_vec(&release).unwrap()).unwrap();
        assert!(resumed.require_period("P3D".parse().unwrap()).is_ok());
        assert!(resumed.require_period(PartitionPeriod::Month).is_err());
        assert_eq!(resumed.next_partition(cutoff).unwrap(), boundary..cutoff);
    }

    #[test]
    fn refreshes_partitions_that_end_inside_the_settle_window() {
        let from = time("2026-01-01T00:00:00Z");
        let february = time("2026-02-01T00:00:00Z");
        let march = time("2026-03-01T00:00:00Z");
        let partial = time("2026-03-02T00:00:00Z");
        let april = time("2026-04-01T00:00:00Z");
        let mut release = Release::new("settle".into(), from, PartitionPeriod::Month);
        release.record(file("january", from..february)).unwrap();
        release.record(file("february", february..march)).unwrap();
        release.record(file("march", march..partial)).unwrap();

        // Extending March redoes it, so only February is refreshed.
        let settle_from = time("2026-02-28T00:00:00Z");
        assert_eq!(
            release.unsettled(settle_from, time("2026-03-03T00:00:00Z")),
            [1]
        );
        // Without progress, the partial month is refreshed too.
        assert_eq!(release.unsettled(settle_from, partial), [1, 2]);
        // Once the window has passed February, it is final.
        assert_eq!(
            release.unsettled(time("2026-03-01T00:00:00Z"), partial),
            [2]
        );

        // A later sync that starts the next month refreshes March once more, even after its window.
        release.record(file("march-2", march..april)).unwrap();
        assert_eq!(
            release.unsettled(time("2026-04-03T00:00:00Z"), time("2026-04-05T00:00:00Z")),
            [2]
        );

        release
            .replace(1, file("february-2", february..march))
            .unwrap();
        assert_eq!(release.files[1].key, "february-2");
        assert!(
            release
                .replace(1, file("short", february..partial))
                .is_err()
        );
    }
}
