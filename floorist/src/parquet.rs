use std::{
    fmt,
    io::Write,
    path::{Path, PathBuf},
    str::FromStr,
    sync::Arc,
};

use ::parquet::{arrow::ArrowWriter, basic::Compression, file::properties::WriterProperties};
use anyhow::{Context, Result, ensure};
use arrow_array::{
    ArrayRef, BooleanArray, Float64Array, RecordBatch, StringArray, TimestampMillisecondArray,
};
use arrow_schema::{DataType, Field, Schema, TimeUnit};
use aws_sdk_s3::Client;
use tempfile::NamedTempFile;
use uuid::Uuid;

use crate::{
    clients::{load_aws_config, s3::upload_new_file},
    datasets::{Column, ColumnValue, Dataset, Row, Tag},
};

// One row group per file at current sizes; arrays are built in smaller batches.
const ROW_GROUP_ROWS: usize = 1_048_576;
const BATCH_ROWS: usize = 16_384;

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
    pub fn for_single_export(mut self, table: &str) -> Result<Self> {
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
                "{prefix}/staging/{table}/{}/{table}.parquet",
                Uuid::new_v4()
            );
        }
        Ok(self)
    }

    pub async fn write(&self, dataset: &Dataset, rows: &[Row]) -> Result<u64> {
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

        write_parquet(file.as_file_mut(), dataset, rows).context("encode Parquet file")?;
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

pub fn write_parquet(
    destination: impl Write + Send,
    dataset: &Dataset,
    rows: &[Row],
) -> Result<()> {
    let mut writer = RowWriter::new(destination, dataset)?;
    writer.write(rows)?;
    writer.finish()
}

/// Writes rows to Parquet with one column per dataset column.
pub struct RowWriter<W: Write> {
    columns: Vec<Column>,
    schema: Arc<Schema>,
    writer: ArrowWriter<W>,
}

impl<W: Write + Send> RowWriter<W> {
    pub fn new(destination: W, dataset: &Dataset) -> Result<Self> {
        let schema = Arc::new(Schema::new(
            dataset
                .columns
                .iter()
                .map(|column| Field::new(&column.name, arrow_type(column), false))
                .collect::<Vec<_>>(),
        ));
        let properties = WriterProperties::builder()
            .set_max_row_group_row_count(Some(ROW_GROUP_ROWS))
            .set_compression(Compression::ZSTD(Default::default()))
            .build();
        let writer = ArrowWriter::try_new(destination, Arc::clone(&schema), Some(properties))?;
        Ok(Self {
            columns: dataset.columns.clone(),
            schema,
            writer,
        })
    }

    pub fn write(&mut self, rows: &[Row]) -> Result<()> {
        for batch in rows.chunks(BATCH_ROWS) {
            let arrays = self
                .columns
                .iter()
                .map(|column| array(column, batch))
                .collect::<Result<Vec<_>>>()?;
            self.writer
                .write(&RecordBatch::try_new(Arc::clone(&self.schema), arrays)?)?;
        }

        Ok(())
    }

    pub fn finish(self) -> Result<()> {
        self.writer.close()?;
        Ok(())
    }
}

fn arrow_type(column: &Column) -> DataType {
    match &column.value {
        ColumnValue::Time { timezone } => {
            DataType::Timestamp(TimeUnit::Millisecond, Some(timezone.as_str().into()))
        }
        ColumnValue::Text { .. } => DataType::Utf8,
        ColumnValue::Flag { .. } => DataType::Boolean,
        ColumnValue::Float { .. } => DataType::Float64,
    }
}

fn array(column: &Column, rows: &[Row]) -> Result<ArrayRef> {
    let mismatch = || format!("row does not match column {}", column.name);
    Ok(match &column.value {
        ColumnValue::Time { timezone } => Arc::new(
            TimestampMillisecondArray::from_iter_values(
                rows.iter().map(|row| row.time.timestamp_millis()),
            )
            .with_timezone(timezone.as_str()),
        ),
        ColumnValue::Text { tag } => {
            let texts = rows
                .iter()
                .map(|row| match row.tags.get(*tag) {
                    Some(Tag::Text(text)) => Some(text.as_str()),
                    _ => None,
                })
                .collect::<Option<Vec<_>>>()
                .with_context(mismatch)?;
            Arc::new(StringArray::from_iter_values(texts))
        }
        ColumnValue::Flag { tag, .. } => {
            let flags = rows
                .iter()
                .map(|row| match row.tags.get(*tag) {
                    Some(Tag::Flag(flag)) => Some(Some(*flag)),
                    _ => None,
                })
                .collect::<Option<Vec<_>>>()
                .with_context(mismatch)?;
            Arc::new(BooleanArray::from_iter(flags))
        }
        ColumnValue::Float { field } => {
            let floats = rows
                .iter()
                .map(|row| row.fields.get(*field).copied())
                .collect::<Option<Vec<_>>>()
                .with_context(mismatch)?;
            Arc::new(Float64Array::from_iter_values(floats))
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::datasets::semi_hourly_prices;
    use ::parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;

    #[test]
    fn single_export_stages_below_an_s3_prefix_with_or_without_a_trailing_slash() {
        for uri in ["s3://bucket/parquet", "s3://bucket/parquet/"] {
            let destination: Destination = uri.parse().unwrap();
            let resolved = destination
                .for_single_export("securities_semi_hourly_prices")
                .unwrap()
                .to_string();
            let run = resolved
                .strip_prefix("s3://bucket/parquet/staging/securities_semi_hourly_prices/")
                .unwrap()
                .strip_suffix("/securities_semi_hourly_prices.parquet")
                .unwrap();
            assert!(Uuid::parse_str(run).is_ok());
        }
    }

    #[test]
    fn single_export_preserves_an_explicit_parquet_key_or_local_path() {
        for value in ["s3://bucket/parquet/sample.parquet", "sample.parquet"] {
            let destination: Destination = value.parse().unwrap();
            assert_eq!(
                destination
                    .for_single_export("securities_semi_hourly_prices")
                    .unwrap()
                    .to_string(),
                value
            );
        }
    }

    // Published partitions keep this layout. Changing it in datasets.json needs a rebuild.
    #[test]
    fn semi_hourly_prices_parquet_layout_is_unchanged() {
        let mut file = tempfile::tempfile().unwrap();
        write_parquet(&mut file, &semi_hourly_prices(), &[]).unwrap();
        let parquet = ParquetRecordBatchReaderBuilder::try_new(file).unwrap();
        let layout = parquet
            .schema()
            .fields()
            .iter()
            .map(|field| {
                (
                    field.name().as_str(),
                    field.data_type().clone(),
                    field.is_nullable(),
                )
            })
            .collect::<Vec<_>>();
        let timestamp = DataType::Timestamp(TimeUnit::Millisecond, Some("UTC".into()));
        assert_eq!(
            layout,
            [
                ("market_timestamp", timestamp, false),
                ("ticker", DataType::Utf8, false),
                ("company", DataType::Utf8, false),
                ("regular_trading_hours", DataType::Boolean, false),
                ("opening_price", DataType::Float64, false),
                ("closing_price", DataType::Float64, false),
                ("high_price", DataType::Float64, false),
                ("low_price", DataType::Float64, false),
                ("volume_weighted_avg_price", DataType::Float64, false),
                ("total_trading_value", DataType::Float64, false),
            ]
        );
    }

    #[test]
    fn rejects_rows_that_do_not_match_the_columns() {
        let row = Row {
            time: "2026-11-25T13:00:00Z".parse().unwrap(),
            tags: vec![Tag::Flag(true)],
            fields: vec![],
        };
        let error = write_parquet(Vec::new(), &semi_hourly_prices(), &[row]).unwrap_err();
        assert!(
            error
                .to_string()
                .contains("row does not match column ticker")
        );
    }
}
