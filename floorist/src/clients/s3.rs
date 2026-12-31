use std::path::Path;

use anyhow::{Context, Result, bail, ensure};
use aws_config::SdkConfig;
use aws_sdk_s3::{
    Client,
    operation::{
        get_object::GetObjectOutput, head_object::HeadObjectOutput,
        put_object::builders::PutObjectFluentBuilder,
    },
    primitives::ByteStream,
    types::{Delete, ObjectIdentifier},
};
use chrono::{DateTime, NaiveDate, Utc};
use serde::{Serialize, de::DeserializeOwned};
use uuid::Uuid;

use crate::{parquet::Destination, partition};

use super::load_aws_config;

// Paths below a dataset's archive root, {prefix}/{table}/:
//   manifest.txt                     the active release, with its checkpoint in metadata
//   state/{id}.json                  release checkpoints
//   snapshots/{id}/...               Athena partition manifests of a checkpoint
//   releases/{release}/...           Parquet files and rebuild checkpoints
const MANIFEST_FILE: &str = "manifest.txt";
pub(crate) const SNAPSHOTS: &str = "snapshots/";

/// One dataset's archive in S3.
pub struct Archive {
    client: Client,
    bucket: String,
    prefix: String,
}

pub struct Stored<T> {
    pub value: T,
    pub etag: String,
}

pub struct Published<T> {
    pub value: T,
    pub etag: String,
    pub state_key: String,
}

/// An object of the archive, keyed below the archive root.
pub struct Listed {
    pub key: String,
    pub modified: DateTime<Utc>,
}

impl Archive {
    pub async fn connect(destination: Destination, table: &str) -> Result<(Self, SdkConfig)> {
        let Destination::S3 { bucket, key } = destination else {
            bail!("use an s3://bucket/prefix destination for sync or rebuild");
        };
        let prefix = archive_prefix(&key, table)?;
        let config = load_aws_config().await?;
        let archive = Self {
            client: Client::new(&config),
            bucket,
            prefix,
        };
        Ok((archive, config))
    }

    pub async fn upload_parquet(&self, key: &str, path: &Path) -> Result<()> {
        upload_new_file(&self.client, &self.bucket, &self.key(key), path).await
    }

    /// Athena reads the manifest body while Floorist reads its referenced checkpoint.
    /// A single conditional object write publishes both references together.
    pub async fn published<T: DeserializeOwned>(&self) -> Result<Option<Published<T>>> {
        let Some(manifest) = self.head_published_manifest().await? else {
            return Ok(None);
        };
        let etag = manifest
            .e_tag()
            .context("published manifest has no ETag")?
            .to_owned();
        let state_key = manifest
            .metadata()
            .and_then(|metadata| metadata.get("state-key"))
            .context("published manifest is missing its checkpoint reference")?;
        let state = self
            .read_json(state_key)
            .await?
            .context("published checkpoint is missing")?;
        Ok(Some(Published {
            value: state.value,
            etag,
            state_key: state_key.to_owned(),
        }))
    }

    pub async fn is_active(&self, state_key: &str) -> Result<bool> {
        let manifest = self.head_published_manifest().await?;
        Ok(manifest
            .as_ref()
            .and_then(|object| object.metadata())
            .and_then(|metadata| metadata.get("state-key"))
            .is_some_and(|active| active == state_key))
    }

    pub fn s3_url(&self, relative: &str) -> String {
        format!("s3://{}/{}", self.bucket, self.key(relative))
    }

    pub async fn list(&self) -> Result<Vec<Listed>> {
        let root = self.key("");
        let mut pages = self
            .client
            .list_objects_v2()
            .bucket(&self.bucket)
            .prefix(&root)
            .into_paginator()
            .send();
        let mut listed = Vec::new();
        while let Some(page) = pages.next().await {
            for object in page.context("list the archive")?.contents() {
                let key = object.key().context("listed object has no key")?;
                let modified = object
                    .last_modified()
                    .with_context(|| format!("listed object {key} has no modification time"))?;
                listed.push(Listed {
                    key: key
                        .strip_prefix(&root)
                        .with_context(|| format!("listed object {key} is outside the archive"))?
                        .to_owned(),
                    modified: DateTime::from_timestamp(modified.secs(), modified.subsec_nanos())
                        .with_context(|| format!("listed object {key} has no valid time"))?,
                });
            }
        }
        Ok(listed)
    }

