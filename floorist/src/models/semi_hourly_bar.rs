use std::{io::Write, sync::Arc};

use anyhow::Result;
use arrow_array::{
    ArrayRef, BooleanArray, Float64Array, RecordBatch, StringArray, TimestampMillisecondArray,
};
use arrow_schema::{DataType, Field, Schema, TimeUnit};
use chrono::{DateTime, Utc};
use parquet::{arrow::ArrowWriter, basic::Compression, file::properties::WriterProperties};
use serde::Deserialize;

pub(crate) const DATASET_NAME: &str = "bars_30m";
pub(crate) const PARQUET_DATASET_DIR: &str = "semi_hourly_bar";

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Bar {
    #[serde(rename = "_time")]
    pub market_timestamp: DateTime<Utc>,
    pub ticker: String,
    pub company: String,
    pub regular_trading_hours: bool,
    pub opening_price: f64,
    pub closing_price: f64,
    pub high_price: f64,
    pub low_price: f64,
    pub volume_weighted_avg_price: f64,
    pub total_trading_value: f64,
}

impl Bar {
    pub fn key(&self) -> (DateTime<Utc>, &str, &str, bool) {
        (
            self.market_timestamp,
            &self.ticker,
            &self.company,
            self.regular_trading_hours,
        )
    }

    pub fn valid(&self) -> bool {
        !self.ticker.is_empty()
            && !self.company.is_empty()
            && self
                .market_timestamp
                .timestamp_subsec_nanos()
                .is_multiple_of(1_000_000)
            && [
                self.opening_price,
                self.closing_price,
                self.high_price,
                self.low_price,
                self.volume_weighted_avg_price,
                self.total_trading_value,
            ]
            .into_iter()
            .all(f64::is_finite)
    }
}

pub fn write_parquet(destination: impl Write + Send, bars: &[Bar]) -> Result<()> {
    let mut writer = BarWriter::new(destination)?;
    writer.write(bars)?;
    writer.finish()
}

pub struct BarWriter<W: Write> {
    schema: Arc<Schema>,
    writer: ArrowWriter<W>,
}

impl<W: Write + Send> BarWriter<W> {
    pub fn new(destination: W) -> Result<Self> {
        let timestamp = DataType::Timestamp(TimeUnit::Millisecond, Some("UTC".into()));
        let schema = Arc::new(Schema::new(vec![
            Field::new("market_timestamp", timestamp, false),
            Field::new("ticker", DataType::Utf8, false),
            Field::new("company", DataType::Utf8, false),
            Field::new("regular_trading_hours", DataType::Boolean, false),
            Field::new("opening_price", DataType::Float64, false),
            Field::new("closing_price", DataType::Float64, false),
            Field::new("high_price", DataType::Float64, false),
            Field::new("low_price", DataType::Float64, false),
            Field::new("volume_weighted_avg_price", DataType::Float64, false),
            Field::new("total_trading_value", DataType::Float64, false),
        ]));
        let properties = WriterProperties::builder()
            .set_max_row_group_row_count(Some(16_384))
            .set_compression(Compression::ZSTD(Default::default()))
            .build();
        let writer = ArrowWriter::try_new(destination, Arc::clone(&schema), Some(properties))?;
        Ok(Self { schema, writer })
    }

    pub fn write(&mut self, bars: &[Bar]) -> Result<()> {
        for batch in bars.chunks(16_384) {
            let columns: Vec<ArrayRef> = vec![
                Arc::new(
                    TimestampMillisecondArray::from_iter_values(
                        batch
                            .iter()
                            .map(|bar| bar.market_timestamp.timestamp_millis()),
                    )
                    .with_timezone("UTC"),
                ),
                Arc::new(StringArray::from_iter_values(
                    batch.iter().map(|bar| &bar.ticker),
                )),
                Arc::new(StringArray::from_iter_values(
                    batch.iter().map(|bar| &bar.company),
                )),
                Arc::new(BooleanArray::from_iter(
                    batch.iter().map(|bar| Some(bar.regular_trading_hours)),
                )),
                Arc::new(float_column(batch, |bar| bar.opening_price)),
                Arc::new(float_column(batch, |bar| bar.closing_price)),
                Arc::new(float_column(batch, |bar| bar.high_price)),
                Arc::new(float_column(batch, |bar| bar.low_price)),
                Arc::new(float_column(batch, |bar| bar.volume_weighted_avg_price)),
                Arc::new(float_column(batch, |bar| bar.total_trading_value)),
            ];
            self.writer
                .write(&RecordBatch::try_new(Arc::clone(&self.schema), columns)?)?;
        }

        Ok(())
    }

    pub fn finish(self) -> Result<()> {
        self.writer.close()?;
        Ok(())
    }
}

fn float_column(bars: &[Bar], field: impl Fn(&Bar) -> f64) -> Float64Array {
    Float64Array::from_iter_values(bars.iter().map(field))
}
