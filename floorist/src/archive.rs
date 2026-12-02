use std::path::Path;

use anyhow::{Context, Result, bail, ensure};
use aws_sdk_s3::{
    Client,
    operation::{get_object::GetObjectOutput, put_object::builders::PutObjectFluentBuilder},
    primitives::ByteStream,
};
use serde::{Serialize, de::DeserializeOwned};
use uuid::Uuid;

use crate::parquet::{Destination, s3_client, upload_new_file};

const PUBLISHED_MANIFEST: &str = "published/bars_30m/manifest.txt";

pub struct Archive {
    client: Client,
    bucket: String,
    prefix: String,
}

pub struct Stored<T> {
    pub value: T,
    pub etag: String,
}

impl Archive {
    pub async fn connect(destination: Destination) -> Result<Self> {
        let Destination::S3 { bucket, key } = destination else {
            bail!("use an s3://bucket/prefix destination for sync or rebuild");
        };
        let prefix = key.trim_end_matches('/');
        ensure!(
            !prefix.is_empty() && prefix.split('/').all(valid_component),
            "S3 prefix components must use letters, digits, dot, underscore, or hyphen"
        );
        Ok(Self {
            client: s3_client().await?,
            bucket,
            prefix: prefix.to_owned(),
        })
    }

    pub async fn upload_parquet(&self, key: &str, path: &Path) -> Result<()> {
        upload_new_file(&self.client, &self.bucket, &self.key(key), path).await
    }

    /// Athena reads the manifest body while Floorist reads its referenced checkpoint.
    /// A single conditional object write publishes both references together.
    pub async fn published<T: DeserializeOwned>(&self) -> Result<Option<Stored<T>>> {
        let Some(manifest) = self.get(PUBLISHED_MANIFEST).await? else {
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
        Ok(Some(Stored {
            value: state.value,
            etag,
        }))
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
            self.put(PUBLISHED_MANIFEST)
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