    pub async fn delete(&self, keys: &[String]) -> Result<()> {
        // DeleteObjects takes at most 1,000 keys.
        for batch in keys.chunks(1000) {
            let objects = batch
                .iter()
                .map(|key| ObjectIdentifier::builder().key(self.key(key)).build())
                .collect::<Result<Vec<_>, _>>()?;
            let output = self
                .client
                .delete_objects()
                .bucket(&self.bucket)
                .delete(
                    Delete::builder()
                        .set_objects(Some(objects))
                        .quiet(true)
                        .build()?,
                )
                .send()
                .await
                .context("delete superseded objects")?;
            if let Some(error) = output.errors().first() {
                bail!(
                    "S3 did not delete {}: {}",
                    error.key().unwrap_or("an object"),
                    error.message().unwrap_or("no reason given")
                );
            }
        }
        Ok(())
    }

    pub async fn stage_manifest(
        &self,
        root: &str,
        start: NaiveDate,
        parquet_key: &str,
    ) -> Result<()> {
        let key = format!("{root}{}={start}/{MANIFEST_FILE}", partition::KEY);
        let manifest = format!("{}\n", self.s3_url(parquet_key));
        let result = self
            .put(&key)
            .if_none_match("*")
            .content_type("text/plain")
            .body(ByteStream::from(manifest.clone().into_bytes()))
            .send()
            .await;
        match result {
            Ok(_) => Ok(()),
            Err(error)
                if error
                    .raw_response()
                    .is_some_and(|response| response.status().as_u16() == 412) =>
            {
                let existing = self
                    .get(&key)
                    .await?
                    .context("partition manifest disappeared")?;
                let current = existing.body.collect().await?.into_bytes();
                ensure!(
                    current.as_ref() == manifest.as_bytes(),
                    "existing partition manifest differs at {key}"
                );
                Ok(())
            }
            Err(error) => Err(error).with_context(|| format!("stage partition manifest {key}")),
        }
    }

    pub async fn publish<'a>(
        &self,
        state: &impl Serialize,
        parquet_keys: impl Iterator<Item = &'a str>,
        expected_etag: Option<&str>,
    ) -> Result<String> {
        use std::fmt::Write as _;

        let state_key = format!("state/{}.json", Uuid::new_v4());
        self.write_json(&state_key, state, None).await?;
        let mut manifest = String::new();
        for key in parquet_keys {
            writeln!(manifest, "s3://{}/{}", self.bucket, self.key(key))?;
        }
        commit(
            self.put(MANIFEST_FILE)
                .metadata("state-key", state_key)
                .content_type("text/plain")
                .body(ByteStream::from(manifest.into_bytes())),
            expected_etag,
        )
        .await
        .context("publish the Athena manifest")
    }

    pub async fn read_json<T: DeserializeOwned>(&self, key: &str) -> Result<Option<Stored<T>>> {
        let Some(object) = self.get(key).await? else {
            return Ok(None);
        };
        let etag = object.e_tag().context("checkpoint has no ETag")?.to_owned();
        let body = object
            .body
            .collect()
            .await
            .with_context(|| format!("read {key}"))?;
        let value =
            serde_json::from_slice(&body.into_bytes()).with_context(|| format!("decode {key}"))?;
        Ok(Some(Stored { value, etag }))
    }

    pub async fn write_json(
        &self,
        key: &str,
        value: &impl Serialize,
        expected_etag: Option<&str>,
    ) -> Result<String> {
        commit(
            self.put(key)
                .content_type("application/json")
                .body(ByteStream::from(serde_json::to_vec(value)?)),
            expected_etag,
        )
        .await
        .with_context(|| format!("write {key}"))
    }

    async fn head_published_manifest(&self) -> Result<Option<HeadObjectOutput>> {
        let key = MANIFEST_FILE;
        let response = self
            .client
            .head_object()
            .bucket(&self.bucket)
            .key(self.key(key))
            .send()
            .await;
        match response {
            Ok(object) => Ok(Some(object)),
            Err(error)
                if error
                    .raw_response()
                    .is_some_and(|response| response.status().as_u16() == 404) =>
            {
                Ok(None)
            }
            Err(error) => Err(error).with_context(|| format!("read metadata for {key} from S3")),
        }
    }

    async fn get(&self, key: &str) -> Result<Option<GetObjectOutput>> {
        let response = self
            .client
            .get_object()
            .bucket(&self.bucket)
            .key(self.key(key))
            .send()
            .await;
        match response {
            Ok(object) => Ok(Some(object)),
            Err(error)
                if error
                    .as_service_error()
                    .is_some_and(|error| error.is_no_such_key()) =>
            {
                Ok(None)
            }
            Err(error) => Err(error).with_context(|| format!("read {key} from S3")),
        }
    }

    fn put(&self, key: &str) -> PutObjectFluentBuilder {
        self.client
            .put_object()
            .bucket(&self.bucket)
            .key(self.key(key))
    }

    fn key(&self, relative: &str) -> String {
        format!("{}/{relative}", self.prefix)
    }
}

