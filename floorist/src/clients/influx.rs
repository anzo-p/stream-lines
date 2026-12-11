use std::{env, ops::Range, time::Duration};

use anyhow::{Context, Result, bail, ensure};
use chrono::{DateTime, Utc};
use csv::{ReaderBuilder, StringRecord};
use reqwest::{Client, Url, header, redirect};

use crate::{datasets::semi_hourly_influx_measurement, models::price_aggregate::PriceAggregate};

const MAX_RESPONSE_BYTES: usize = 64 * 1024 * 1024;

pub struct Influx {
    client: Client,
    url: Url,
    bucket: String,
    measurement: String,
    authorization: header::HeaderValue,
}

impl Influx {
    pub fn from_env() -> Result<Self> {
        let url = env::var("INFLUXDB_URL")
            .context("set INFLUXDB_URL")?
            .parse()
            .context("invalid INFLUXDB_URL")?;
        let org = env::var("INFLUXDB_ORG").context("set INFLUXDB_ORG")?;
        let bucket = env::var("INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL")
            .context("set INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL")?;
        let token = env::var("INFLUXDB_TOKEN").context("set INFLUXDB_TOKEN")?;
        ensure!(
            !org.is_empty() && !bucket.is_empty() && !token.is_empty(),
            "InfluxDB organization, bucket, and token must be nonempty"
        );
        let client = Client::builder()
            .timeout(Duration::from_secs(120))
            .redirect(redirect::Policy::none())
            .build()
            .context("initialize InfluxDB HTTP client")?;
        let url = flux_url(url, &org)?;
        let mut authorization = header::HeaderValue::from_str(&format!("Token {token}"))
            .context("INFLUXDB_TOKEN contains an invalid HTTP header character")?;
        authorization.set_sensitive(true);
        Ok(Self {
            client,
            url,
            bucket: escape_flux_string(&bucket),
            measurement: escape_flux_string(&semi_hourly_influx_measurement()?),
            authorization,
        })
    }

    pub async fn read_prices(&self, window: Range<DateTime<Utc>>) -> Result<Vec<PriceAggregate>> {
        let from = window.start.to_rfc3339();
        let to = window.end.to_rfc3339();
        let bucket = &self.bucket;
        let measurement = &self.measurement;
        let query = format!(
            r#"from(bucket: "{bucket}")
  |> range(start: {from}, stop: {to})
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")"#
        );

        let mut response = self
            .client
            .post(self.url.clone())
            .header(header::AUTHORIZATION, self.authorization.clone())
            .header(header::CONTENT_TYPE, "application/vnd.flux")
            .header(header::ACCEPT, "application/csv")
            .body(query)
            .send()
            .await
            .context("query historical prices in InfluxDB")?;
        ensure!(
            response.status().is_success(),
            "InfluxDB query returned HTTP {}",
            response.status()
        );

        let mut body = Vec::new();
        while let Some(chunk) = response.chunk().await.context("read InfluxDB response")? {
            ensure!(
                chunk.len() <= MAX_RESPONSE_BYTES - body.len(),
                "InfluxDB response exceeded 64 MiB. Try a shorter window."
            );
            body.extend_from_slice(&chunk);
        }
        parse_prices(&body, window)
    }
}

fn escape_flux_string(value: &str) -> String {
    value
        .replace('\\', "\\\\")
        .replace('"', "\\\"")
        .replace("${", "\\${")
        .replace('\r', "\\r")
        .replace('\n', "\\n")
        .replace('\t', "\\t")
}

fn flux_url(mut url: Url, org: &str) -> Result<Url> {
    ensure!(
        matches!(url.scheme(), "http" | "https"),
        "INFLUXDB_URL must use HTTP or HTTPS"
    );
    ensure!(
        url.username().is_empty() && url.password().is_none(),
        "INFLUXDB_URL must omit credentials"
    );
    url.set_path(&format!(
        "{}/api/v2/query",
        url.path().trim_end_matches('/')
    ));
    url.set_query(None);
    url.set_fragment(None);
    url.query_pairs_mut().append_pair("org", org);
    Ok(url)
}

