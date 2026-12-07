use anyhow::{Result, ensure};
use chrono::{DateTime, NaiveDate, Utc};
use serde::{Deserialize, Serialize};

use crate::{
    clients::{
        influx::Influx,
        s3::{Archive, Stored, valid_component},
    },
    partition::{PartitionPeriod, Window},
    release::{publication::commit_checkpoint, state::Release},
};

use super::export::export_partition;

#[derive(Serialize, Deserialize)]
struct Rebuild {
    release: Release,
    cutoff: DateTime<Utc>,
    base_etag: Option<String>,
}

impl Rebuild {
    fn matches(&self, id: &str, history: &Window) -> bool {
        self.release.id == id && self.release.from == history.start && self.cutoff == history.end
    }
}

fn dated_release_id(name: &str, date: NaiveDate) -> Result<String> {
    ensure!(
        valid_component(name),
        "release name must use letters, digits, dot, underscore, or hyphen"
    );
    if name.rsplit_once('_').is_some_and(|(_, suffix)| {
        suffix.len() == 8
            && suffix.bytes().all(|byte| byte.is_ascii_digit())
            && NaiveDate::parse_from_str(suffix, "%Y%m%d").is_ok()
    }) {
        return Ok(name.to_owned());
    }
    Ok(format!(
        "{}_{}",
        name.replace('-', "_"),
        date.format("%Y%m%d")
    ))
}

async fn checkpoint_from_before_release_ids_were_dated(
    archive: &Archive,
    name: &str,
    history: &Window,
    base_etag: Option<&str>,
) -> Result<Option<(String, Stored<Rebuild>)>> {
    let key = format!("releases/{name}/rebuild.json");
    let Some(stored) = archive.read_json::<Rebuild>(&key).await? else {
        return Ok(None);
    };
    let is_this_rebuild =
        stored.value.matches(name, history) && stored.value.base_etag.as_deref() == base_etag;
    Ok(is_this_rebuild.then_some((key, stored)))
}

pub(crate) async fn run(
    source: &Influx,
    archive: &Archive,
    name: String,
    history: Window,
    batch_days: u32,
    period: Option<PartitionPeriod>,
) -> Result<()> {
    let now = Utc::now();
    let mut id = dated_release_id(&name, now.date_naive())?;
    ensure!(
        history.start < history.end,
        "--from must be earlier than --to"
    );
    ensure!(history.end <= now, "cutoff must be in the past");
    let active = archive.published::<Release>().await?;
    if let Some(active) = &active {
        if active.value.id == id {
            active.value.require_period(period)?;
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
    let mut checkpoint_key = format!("releases/{id}/rebuild.json");
    let mut saved = archive.read_json::<Rebuild>(&checkpoint_key).await?;
    if saved.is_none()
        && id != name
        && let Some((predated_key, predated)) =
            checkpoint_from_before_release_ids_were_dated(archive, &name, &history, base_etag)
                .await?
    {
        id = name;
        checkpoint_key = predated_key;
        saved = Some(predated);
    }
    println!("rebuilding release {id}");
    let (mut checkpoint, mut etag) = match saved {
        Some(stored) => {
            let checkpoint = stored.value;
            checkpoint.release.require_period(period)?;
            ensure!(
                checkpoint.matches(&id, &history),
                "rebuild dates differ from the saved checkpoint. Use the original dates or a new release ID."
            );
            ensure!(
                checkpoint.base_etag.as_deref() == base_etag,
                "the published release changed since this rebuild started. Start a new rebuild with sync paused."
            );
            (checkpoint, stored.etag)
        }
        None => {
            let period = period.or_else(|| active.as_ref().map(|active| active.value.period));
            let checkpoint = Rebuild {
                release: Release::new(id, history.start, period.unwrap_or_default()),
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
        let window = checkpoint.release.next_partition(checkpoint.cutoff)?;
        let file = export_partition(
            source,
            archive,
            &checkpoint.release,
            window,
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
    commit_checkpoint(
        archive,
        &checkpoint.release,
        checkpoint.base_etag.as_deref(),
    )
    .await?;
    println!(
        "published rebuilt release {} through {}",
        checkpoint.release.id,
        checkpoint.release.through()
    );
    Ok(())
}

fn has_rows(release: &Release) -> bool {
    release.files().iter().any(|file| file.rows > 0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dates_new_releases_and_preserves_a_dated_release_id_for_resume() {
        let day = "2026-12-05".parse().unwrap();
        let id = dated_release_id("monthly-partitions", day).unwrap();
        assert_eq!(id, "monthly_partitions_20261205");
        assert_eq!(dated_release_id(&id, day.succ_opt().unwrap()).unwrap(), id);
        assert!(dated_release_id("../monthly-partitions", day).is_err());
    }
}
