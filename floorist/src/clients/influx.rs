use std::{env, ops::Range, time::Duration};

use anyhow::{Context, Result, anyhow, bail, ensure};
use chrono::{DateTime, Utc};
use csv::{ReaderBuilder, StringRecord};
use reqwest::{Client, Url, header, redirect};

use crate::{
    clients::load_aws_config,
    datasets::{ColumnValue, Dataset, Row, Tag},
};

const MAX_RESPONSE_BYTES: usize = 64 * 1024 * 1024;
const SECRET_TOKEN_FIELD: &str = "influxdb.token";

pub struct Influx {
    client: Client,
    url: Url,
    bucket: String,
    measurement: String,
    authorization: header::HeaderValue,
    dataset: Dataset,
}

impl Influx {
    pub async fn from_env(dataset: Dataset) -> Result<Self> {
        let url = env::var("INFLUXDB_URL")
            .context("set INFLUXDB_URL")?
            .parse()
            .context("invalid INFLUXDB_URL")?;
        let org = env::var("INFLUXDB_ORG").context("set INFLUXDB_ORG")?;
        let bucket = env::var("INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL")
            .context("set INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL")?;
        let token = token_from_env().await?;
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
            measurement: escape_flux_string(&dataset.measurement),
            authorization,
            dataset,
        })
    }

    pub fn dataset(&self) -> &Dataset {
        &self.dataset
    }

    pub async fn read_rows(&self, window: Range<DateTime<Utc>>) -> Result<Vec<Row>> {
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
            .with_context(|| format!("query {} in InfluxDB", self.dataset.id))?;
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
        parse_rows(&self.dataset, &body, window)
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

fn parse_rows(dataset: &Dataset, body: &[u8], window: Range<DateTime<Utc>>) -> Result<Vec<Row>> {
    let mut reader = ReaderBuilder::new()
        .has_headers(false)
        .flexible(true)
        .from_reader(body);
    let mut rows: Vec<Row> = Vec::new();
    // Where the dataset's columns are in the current Flux table, and the table's width.
    let mut layout: Option<(Vec<usize>, usize)> = None;
    let mut defaults = None;

    for record in reader.records() {
        let record = record.context("read Flux annotated CSV record")?;
        match record.get(0) {
            Some("#datatype" | "#group" | "#default") => {
                // Flux can start a new table with a different schema in the same response.
                if layout.take().is_some() {
                    defaults = None;
                }
                if record.get(0) == Some("#default") {
                    defaults = Some(record);
                }
            }
            Some("") if layout.is_none() => {
                ensure!(
                    record.get(1) != Some("error"),
                    "InfluxDB reported an error in the CSV response"
                );
                ensure!(
                    record.get(1) == Some("result") && record.get(2) == Some("table"),
                    "unexpected Flux CSV header"
                );
                let positions = dataset
                    .columns
                    .iter()
                    .map(|column| {
                        record
                            .iter()
                            .position(|name| name == column.influx)
                            .with_context(|| {
                                format!(
                                    "Flux CSV has no column {} for {}",
                                    column.influx, column.property
                                )
                            })
                    })
                    .collect::<Result<Vec<_>>>()?;
                layout = Some((positions, record.len()));
            }
            Some("") => {
                let (positions, width) = layout.as_ref().context("missing Flux CSV headers")?;
                ensure!(
                    record.get(1) != Some("error") || record.get(2) != Some("reference"),
                    "InfluxDB reported an error in the CSV response"
                );
                ensure!(record.len() == *width, "incomplete Flux CSV record");
                let row = decode(dataset, positions, &record, defaults.as_ref())
                    .with_context(|| format!("decode a {} point", dataset.id))?;
                ensure!(
                    row.valid(),
                    "invalid {} point at {} with tags {:?}",
                    dataset.id,
                    row.time,
                    row.tags
                );
                ensure!(
                    window.contains(&row.time),
                    "InfluxDB returned a point outside the requested window"
                );
                rows.push(row);
            }
            _ => bail!("unexpected record in Flux annotated CSV"),
        }
    }

    rows.sort_unstable_by(|a, b| a.key().cmp(&b.key()));
    ensure!(
        rows.windows(2).all(|pair| pair[0].key() != pair[1].key()),
        "duplicate InfluxDB point identity in export window"
    );
    Ok(rows)
}

/// Reads one Flux CSV record into a row, column by column. Empty cells take the table default.
fn decode(
    dataset: &Dataset,
    positions: &[usize],
    record: &StringRecord,
    defaults: Option<&StringRecord>,
) -> Result<Row> {
    let mut time = None;
    let mut tags = Vec::new();
    let mut fields = Vec::new();
    for (column, &position) in dataset.columns.iter().zip(positions) {
        let mut value = record.get(position).unwrap_or("");
        if value.is_empty() {
            value = defaults
                .and_then(|defaults| defaults.get(position))
                .unwrap_or("");
        }
        let invalid = || {
            format!(
                "invalid {} value {value:?} in Flux column {}",
                column.property, column.influx
            )
        };
        match &column.value {
            ColumnValue::Time { .. } => {
                time = Some(value.parse::<DateTime<Utc>>().with_context(invalid)?);
            }
            ColumnValue::Text { .. } => tags.push(Tag::Text(value.to_owned())),
            ColumnValue::Flag {
                encoded_true,
                encoded_false,
                ..
            } => tags.push(Tag::Flag(if value == encoded_true {
                true
            } else if value == encoded_false {
                false
            } else {
                bail!(invalid())
            })),
            ColumnValue::Float { .. } => {
                fields.push(value.parse::<f64>().with_context(invalid)?);
            }
        }
    }
    Ok(Row {
        time: time.context("the dataset has no timestamp column")?,
        tags,
        fields,
    })
}

/// INFLUXDB_TOKEN, or else the token in the Secrets Manager secret named in INFLUXDB_TOKEN_SECRET.
async fn token_from_env() -> Result<String> {
    if let Ok(token) = env::var("INFLUXDB_TOKEN") {
        return Ok(token);
    }
    let name =
        env::var("INFLUXDB_TOKEN_SECRET").context("set INFLUXDB_TOKEN or INFLUXDB_TOKEN_SECRET")?;
    let aws = load_aws_config().await?;
    let secret = aws_sdk_secretsmanager::Client::new(&aws)
        .get_secret_value()
        .secret_id(&name)
        .send()
        .await
        .with_context(|| format!("read the secret {name}"))?;
    token_in_secret(secret.secret_string().unwrap_or_default())
        .with_context(|| format!("read {SECRET_TOKEN_FIELD} from the secret {name}"))
}

/// Errors never contain the secret.
fn token_in_secret(secret: &str) -> Result<String> {
    let fields: serde_json::Map<String, serde_json::Value> =
        serde_json::from_str(secret).map_err(|_| anyhow!("the secret is not a JSON object"))?;
    match fields.get(SECRET_TOKEN_FIELD) {
        Some(serde_json::Value::String(token)) => Ok(token.clone()),
        _ => bail!("the secret has no {SECRET_TOKEN_FIELD} text"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn token_in_secret_reads_the_token_field() {
        let secret = r#"{"influxdb.token":"abc","other":"x"}"#;
        assert_eq!(token_in_secret(secret).unwrap(), "abc");
    }

    #[test]
    fn token_in_secret_errors_never_contain_the_secret() {
        for secret in [
            r#"{"other":"hidden-value"}"#,
            r#"{"influxdb.token":["hidden-value"]}"#,
            r#"{"influxdb.token":"hidden-value""#,
            "hidden-value",
        ] {
            let error = format!("{:#}", token_in_secret(secret).unwrap_err());
            assert!(!error.contains("hidden-value"), "{error}");
        }
    }

    fn dataset() -> Dataset {
        crate::datasets::semi_hourly_prices()
    }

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
    fn influx_rows_conform_to_shared_json_schema() {
        let header = header();
        let response = format!("{header}{FIRST_PRICE}");
        let dataset = dataset();
        let rows = parse_rows(&dataset, response.as_bytes(), window()).unwrap();
        assert_eq!(rows.len(), 1, "expected one row from the Influx fixture");
        rows[0].assert_conforms_to_shared_schema(&dataset);
    }

    #[test]
    fn round_trips_wide_prices_across_flux_tables() {
        use arrow_array::{StringArray, TimestampMillisecondArray};
        use parquet::{arrow::arrow_reader::ParquetRecordBatchReaderBuilder, basic::Compression};
        use tempfile::tempfile;

        let header = header();
        let response = format!("{header}{FIRST_PRICE}\n{header}{SECOND_PRICE}");
        let dataset = dataset();
        let prices = parse_rows(&dataset, response.as_bytes(), window()).unwrap();
        assert_eq!(prices.len(), 2);
        assert_eq!(prices[0].tags[2], Tag::Flag(false));
        assert_eq!(prices[1].tags[2], Tag::Flag(true));

        let mut file = tempfile().unwrap();
        crate::parquet::write_parquet(&mut file, &dataset, &prices).unwrap();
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
        assert_eq!(time.value(0), prices[0].time.timestamp_millis());
        assert_eq!(time.timezone(), Some("UTC"));
        assert_eq!(company.value(0), "ABC, Inc.");
    }

    #[test]
    fn rejects_an_error_after_valid_rows() {
        let header = header();
        let response = format!(
            "{header}{FIRST_PRICE}\n#datatype,string,long\n,error,reference\n,query failed,897\n"
        );
        let error = parse_rows(&dataset(), response.as_bytes(), window()).unwrap_err();
        assert!(error.to_string().contains("reported an error"));
    }

    #[test]
    fn rejects_duplicate_points_and_excludes_the_stop_timestamp() {
        let header = header();
        let duplicate = format!("{header}{FIRST_PRICE}{FIRST_PRICE}");
        assert!(
            parse_rows(&dataset(), duplicate.as_bytes(), window())
                .unwrap_err()
                .to_string()
                .contains("duplicate")
        );
        let at_stop = format!(
            "{header}{}",
            FIRST_PRICE.replace("2026-11-25T14:30:00.123Z", "2026-11-26T00:00:00Z")
        );
        assert!(
            parse_rows(&dataset(), at_stop.as_bytes(), window())
                .unwrap_err()
                .to_string()
                .contains("outside")
        );
    }
}