fn parse_prices(body: &[u8], window: Range<DateTime<Utc>>) -> Result<Vec<PriceAggregate>> {
    let mut reader = ReaderBuilder::new()
        .has_headers(false)
        .flexible(true)
        .from_reader(body);
    let mut prices: Vec<PriceAggregate> = Vec::new();
    let mut headers = None;
    let mut defaults = None;

    for record in reader.records() {
        let record = record.context("read Flux annotated CSV record")?;
        match record.get(0) {
            Some("#datatype" | "#group" | "#default") => {
                // Flux can start a new table with a different schema in the same response.
                if headers.take().is_some() {
                    defaults = None;
                }
                if record.get(0) == Some("#default") {
                    defaults = Some(record);
                }
            }
            Some("") if headers.is_none() => {
                ensure!(
                    record.get(1) != Some("error"),
                    "InfluxDB reported an error in the CSV response"
                );
                ensure!(
                    record.get(1) == Some("result") && record.get(2) == Some("table"),
                    "unexpected Flux CSV header"
                );
                headers = Some(record);
            }
            Some("") => {
                let headers = headers.as_ref().context("missing Flux CSV headers")?;
                ensure!(
                    record.get(1) != Some("error") || record.get(2) != Some("reference"),
                    "InfluxDB reported an error in the CSV response"
                );
                ensure!(record.len() == headers.len(), "incomplete Flux CSV record");
                let price: PriceAggregate = if let Some(defaults) = &defaults {
                    let with_defaults: StringRecord = record
                        .iter()
                        .enumerate()
                        .map(|(index, value)| {
                            if value.is_empty() {
                                defaults.get(index).unwrap_or("")
                            } else {
                                value
                            }
                        })
                        .collect();
                    with_defaults.deserialize(Some(headers))
                } else {
                    record.deserialize(Some(headers))
                }
                .context("decode historical price")?;
                ensure!(
                    price.valid(),
                    "invalid historical price for {} at {}",
                    price.ticker,
                    price.market_timestamp
                );
                ensure!(
                    window.contains(&price.market_timestamp),
                    "InfluxDB returned a price outside the requested window"
                );
                prices.push(price);
            }
            _ => bail!("unexpected record in Flux annotated CSV"),
        }
    }

    prices.sort_unstable_by(|a, b| a.key().cmp(&b.key()));
    ensure!(
        prices.windows(2).all(|pair| pair[0].key() != pair[1].key()),
        "duplicate InfluxDB point identity in export window"
    );
    Ok(prices)
}

#[cfg(test)]
mod tests {
    use super::*;

    // Fixture rows list values in this order after `_time`.
    const ROW_PROPERTIES: [&str; 9] = [
        "ticker",
        "company",
        "regularTradingHours",
        "openingPrice",
        "closingPrice",
        "highPrice",
        "lowPrice",
        "volumeWeightedAvgPrice",
        "totalTradingValue",
    ];

    /// Flux CSV header whose column names come from the shared Influx mapping.
    fn header() -> String {
        let registry: serde_json::Value =
            serde_json::from_str(crate::datasets::DATASET_REGISTRY).expect("parse datasets.json");
        let mapping_name =
            registry["datasets"][crate::datasets::SEMI_HOURLY_PRICES]["influx"]["mapping"]
                .as_str()
                .expect("Influx mapping name in datasets.json");
        let mapping = &registry["influxMappings"][mapping_name];
        let mapped: usize = ["tags", "fields"]
            .iter()
            .map(|kind| mapping[kind].as_object().map_or(0, |entries| entries.len()))
            .sum();
        assert_eq!(
            mapped,
            ROW_PROPERTIES.len(),
            "fixture columns vs influxMappings.{mapping_name}"
        );
        let timestamp = &mapping["timestamp"];
        assert_eq!(timestamp["property"], "marketTimestamp");
        let name = |property: &str| {
            mapping["tags"]
                .get(property)
                .or_else(|| mapping["fields"].get(property))
                .and_then(|spec| spec["name"].as_str())
                .unwrap_or_else(|| panic!("influxMappings.{mapping_name} has no {property}"))
                .to_owned()
        };
        let columns = std::iter::once(
            timestamp["exportColumn"]
                .as_str()
                .expect("timestamp exportColumn")
                .to_owned(),
        )
        .chain(ROW_PROPERTIES.iter().map(|property| name(property)))
        .collect::<Vec<_>>()
        .join(",");
        format!(
            "#group,false,false,false,true,true,true,false,false,false,false,false,false\n\
#datatype,string,long,dateTime:RFC3339,string,string,string,double,double,double,double,double,double\n\
#default,_result,,,,,,,,,,,\n\
,result,table,{columns}\n"
        )
    }

