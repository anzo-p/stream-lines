use std::{
    fmt,
    path::{Path, PathBuf},
    str::FromStr,
};

use anyhow::{Context, Result, ensure};
use aws_sdk_s3::{Client, primitives::ByteStream};
use tempfile::NamedTempFile;
use uuid::Uuid;

use crate::bars::{Bar, write_parquet};

#[derive(Clone)]
pub enum Destination {
    Local(PathBuf),
    S3 { bucket: String, key: String },
}

impl FromStr for Destination {
    type Err = anyhow::Error;

    fn from_str(value: &str) -> Result<Self> {
        if let Some(location) = value.strip_prefix("s3://") {
            let (bucket, key) = location.split_once('/').context("use s3://bucket/key")?;
            ensure!(!bucket.is_empty() && !key.is_empty(), "use s3://bucket/key");
            Ok(Self::S3 {
                bucket: bucket.into(),
                key: key.into(),
            })
        } else {
            ensure!(!value.is_empty(), "output path must be nonempty");
            Ok(Self::Local(value.into()))
        }
    }
}

impl fmt::Display for Destination {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Local(path) => write!(f, "{}", path.display()),
            Self::S3 { bucket, key } => write!(f, "s3://{bucket}/{key}"),
        }
    }
}

impl Destination {
    pub fn for_single_export(mut self) -> Result<Self> {
        if let Self::S3 { key, .. } = &mut self
            && !key
                .rsplit_once('.')
                .is_some_and(|(_, extension)| extension.eq_ignore_ascii_case("parquet"))
        {
            let prefix = key.trim_end_matches('/');
            ensure!(
                !prefix.is_empty(),
                "provide an S3 prefix or Parquet file key"
            );
            *key = format!("{prefix}/staging/bars_30m/{}/bars.parquet", Uuid::new_v4());
        }
        Ok(self)
    }

    pub async fn write(&self, bars: &[Bar]) -> Result<u64> {
        let mut file = match self {
            Self::Local(path) => {
                let dir = path
                    .parent()
                    .filter(|parent| !parent.as_os_str().is_empty());
                NamedTempFile::new_in(dir.unwrap_or(Path::new(".")))
            }
            Self::S3 { .. } => NamedTempFile::new(),
        }
        .context("create temporary Parquet file")?;

        write_parquet(file.as_file_mut(), bars).context("encode Parquet file")?;
        let bytes = file.as_file().metadata()?.len();
        match self {
            Self::Local(path) => {
                file.persist_noclobber(path)
                    .with_context(|| format!("publish local output at {}", path.display()))?;
            }
            Self::S3 { bucket, key } => {
                let client = s3_client().await?;
                upload_new_file(&client, bucket, key, file.path()).await?;
            }
        }
        Ok(bytes)
    }
}

pub async fn s3_client() -> Result<Client> {
    let aws = aws_config::load_defaults(aws_config::BehaviorVersion::latest()).await;
    aws.region()
        .context("set AWS_REGION or configure an AWS profile region")?;
    Ok(Client::new(&aws))
}

pub async fn upload_new_file(client: &Client, bucket: &str, key: &str, path: &Path) -> Result<()> {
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn single_export_stages_below_an_s3_prefix_with_or_without_a_trailing_slash() {
        for uri in ["s3://bucket/parquet", "s3://bucket/parquet/"] {
            let destination: Destination = uri.parse().unwrap();
            let resolved = destination.for_single_export().unwrap().to_string();
            let run = resolved
                .strip_prefix("s3://bucket/parquet/staging/bars_30m/")
                .unwrap()
                .strip_suffix("/bars.parquet")
                .unwrap();
            assert!(Uuid::parse_str(run).is_ok());
        }
    }

    #[test]
    fn single_export_preserves_an_explicit_parquet_key_or_local_path() {
        for value in ["s3://bucket/parquet/sample.parquet", "sample.parquet"] {
            let destination: Destination = value.parse().unwrap();
            assert_eq!(destination.for_single_export().unwrap().to_string(), value);
        }
    }
}
