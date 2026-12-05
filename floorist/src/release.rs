pub(crate) mod state {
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
        #[serde(default)]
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

        pub(crate) fn require_period(&self, requested: Option<PartitionPeriod>) -> Result<()> {
            ensure!(
                requested.is_none_or(|period| period == self.period),
                "--partition-period differs from the saved period. Use a new rebuild release to change it."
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
            let mut release = Release::new("days".into(), from, "3d".parse().unwrap());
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
            assert!(resumed.require_period(None).is_ok());
            assert!(
                resumed
                    .require_period(Some(PartitionPeriod::Month))
                    .is_err()
            );
            assert_eq!(resumed.next_partition(cutoff).unwrap(), boundary..cutoff);
        }

        #[test]
        fn existing_checkpoints_default_to_calendar_months() {
            let release: Release =
                serde_json::from_str(r#"{"id":"legacy","from":"2026-01-15T12:00:00Z","files":[]}"#)
                    .unwrap();
            assert_eq!(release.period, PartitionPeriod::Month);
            assert_eq!(
                release.partition_start(release.from).unwrap().to_string(),
                "2026-01-01"
            );
        }
    }
}

pub(crate) mod publication {
    use anyhow::{Context, Result, bail};
    use futures_util::{StreamExt, TryStreamExt, stream};

    use crate::clients::{
        glue::{ManifestTable, Projection, snapshot_root},
        s3::Archive,
    };

    use super::state::Release;

    pub(crate) async fn commit_checkpoint(
        archive: &Archive,
        release: &Release,
        expected_etag: Option<&str>,
    ) -> Result<String> {
        archive
            .publish(
                release,
                release.files().iter().map(|file| file.key.as_str()),
                expected_etag,
            )
            .await
    }

    pub(crate) async fn publish_manifests(
        archive: &Archive,
        publisher: &ManifestTable,
    ) -> Result<bool> {
        for _ in 0..4 {
            // Read Glue's version before S3's active checkpoint so a slower publisher
            // cannot overwrite a table version already advanced by another run.
            let Some(table) = publisher.current(archive).await? else {
                return Ok(false);
            };
            let active = archive
                .published::<Release>()
                .await?
                .context("no published Floorist release")?;
            let release = &active.value;
            let files = release.files();
            let first = files
                .first()
                .context("published release has no partition files")?;
            let last = files
                .last()
                .context("published release has no partition files")?;
            let root = snapshot_root(&active.state_key)?;
            let projection = Projection::new(
                archive.s3_url(&root),
                release.partition_start(first.from)?,
                release.partition_start(last.from)?,
                release.period,
            );
            if projection.is_current(&table) {
                println!(
                    "Athena manifest snapshot is current through {}",
                    release.through()
                );
                return Ok(true);
            }

            stream::iter(files)
                .map(|file| {
                    let root = &root;
                    async move {
                        let start = release.partition_start(file.from)?;
                        archive.stage_manifest(root, start, &file.key).await
                    }
                })
                .buffer_unordered(8)
                .try_for_each(|()| async { Ok(()) })
                .await?;

            if archive.is_active(&active.state_key).await?
                && publisher.activate(table, projection).await?
            {
                println!(
                    "published {} Athena partitions through {}",
                    files.len(),
                    release.through()
                );
                return Ok(true);
            }
        }
        bail!(
            "Floorist publication changed repeatedly while updating Athena. Retry publish-manifests."
        );
    }
}