    const FIRST_PRICE: &str = ",,0,2026-11-25T14:30:00.123Z,ABC,\"ABC, Inc.\",true,1,2,3,1,2,100\n";
    const SECOND_PRICE: &str =
        ",,1,2026-11-25T14:30:00.123Z,ABC,\"ABC, Inc.\",false,1,2,3,1,2,100\n";

    fn window() -> Range<DateTime<Utc>> {
        "2026-11-25T00:00:00Z".parse().unwrap().."2026-11-26T00:00:00Z".parse().unwrap()
    }

    #[test]
    fn influx_price_aggregate_conforms_to_shared_json_schema() {
        let header = header();
        let response = format!("{header}{FIRST_PRICE}");
        let prices = parse_prices(response.as_bytes(), window()).unwrap();
        assert_eq!(
            prices.len(),
            1,
            "expected one price aggregate from the Influx fixture"
        );
        let registry: serde_json::Value =
            serde_json::from_str(crate::datasets::DATASET_REGISTRY).expect("parse datasets.json");
        let dataset = &registry["datasets"][crate::datasets::SEMI_HOURLY_PRICES];
        assert_eq!(dataset["schema"], "price-aggregate.v1.schema.json");
        prices[0].assert_conforms_to_shared_schema();
    }

    #[test]
    fn round_trips_wide_prices_across_flux_tables() {
        use arrow_array::{StringArray, TimestampMillisecondArray};
        use parquet::{arrow::arrow_reader::ParquetRecordBatchReaderBuilder, basic::Compression};
        use tempfile::tempfile;

        let header = header();
        let response = format!("{header}{FIRST_PRICE}\n{header}{SECOND_PRICE}");
        let prices = parse_prices(response.as_bytes(), window()).unwrap();
        assert_eq!(prices.len(), 2);
        assert!(!prices[0].regular_trading_hours);
        assert!(prices[1].regular_trading_hours);

        let mut file = tempfile().unwrap();
        crate::models::price_aggregate::write_parquet(&mut file, &prices).unwrap();
        let reader = ParquetRecordBatchReaderBuilder::try_new(file).unwrap();
        assert_eq!(
            reader.metadata().row_group(0).column(0).compression(),
            Compression::ZSTD(Default::default())
        );
        let batch = reader.build().unwrap().next().unwrap().unwrap();
        let time = batch
            .column(0)
            .as_any()
            .downcast_ref::<TimestampMillisecondArray>()
            .unwrap();
        let company = batch
            .column(2)
            .as_any()
            .downcast_ref::<StringArray>()
            .unwrap();
        assert_eq!(time.value(0), prices[0].market_timestamp.timestamp_millis());
        assert_eq!(time.timezone(), Some("UTC"));
        assert_eq!(company.value(0), "ABC, Inc.");
    }

    #[test]
    fn rejects_an_error_after_valid_rows() {
        let header = header();
        let response = format!(
            "{header}{FIRST_PRICE}\n#datatype,string,long\n,error,reference\n,query failed,897\n"
        );
        let error = parse_prices(response.as_bytes(), window()).unwrap_err();
        assert!(error.to_string().contains("reported an error"));
    }

    #[test]
    fn rejects_duplicate_points_and_excludes_the_stop_timestamp() {
        let header = header();
        let duplicate = format!("{header}{FIRST_PRICE}{FIRST_PRICE}");
        assert!(
            parse_prices(duplicate.as_bytes(), window())
                .unwrap_err()
                .to_string()
                .contains("duplicate")
        );
        let at_stop = format!(
            "{header}{}",
            FIRST_PRICE.replace("2026-11-25T14:30:00.123Z", "2026-11-26T00:00:00Z")
        );
        assert!(
            parse_prices(at_stop.as_bytes(), window())
                .unwrap_err()
                .to_string()
                .contains("outside")
        );
    }
}
