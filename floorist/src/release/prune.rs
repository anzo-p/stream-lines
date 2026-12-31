use std::{
    cmp::Reverse,
    collections::{BTreeMap, BTreeSet},
};

use anyhow::{Context, Result};
use chrono::{DateTime, TimeDelta, Utc};

use crate::clients::s3::{Archive, Listed, SNAPSHOTS};

use super::state::Release;

/// Replaced files stay a day, so queries and runs that started before the replacement can finish.
const KEEP_FOR: TimeDelta = TimeDelta::days(1);
/// After a pause of days, Athena may still be reading the snapshot before the newest.
const KEPT_SNAPSHOTS: usize = 2;
const STATES: &str = "state/";
const RELEASES: &str = "releases/";

/// Deletes the checkpoints, snapshots and Parquet files of the published release that nothing
/// kept refers to any more, and returns how many it deleted.
pub(crate) async fn run(archive: &Archive, now: DateTime<Utc>) -> Result<usize> {
    let published = archive
        .published::<Release>()
        .await?
        .context("no published Floorist release")?;
    let keep_from = now - KEEP_FOR;
    let listed = archive.list().await?;
    let kept_states = kept_states(&listed, &published.state_key, keep_from);
    let mut kept_files = file_keys(&published.value);
    for state in kept_states
        .iter()
        .filter(|state| **state != published.state_key)
    {
        let release = archive
            .read_json::<Release>(state)
            .await?
            .with_context(|| format!("kept checkpoint {state} is missing"))?
            .value;
        kept_files.extend(file_keys(&release));
    }
    let superseded = superseded(
        &listed,
        &kept_states,
        &kept_files,
        &published.value.id,
        keep_from,
    );
    archive.delete(&superseded).await?;
    Ok(superseded.len())
}

/// The published checkpoint, the ones written since `keep_from`, and those of the newest snapshots.
fn kept_states(listed: &[Listed], published: &str, keep_from: DateTime<Utc>) -> BTreeSet<String> {
    let mut snapshots = BTreeMap::new();
    for object in listed {
        if let Some(id) = snapshot_id(&object.key) {
            let newest = snapshots.entry(id).or_insert(object.modified);
            *newest = (*newest).max(object.modified);
        }
    }
    let mut newest_first = Vec::from_iter(snapshots);
    newest_first.sort_by_key(|(_, modified)| Reverse(*modified));
    listed
        .iter()
        .filter(|object| is_state(&object.key) && object.modified >= keep_from)
        .map(|object| object.key.clone())
        .chain(
            newest_first
                .into_iter()
                .take(KEPT_SNAPSHOTS)
                .map(|(id, _)| state_key(id)),
        )
        .chain([published.to_owned()])
        .collect()
}

/// Objects older than `keep_from` that nothing kept refers to: checkpoints, snapshots, and the
/// Parquet files of the published release. Other releases, such as a rebuild in progress, stay.
fn superseded(
    listed: &[Listed],
    kept_states: &BTreeSet<String>,
    kept_files: &BTreeSet<String>,
    release_id: &str,
    keep_from: DateTime<Utc>,
) -> Vec<String> {
    let release_files = format!("{RELEASES}{release_id}/");
    listed
        .iter()
        .filter(|object| object.modified < keep_from)
        .map(|object| object.key.as_str())
        .filter(|key| {
            if is_state(key) {
                !kept_states.contains(*key)
            } else if let Some(id) = snapshot_id(key) {
                !kept_states.contains(&state_key(id))
            } else {
                key.starts_with(&release_files)
                    && key.ends_with(".parquet")
                    && !kept_files.contains(*key)
            }
        })
        .map(str::to_owned)
        .collect()
}

fn file_keys(release: &Release) -> BTreeSet<String> {
    release
        .files()
        .iter()
        .map(|file| file.key.clone())
        .collect()
}