/// The dataset's archive root below the destination prefix.
fn archive_prefix(destination_key: &str, table: &str) -> Result<String> {
    let prefix = format!("{}/{table}", destination_key.trim_end_matches('/'));
    ensure!(
        prefix.split('/').all(valid_component),
        "S3 prefix components must use letters, digits, dot, underscore, or hyphen"
    );
    Ok(prefix)
}

pub(crate) async fn upload_new_file(
    client: &Client,
    bucket: &str,
    key: &str,
    path: &Path,
) -> Result<()> {
    let result = client
        .put_object()
        .bucket(bucket)
        .key(key)
        .if_none_match("*")
        .body(
            ByteStream::from_path(path)
                .await
                .context("open staged Parquet file")?,
        )
        .send()
        .await;
    match result {
        Ok(_) => Ok(()),
        Err(error)
            if error.raw_response().is_some_and(|response| {
                matches!(response.status().as_u16(), 409 | 412)
            }) =>
        {
            Err(error).with_context(|| {
                format!("S3 could not create s3://{bucket}/{key} because it already exists or another write conflicted. Choose a new key.")
            })
        }
        Err(error) => Err(error).with_context(|| format!("upload staged output to s3://{bucket}/{key}")),
    }
}

async fn commit(request: PutObjectFluentBuilder, expected_etag: Option<&str>) -> Result<String> {
    let request = match expected_etag {
        Some(etag) => request.if_match(etag),
        None => request.if_none_match("*"),
    };
    let result = request.send().await;
    if let Err(error) = &result
        && error
            .raw_response()
            .is_some_and(|response| matches!(response.status().as_u16(), 409 | 412))
    {
        bail!("S3 state changed during this run. Check the latest checkpoint before retrying.");
    }
    Ok(result?
        .e_tag()
        .context("S3 write returned no ETag")?
        .to_owned())
}

pub fn valid_component(value: &str) -> bool {
    !value.is_empty()
        && value != "."
        && value != ".."
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'-' | b'_'))
}

#[cfg(test)]
mod tests {
    #[test]
    fn each_dataset_has_its_own_archive_below_the_prefix() {
        for key in ["parquet", "parquet/"] {
            assert_eq!(
                super::archive_prefix(key, "securities_semi_hourly_prices").unwrap(),
                "parquet/securities_semi_hourly_prices"
            );
        }
        assert!(super::archive_prefix("", "securities_semi_hourly_prices").is_err());
        assert!(
            super::archive_prefix("parquet/../other", "securities_semi_hourly_prices").is_err()
        );
    }
}
