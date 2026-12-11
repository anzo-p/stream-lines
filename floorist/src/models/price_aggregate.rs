use std::{io::Write, sync::Arc};

use anyhow::Result;
use arrow_array::{
    ArrayRef, BooleanArray, Float64Array, RecordBatch, StringArray, TimestampMillisecondArray,
};
use arrow_schema::{DataType, Field, Schema, TimeUnit};
use chrono::{DateTime, Utc};
use parquet::{arrow::ArrowWriter, basic::Compression, file::properties::WriterProperties};
use serde::Deserialize;

#[derive(Debug, Deserialize)]
#[cfg_attr(test, derive(serde::Serialize))]
#[serde(rename_all = "camelCase")]
pub struct PriceAggregate {
    #[serde(rename(deserialize = "_time"))]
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

impl PriceAggregate {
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

pub fn write_parquet(destination: impl Write + Send, prices: &[PriceAggregate]) -> Result<()> {
    let mut writer = PriceAggregateWriter::new(destination)?;
    writer.write(prices)?;
    writer.finish()
}

pub struct PriceAggregateWriter<W: Write> {
    schema: Arc<Schema>,
    writer: ArrowWriter<W>,
}

impl<W: Write + Send> PriceAggregateWriter<W> {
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

    pub fn write(&mut self, prices: &[PriceAggregate]) -> Result<()> {
        for batch in prices.chunks(16_384) {
            let columns: Vec<ArrayRef> = vec![
                Arc::new(
                    TimestampMillisecondArray::from_iter_values(
                        batch
                            .iter()
                            .map(|price| price.market_timestamp.timestamp_millis()),
                    )
                    .with_timezone("UTC"),
                ),
                Arc::new(StringArray::from_iter_values(
                    batch.iter().map(|price| &price.ticker),
                )),
                Arc::new(StringArray::from_iter_values(
                    batch.iter().map(|price| &price.company),
                )),
                Arc::new(BooleanArray::from_iter(
                    batch.iter().map(|price| Some(price.regular_trading_hours)),
                )),
                Arc::new(float_column(batch, |price| price.opening_price)),
                Arc::new(float_column(batch, |price| price.closing_price)),
                Arc::new(float_column(batch, |price| price.high_price)),
                Arc::new(float_column(batch, |price| price.low_price)),
                Arc::new(float_column(batch, |price| price.volume_weighted_avg_price)),
                Arc::new(float_column(batch, |price| price.total_trading_value)),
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

fn float_column(prices: &[PriceAggregate], field: impl Fn(&PriceAggregate) -> f64) -> Float64Array {
    Float64Array::from_iter_values(prices.iter().map(field))
}

#[cfg(test)]
impl PriceAggregate {
    #[track_caller]
    pub(crate) fn assert_conforms_to_shared_schema(&self) {
        let row = serde_json::to_value(self).expect("serialize PriceAggregate");
        let schema: serde_json::Value = serde_json::from_str(include_str!(
            "../../../protocol/json-schema/price-aggregate.v1.schema.json"
        ))
        .expect("parse price-aggregate.v1.schema.json");
        let validator = jsonschema::draft202012::options()
            .should_validate_formats(true)
            .build(&schema)
            .expect("build validator for price-aggregate.v1.schema.json");
        let violations = validator
            .iter_errors(&row)
            .map(|error| error.to_string())
            .collect::<Vec<_>>();
        assert!(
            violations.is_empty(),
            "PriceAggregate row {row} does not comply with price-aggregate.v1.schema.json\n{}",
            violations.join("\n")
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::datasets::{DATASET_REGISTRY, PUBLISHED_DATASET_NAME, SEMI_HOURLY_PRICES};
    use parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;
    use serde_json::Value;

    #[test]
    fn price_aggregate_conforms_to_shared_json_schema() {
        let price = PriceAggregate {
            market_timestamp: "2026-11-25T13:00:00Z".parse().unwrap(),
            ticker: "AAPL".to_owned(),
            company: "Apple Inc.".to_owned(),
            regular_trading_hours: false,
            opening_price: 240.0,
            closing_price: 240.75,
            high_price: 241.0,
            low_price: 239.5,
            volume_weighted_avg_price: 240.5,
            total_trading_value: 240_500.0,
        };
        price.assert_conforms_to_shared_schema();
    }

    #[test]
    fn semi_hourly_parquet_matches_dataset_registry() {
        let registry: Value = serde_json::from_str(DATASET_REGISTRY).unwrap();
        let athena = &registry["datasets"][SEMI_HOURLY_PRICES]["athena"];
        assert_eq!(athena["table"], PUBLISHED_DATASET_NAME);
        let columns = athena["columns"]
            .as_array()
            .expect("Athena columns in datasets.json");

        let mut file = tempfile::tempfile().unwrap();
        write_parquet(&mut file, &[]).unwrap();
        let parquet = ParquetRecordBatchReaderBuilder::try_new(file).unwrap();
        let fields = parquet.schema().fields();
        assert_eq!(
            fields.len(),
            columns.len(),
            "{SEMI_HOURLY_PRICES} column count"
        );
        for (field, column) in fields.iter().zip(columns) {
            let name = column["name"].as_str().unwrap();
            let (expected_type, expected_glue) = match column["arrowType"].as_str().unwrap() {
                "timestamp" => {
                    assert_eq!(column["unit"], "millisecond", "{name} timestamp precision");
                    let timezone = column["timezone"].as_str().unwrap();
                    (
                        DataType::Timestamp(TimeUnit::Millisecond, Some(timezone.into())),
                        "timestamp",
                    )
                }
                "utf8" => (DataType::Utf8, "string"),
                "boolean" => (DataType::Boolean, "boolean"),
                "float64" => (DataType::Float64, "double"),
                other => panic!("unsupported Arrow type {other} for {name} in datasets.json"),
            };
            assert_eq!(
                column["glueType"], expected_glue,
                "{name} glueType must match arrowType"
            );
            assert_eq!(
                field.name(),
                name,
                "{SEMI_HOURLY_PRICES} Parquet column name"
            );
            assert_eq!(field.data_type(), &expected_type, "{name} Parquet type");
            assert_eq!(
                field.is_nullable(),
                column["nullable"].as_bool().unwrap(),
                "{name} Parquet nullability"
            );
        }
    }
}