/// A snapshot is named after the checkpoint it publishes.
fn snapshot_id(key: &str) -> Option<&str> {
    key.strip_prefix(SNAPSHOTS)?
        .split_once('/')
        .map(|(id, _)| id)
}

fn is_state(key: &str) -> bool {
    key.starts_with(STATES) && key.ends_with(".json")
}

fn state_key(id: &str) -> String {
    format!("{STATES}{id}.json")
}

#[cfg(test)]
mod tests {
    use super::*;

    const PARTITION: &str = "releases/active/partition_start=2026-01-01";

    fn object(key: &str, modified: &str) -> Listed {
        Listed {
            key: key.to_owned(),
            modified: modified.parse().unwrap(),
        }
    }

    fn keys<const N: usize>(keys: [&str; N]) -> BTreeSet<String> {
        keys.into_iter().map(str::to_owned).collect()
    }

    #[test]
    fn deletes_only_old_objects_that_nothing_kept_refers_to() {
        // Monday's first sync, after Thursday's last one published snapshot "thursday".
        let now: DateTime<Utc> = "2027-01-04T15:10:00Z".parse().unwrap();
        let (old, today) = ("2026-12-29T21:40:00Z", "2027-01-04T15:06:00Z");
        let listed = [
            object("manifest.txt", today),
            object("state/older.json", "2026-12-28T21:40:00Z"),
            object("state/old.json", old),
            object("state/between.json", old),
            object("state/thursday.json", "2026-12-31T21:40:00Z"),
            object("state/during-sync.json", "2027-01-04T15:05:00Z"),
            object("state/published.json", today),
            object(
                "snapshots/older/partition_start=2026-01-01/manifest.txt",
                "2026-12-28T21:41:00Z",
            ),
            object(
                "snapshots/old/partition_start=2026-01-01/manifest.txt",
                "2026-12-29T21:41:00Z",
            ),
            object(
                "snapshots/thursday/partition_start=2026-01-01/manifest.txt",
                "2026-12-31T21:41:00Z",
            ),
            object(
                "snapshots/published/partition_start=2026-01-01/manifest.txt",
                today,
            ),
            object(&format!("{PARTITION}/read-by-thursday.parquet"), old),
            object(&format!("{PARTITION}/replaced.parquet"), old),
            object(&format!("{PARTITION}/published.parquet"), today),
            object(
                &format!("{PARTITION}/uploaded-by-another-run.parquet"),
                today,
            ),
            object("releases/active/rebuild.json", old),
            object(
                "releases/earlier/partition_start=2026-01-01/unread.parquet",
                old,
            ),
        ];
        let kept = kept_states(&listed, "state/published.json", now - KEEP_FOR);
        assert_eq!(
            kept,
            keys([
                "state/during-sync.json",
                "state/published.json",
                "state/thursday.json"
            ])
        );
        let kept_files = keys([
            &format!("{PARTITION}/published.parquet"),
            &format!("{PARTITION}/read-by-thursday.parquet"),
        ]);
        assert_eq!(
            BTreeSet::from_iter(superseded(
                &listed,
                &kept,
                &kept_files,
                "active",
                now - KEEP_FOR
            )),
            keys([
                &format!("{PARTITION}/replaced.parquet"),
                "snapshots/old/partition_start=2026-01-01/manifest.txt",
                "snapshots/older/partition_start=2026-01-01/manifest.txt",
                "state/between.json",
                "state/old.json",
                "state/older.json",
            ])
        );
    }

    #[test]
    fn names_a_snapshot_after_its_checkpoint() {
        let id = "fda95c25-d7d7-4ec2-b9c3-4d90b81cda95";
        let root = crate::clients::glue::snapshot_root(&format!("state/{id}.json")).unwrap();
        assert_eq!(
            snapshot_id(&format!("{root}partition_start=2026-01-01/manifest.txt")),
            Some(id)
        );
        assert_eq!(state_key(id), format!("state/{id}.json"));
    }
}
