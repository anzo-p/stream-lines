use std::{
    fmt,
    path::{Path, PathBuf},
    str::FromStr,
};

use anyhow::{Context, Result, ensure};
use aws_sdk_s3::Client;
use tempfile::NamedTempFile;
use uuid::Uuid;

use crate::{
    clients::{load_aws_config, s3::upload_new_file},
    datasets::PUBLISHED_DATASET_NAME,
    models::price_aggregate::{PriceAggregate, write_parquet},
};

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
            *key = format!(
                "{prefix}/staging/{PUBLISHED_DATASET_NAME}/{}/prices.parquet",
                Uuid::new_v4()
            );
        }
        Ok(self)
    }

    pub async fn write(&self, prices: &[PriceAggregate]) -> Result<u64> {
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

        write_parquet(file.as_file_mut(), prices).context("encode Parquet file")?;
        let bytes = file.as_file().metadata()?.len();
        match self {
            Self::Local(path) => {
                file.persist_noclobber(path)
                    .with_context(|| format!("publish local output at {}", path.display()))?;
            }
            Self::S3 { bucket, key } => {
                let client = Client::new(&load_aws_config().await?);
                upload_new_file(&client, bucket, key, file.path()).await?;
            }
        }
        Ok(bytes)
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
                .strip_prefix("s3://bucket/parquet/staging/prices_30m/")
                .unwrap()
                .strip_suffix("/prices.parquet")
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
