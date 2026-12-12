use anyhow::{Context, Result, bail};
use futures_util::{StreamExt, TryStreamExt, stream};

use crate::clients::{
    glue::{ManifestTable, Projection, PublishedTable, is_current, snapshot_root},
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
        let existing = match publisher.current(archive).await? {
            PublishedTable::OtherArchive => return Ok(false),
            PublishedTable::Missing => None,
            PublishedTable::Archive(table) => Some(*table),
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
        let input = publisher.definition().table_input(Projection::new(
            archive.s3_url(&root),
            release.partition_start(first.from)?,
            release.partition_start(last.from)?,
            release.period,
        ))?;
        if existing
            .as_ref()
            .is_some_and(|table| is_current(table, &input))
        {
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
            && publisher.activate(existing, input).await?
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
