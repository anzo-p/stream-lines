use std::{env, ops::Range, time::Duration};

use anyhow::{Context, Result, bail, ensure};
use chrono::{DateTime, Utc};
use csv::{ReaderBuilder, StringRecord};
use reqwest::{Client, Url, header, redirect};

use crate::models::semi_hourly_bar::Bar;

const MAX_RESPONSE_BYTES: usize = 64 * 1024 * 1024;

pub struct Influx {
    client: Client,
    url: Url,
    bucket: String,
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
        let bucket = bucket
            .replace('\\', "\\\\")
            .replace('"', "\\\"")
            .replace("${", "\\${")
            .replace('\r', "\\r")
            .replace('\n', "\\n")
            .replace('\t', "\\t");
        let mut authorization = header::HeaderValue::from_str(&format!("Token {token}"))
            .context("INFLUXDB_TOKEN contains an invalid HTTP header character")?;
        authorization.set_sensitive(true);
        Ok(Self {
            client,
            url,
            bucket,
            authorization,
        })
    }

    pub async fn read_bars(&self, window: Range<DateTime<Utc>>) -> Result<Vec<Bar>> {
        let from = window.start.to_rfc3339();
        let to = window.end.to_rfc3339();
        let bucket = &self.bucket;
        let query = format!(
            r#"from(bucket: "{bucket}")
  |> range(start: {from}, stop: {to})
  |> filter(fn: (r) => r._measurement == "securities-semi-hourly-bars-raw")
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
            .context("query historical bars in InfluxDB")?;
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
        parse_bars(&body, window)
    }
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

fn parse_bars(body: &[u8], window: Range<DateTime<Utc>>) -> Result<Vec<Bar>> {
    let mut reader = ReaderBuilder::new()
        .has_headers(false)
        .flexible(true)
        .from_reader(body);
    let mut bars: Vec<Bar> = Vec::new();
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
                let bar: Bar = if let Some(defaults) = &defaults {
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
                .context("decode historical bar")?;
                ensure!(
                    bar.valid(),
                    "invalid historical bar for {} at {}",
                    bar.ticker,
                    bar.market_timestamp
                );
                ensure!(
                    window.contains(&bar.market_timestamp),
                    "InfluxDB returned a bar outside the requested window"
                );
                bars.push(bar);
            }
            _ => bail!("unexpected record in Flux annotated CSV"),
        }
    }

    bars.sort_unstable_by(|a, b| a.key().cmp(&b.key()));
    ensure!(
        bars.windows(2).all(|pair| pair[0].key() != pair[1].key()),
        "duplicate InfluxDB point identity in export window"
    );
    Ok(bars)
}

#[cfg(test)]
mod tests {
    use super::*;

    const HEADER: &str = "#group,false,false,false,true,true,true,false,false,false,false,false,false\n\
#datatype,string,long,dateTime:RFC3339,string,string,string,double,double,double,double,double,double\n\
#default,_result,,,,,,,,,,,\n\
,result,table,_time,ticker,company,regularTradingHours,openingPrice,closingPrice,highPrice,lowPrice,volumeWeightedAvgPrice,totalTradingValue\n";
    const FIRST_BAR: &str = ",,0,2026-11-25T14:30:00.123Z,ABC,\"ABC, Inc.\",true,1,2,3,1,2,100\n";
    const SECOND_BAR: &str = ",,1,2026-11-25T14:30:00.123Z,ABC,\"ABC, Inc.\",false,1,2,3,1,2,100\n";

    fn window() -> Range<DateTime<Utc>> {
        "2026-11-25T00:00:00Z".parse().unwrap().."2026-11-26T00:00:00Z".parse().unwrap()
    }

    #[test]
    fn round_trips_wide_bars_across_flux_tables() {
        use arrow_array::{StringArray, TimestampMillisecondArray};
        use parquet::{arrow::arrow_reader::ParquetRecordBatchReaderBuilder, basic::Compression};
        use tempfile::tempfile;

        let response = format!("{HEADER}{FIRST_BAR}\n{HEADER}{SECOND_BAR}");
        let bars = parse_bars(response.as_bytes(), window()).unwrap();
        assert_eq!(bars.len(), 2);
        assert!(!bars[0].regular_trading_hours);
        assert!(bars[1].regular_trading_hours);

        let mut file = tempfile().unwrap();
        crate::models::semi_hourly_bar::write_parquet(&mut file, &bars).unwrap();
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
        assert_eq!(time.value(0), bars[0].market_timestamp.timestamp_millis());
        assert_eq!(time.timezone(), Some("UTC"));
        assert_eq!(company.value(0), "ABC, Inc.");
    }

    #[test]
    fn rejects_an_error_after_valid_rows() {
        let response = format!(
            "{HEADER}{FIRST_BAR}\n#datatype,string,long\n,error,reference\n,query failed,897\n"
        );
        let error = parse_bars(response.as_bytes(), window()).unwrap_err();
        assert!(error.to_string().contains("reported an error"));
    }

    #[test]
    fn rejects_duplicate_points_and_excludes_the_stop_timestamp() {
        let duplicate = format!("{HEADER}{FIRST_BAR}{FIRST_BAR}");
        assert!(
            parse_bars(duplicate.as_bytes(), window())
                .unwrap_err()
                .to_string()
                .contains("duplicate")
        );
        let at_stop = format!(
            "{HEADER}{}",
            FIRST_BAR.replace("2026-11-25T14:30:00.123Z", "2026-11-26T00:00:00Z")
        );
        assert!(
            parse_bars(at_stop.as_bytes(), window())
                .unwrap_err()
                .to_string()
                .contains("outside")
        );
    }
}
