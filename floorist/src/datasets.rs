use std::collections::BTreeSet;

use anyhow::{Context, Result, bail, ensure};
use chrono::{DateTime, Utc};
use serde_json::{Map, Value};

use crate::partition::PartitionPeriod;

pub(crate) const DATASET_REGISTRY: &str = include_str!("../../protocol/datasets/datasets.json");

/// The athena.owner of the datasets floorist exports and whose Glue tables it owns.
const OWNER: &str = "floorist";

const MAX_GLUE_COMMENT_BYTES: usize = 255;
const MAX_GLUE_DESCRIPTION_BYTES: usize = 2048;

// The JSON Schemas compiled into floorist, by the file name datasets.json uses.
const SCHEMAS: &[(&str, &str)] = &[
    (
        "price-aggregate.v1.schema.json",
        include_str!("../../protocol/datasets/price-aggregate.v1.schema.json"),
    ),
    (
        "price-change.v1.schema.json",
        include_str!("../../protocol/datasets/price-change.v1.schema.json"),
    ),
    (
        "economic-series.v1.schema.json",
        include_str!("../../protocol/datasets/economic-series.v1.schema.json"),
    ),
];

/// A dataset floorist exports, as datasets.json describes it.
#[derive(Clone, Debug)]
pub(crate) struct Dataset {
    pub(crate) id: String,
    pub(crate) measurement: String,
    pub(crate) database: String,
    /// The Glue table, which also names the dataset's S3 archive.
    pub(crate) table: String,
    /// The Glue table's description: the dataset's grain and the schema's description.
    pub(crate) description: String,
    /// The span of one Parquet file and Athena partition.
    pub(crate) partition_period: PartitionPeriod,
    /// athena.includesSessionInProgress: each sync also exports the interval in progress, and
    /// the next sync replaces it.
    pub(crate) includes_session_in_progress: bool,
    pub(crate) interval_seconds: i64,
    /// Parquet columns, in file order.
    pub(crate) columns: Vec<Column>,
}

#[derive(Clone, Debug)]
pub(crate) struct Column {
    /// JSON Schema property.
    pub(crate) property: String,
    /// Parquet and Glue column.
    pub(crate) name: String,
    /// The Glue column comment: the property's description and the dataset's note on it.
    pub(crate) comment: String,
    /// Flux CSV column.
    pub(crate) influx: String,
    pub(crate) value: ColumnValue,
}

/// Where a Row keeps the column's value, and its type.
#[derive(Clone, Debug)]
pub(crate) enum ColumnValue {
    /// The Influx timestamp, stored in milliseconds.
    Time { timezone: String },
    /// A string tag.
    Text { tag: usize },
    /// A boolean stored as an encoded string tag.
    Flag {
        tag: usize,
        encoded_true: String,
        encoded_false: String,
    },
    /// A float field.
    Float { field: usize },
}

/// One Influx point. Tags and fields keep the order of the dataset's columns.
#[derive(Clone, Debug, PartialEq)]
pub struct Row {
    pub time: DateTime<Utc>,
    pub tags: Vec<Tag>,
    pub fields: Vec<f64>,
}

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Tag {
    Text(String),
    Flag(bool),
}

impl Row {
    /// The point's identity in Influx.
    pub fn key(&self) -> (DateTime<Utc>, &[Tag]) {
        (self.time, &self.tags)
    }

    pub fn valid(&self) -> bool {
        self.time.timestamp_subsec_nanos().is_multiple_of(1_000_000)
            && self
                .tags
                .iter()
                .all(|tag| !matches!(tag, Tag::Text(text) if text.is_empty()))
            && self.fields.iter().all(|field| field.is_finite())
    }
}

impl Dataset {
    /// Reads a dataset from datasets.json. Floorist exports the datasets whose athena.owner
    /// is floorist and owns their Glue tables. It fails unless their schema, Influx mapping
    /// and Athena columns agree.
    pub(crate) fn load(id: &str) -> Result<Self> {
        let registry: Value =
            serde_json::from_str(DATASET_REGISTRY).context("parse datasets.json")?;
        let owned = owned_dataset_ids(&registry)?;
        ensure!(
            owned.contains(&id),
            "floorist exports only datasets whose athena.owner is {OWNER} in datasets.json: {}",
            owned.join(", ")
        );
        let schema_name = registry["datasets"][id]["schema"]
            .as_str()
            .with_context(|| format!("datasets.json has no schema for {id}"))?;
        let schema: Value = serde_json::from_str(
            schema_text(schema_name)
                .with_context(|| format!("floorist does not include {schema_name}"))?,
        )
        .with_context(|| format!("parse {schema_name}"))?;
        Self::from_parts(&registry, &schema, id)
            .with_context(|| format!("datasets.json does not describe {id} as floorist needs it"))
    }

    fn from_parts(registry: &Value, schema: &Value, id: &str) -> Result<Self> {
        let dataset = &registry["datasets"][id];
        ensure!(dataset.is_object(), "no dataset {id}");
        let mapping_name = text(&dataset["influx"]["mapping"], "influx.mapping")?;
        let mapping = &registry["influxMappings"][mapping_name];
        let notes = [
            ("marketTimestamp", &dataset["timestampSemantics"]),
            (
                "regularTradingHours",
                &dataset["regularTradingHoursSemantics"],
            ),
        ];
        let mut columns = Vec::new();
        for column in dataset["athena"]["columns"]
            .as_array()
            .context("no athena.columns")?
        {
            let note = notes
                .iter()
                .find(|(property, _)| column["property"] == *property)
                .and_then(|(_, note)| note.as_str());
            columns.push(Column::read(column, schema, mapping, note, &columns)?);
        }
        check_coverage(&columns, schema, mapping)?;

        let database = glue_name(&dataset["athena"]["database"], "athena.database")?;
        let table = glue_name(&dataset["athena"]["table"], "athena.table")?;
        let description = format!(
            "{} {}",
            text(&dataset["grain"], "grain")?,
            text(&schema["description"], "schema description")?
        );
        ensure!(
            description.len() <= MAX_GLUE_DESCRIPTION_BYTES,
            "the Glue description of {table} exceeds {MAX_GLUE_DESCRIPTION_BYTES} bytes"
        );

        Ok(Self {
            id: id.to_owned(),
            measurement: text(&dataset["influx"]["measurement"], "influx.measurement")?.to_owned(),
            database: database.to_owned(),
            table: table.to_owned(),
            description,
            partition_period: text(
                &dataset["athena"]["partitionPeriod"],
                "athena.partitionPeriod",
            )?
            .parse()
            .context("athena.partitionPeriod")?,
            includes_session_in_progress: optional_flag(
                &dataset["athena"]["includesSessionInProgress"],
                "athena.includesSessionInProgress",
            )?,
            interval_seconds: interval_seconds(text(
                &dataset["aggregationPeriod"],
                "aggregationPeriod",
            )?)?,
            columns,
        })
    }
}

impl Column {
    /// Reads one Athena column and checks it against its schema property and the Influx mapping.
    fn read(
        column: &Value,
        schema: &Value,
        mapping: &Value,
        note: Option<&str>,
        earlier: &[Column],
    ) -> Result<Self> {
        let property = text(&column["property"], "column property")?;
        let name = text(&column["name"], "column name")?;
        let arrow_type = text(&column["arrowType"], "column arrowType")?;
        let spec = &schema["properties"][property];
        ensure!(
            spec.is_object(),
            "{name}: the schema has no property {property}"
        );
        let required = schema["required"]
            .as_array()
            .is_some_and(|required| required.iter().any(|p| p.as_str() == Some(property)));
        ensure!(
            required && column["nullable"] == false,
            "{name}: floorist supports only required, non-nullable columns"
        );

        let entry = Entry {
            column,
            name,
            property,
            spec,
            mapping,
        };
        let (influx, value) = match arrow_type {
            "timestamp" => entry.time()?,
            "utf8" => entry.text(next_tag(earlier))?,
            "boolean" => entry.flag(next_tag(earlier))?,
            "float64" => entry.float(next_field(earlier))?,
            other => bail!("{name}: unsupported arrowType {other}"),
        };
        let (glue_type, schema_type) = value.types();
        ensure!(
            column["glueType"] == glue_type,
            "{name}: glueType must be {glue_type} for arrowType {arrow_type}"
        );
        ensure!(
            spec["type"] == schema_type,
            "{name}: {property} must have the schema type {schema_type} for arrowType {arrow_type}"
        );
        let description = text(&spec["description"], &format!("description of {property}"))?;
        let comment = [description, note.unwrap_or_default()]
            .join(" ")
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ");
        ensure!(
            comment.len() <= MAX_GLUE_COMMENT_BYTES,
            "{name}: the Glue comment exceeds {MAX_GLUE_COMMENT_BYTES} bytes"
        );
        Ok(Self {
            property: property.to_owned(),
            name: name.to_owned(),
            comment,
            influx: influx.to_owned(),
            value,
        })
    }

    pub(crate) fn glue_type(&self) -> &'static str {
        self.value.types().0
    }
}

impl ColumnValue {
    /// The Glue and JSON Schema types that hold this value.
    fn types(&self) -> (&'static str, &'static str) {
        match self {
            Self::Time { .. } => ("timestamp", "string"),
            Self::Text { .. } => ("string", "string"),
            Self::Flag { .. } => ("boolean", "boolean"),
            Self::Float { .. } => ("double", "number"),
        }
    }
}

/// One Athena column, with its schema property and the Influx mapping it reads from.
struct Entry<'a> {
    column: &'a Value,
    name: &'a str,
    property: &'a str,
    spec: &'a Value,
    mapping: &'a Value,
}

/// Each method checks one kind of column and returns its Flux CSV column and value.
impl<'a> Entry<'a> {
    fn time(&self) -> Result<(&'a str, ColumnValue)> {
        let Self {
            column,
            name,
            property,
            spec,
            mapping,
        } = self;
        let timestamp = &mapping["timestamp"];
        ensure!(
            timestamp["property"] == *property,
            "{name}: only the Influx timestamp can be a timestamp column"
        );
        ensure!(
            column["unit"] == "millisecond" && timestamp["writePrecision"] == "ms",
            "{name}: floorist supports only millisecond timestamps"
        );
        ensure!(
            spec["format"] == "date-time",
            "{name}: {property} must have the date-time format"
        );
        let timezone = text(&column["timezone"], "column timezone")?.to_owned();
        let influx = text(&timestamp["exportColumn"], "timestamp exportColumn")?;
        Ok((influx, ColumnValue::Time { timezone }))
    }

    fn text(&self, tag: usize) -> Result<(&'a str, ColumnValue)> {
        let spec = self.tag()?;
        ensure!(
            spec["type"] == "string" && spec.get("encoding").is_none(),
            "{}: {} must be an unencoded string tag",
            self.name,
            self.property
        );
        Ok((text(&spec["name"], "tag name")?, ColumnValue::Text { tag }))
    }

    fn flag(&self, tag: usize) -> Result<(&'a str, ColumnValue)> {
        let spec = self.tag()?;
        let encoding = object(&spec["encoding"], "boolean tag encoding")?;
        ensure!(
            spec["type"] == "string" && encoding.len() == 2,
            "{}: {} must be a string tag encoding only true and false",
            self.name,
            self.property
        );
        let encoded_true = text(&encoding["true"], "encoding of true")?.to_owned();
        let encoded_false = text(&encoding["false"], "encoding of false")?.to_owned();
        ensure!(
            encoded_true != encoded_false,
            "{}: true and false must encode differently",
            self.name
        );
        let value = ColumnValue::Flag {
            tag,
            encoded_true,
            encoded_false,
        };
        Ok((text(&spec["name"], "tag name")?, value))
    }

    fn float(&self, field: usize) -> Result<(&'a str, ColumnValue)> {
        let spec = self.mapping["fields"]
            .get(self.property)
            .with_context(|| format!("{}: {} must be an Influx field", self.name, self.property))?;
        ensure!(
            spec["type"] == "float",
            "{}: {} must be a float field",
            self.name,
            self.property
        );
        Ok((
            text(&spec["name"], "field name")?,
            ColumnValue::Float { field },
        ))
    }

    fn tag(&self) -> Result<&'a Value> {
        self.mapping["tags"]
            .get(self.property)
            .with_context(|| format!("{}: {} must be an Influx tag", self.name, self.property))
    }
}

/// The index the next tag column takes in a Row.
fn next_tag(columns: &[Column]) -> usize {
    columns
        .iter()
        .filter(|column| {
            matches!(
                column.value,
                ColumnValue::Text { .. } | ColumnValue::Flag { .. }
            )
        })
        .count()
}

/// The index the next field column takes in a Row.
fn next_field(columns: &[Column]) -> usize {
    columns
        .iter()
        .filter(|column| matches!(column.value, ColumnValue::Float { .. }))
        .count()
}

/// Each schema property and each mapped Influx value has exactly one column.
fn check_coverage(columns: &[Column], schema: &Value, mapping: &Value) -> Result<()> {
    let covered = columns
        .iter()
        .map(|column| column.property.as_str())
        .collect::<BTreeSet<_>>();
    ensure!(
        covered.len() == columns.len(),
        "a property has more than one column"
    );
    let in_schema = object(&schema["properties"], "schema properties")?
        .keys()
        .map(String::as_str)
        .collect();
    ensure!(
        covered == in_schema,
        "columns must cover the schema properties exactly; differences: {:?}",
        covered.symmetric_difference(&in_schema).collect::<Vec<_>>()
    );
    let mapped = mapping["timestamp"]["property"]
        .as_str()
        .into_iter()
        .chain(
            object(&mapping["tags"], "Influx mapping tags")?
                .keys()
                .map(String::as_str),
        )
        .chain(
            object(&mapping["fields"], "Influx mapping fields")?
                .keys()
                .map(String::as_str),
        )
        .collect();
    ensure!(
        covered == mapped,
        "columns must cover the Influx mapping exactly; differences: {:?}",
        covered.symmetric_difference(&mapped).collect::<Vec<_>>()
    );
    Ok(())
}

pub(crate) fn schema_text(name: &str) -> Option<&'static str> {
    SCHEMAS
        .iter()
        .find(|(file, _)| *file == name)
        .map(|(_, text)| *text)
}

/// Seconds in a whole number of minutes (PT30M), hours (PT1H) or days (P1D).
fn interval_seconds(period: &str) -> Result<i64> {
    [("PT", 'M', 60), ("PT", 'H', 3_600), ("P", 'D', 86_400)]
        .into_iter()
        .find_map(|(prefix, unit, seconds)| {
            let amount = period
                .strip_prefix(prefix)?
                .strip_suffix(unit)?
                .parse::<i64>()
                .ok()
                .filter(|&amount| amount > 0)?;
            amount.checked_mul(seconds)
        })
        .with_context(|| {
            format!(
                "expected a positive aggregationPeriod such as PT30M, PT1H or P1D, got {period}"
            )
        })
}

fn owned_dataset_ids(registry: &Value) -> Result<Vec<&str>> {
    Ok(registry["datasets"]
        .as_object()
        .context("datasets.json has no datasets")?
        .iter()
        .filter(|(_, dataset)| dataset["athena"]["owner"] == OWNER)
        .map(|(id, _)| id.as_str())
        .collect())
}

/// A Glue database or table name. A table name is also a component of S3 paths.
fn glue_name<'a>(value: &'a Value, what: &str) -> Result<&'a str> {
    let name = text(value, what)?;
    ensure!(
        name.bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'_'),
        "{what} {name} must use lowercase letters, digits and underscores"
    );
    Ok(name)
}

fn text<'a>(value: &'a Value, what: &str) -> Result<&'a str> {
    value
        .as_str()
        .filter(|text| !text.trim().is_empty())
        .with_context(|| format!("no {what}"))
}

fn object<'a>(value: &'a Value, what: &str) -> Result<&'a Map<String, Value>> {
    value.as_object().with_context(|| format!("no {what}"))
}

/// A flag that is false when datasets.json leaves it out.
fn optional_flag(value: &Value, what: &str) -> Result<bool> {
    match value {
        Value::Null => Ok(false),
        Value::Bool(flag) => Ok(*flag),
        _ => bail!("{what} must be true or false"),
    }
}

#[cfg(test)]
impl Row {
    /// The row as the JSON object its schema describes.
    pub(crate) fn to_json(&self, dataset: &Dataset) -> serde_json::Value {
        use chrono::SecondsFormat;
        use serde_json::Value;

        let object = dataset
            .columns
            .iter()
            .map(|column| {
                let value = match &column.value {
                    ColumnValue::Time { .. } => {
                        Value::from(self.time.to_rfc3339_opts(SecondsFormat::AutoSi, true))
                    }
                    ColumnValue::Text { tag } | ColumnValue::Flag { tag, .. } => {
                        match &self.tags[*tag] {
                            Tag::Text(text) => Value::from(text.as_str()),
                            Tag::Flag(flag) => Value::from(*flag),
                        }
                    }
                    ColumnValue::Float { field } => Value::from(self.fields[*field]),
                };
                (column.property.clone(), value)
            })
            .collect();
        Value::Object(object)
    }

    #[track_caller]
    pub(crate) fn assert_conforms_to_shared_schema(&self, dataset: &Dataset) {
        let row = self.to_json(dataset);
        let registry: serde_json::Value =
            serde_json::from_str(DATASET_REGISTRY).expect("parse datasets.json");
        let name = registry["datasets"][&dataset.id]["schema"]
            .as_str()
            .expect("dataset schema");
        let text = schema_text(name).expect("dataset schema");
        let schema: serde_json::Value = serde_json::from_str(text).expect("parse dataset schema");
        let validator = jsonschema::draft202012::options()
            .should_validate_formats(true)
            .build(&schema)
            .expect("build validator for the dataset schema");
        let violations = validator
            .iter_errors(&row)
            .map(|error| error.to_string())
            .collect::<Vec<_>>();
        assert!(
            violations.is_empty(),
            "row {row} does not comply with {name}\n{}",
            violations.join("\n")
        );
    }
}

#[cfg(test)]
pub(crate) const SEMI_HOURLY_PRICES: &str = "securities-semi-hourly-prices";

#[cfg(test)]
pub(crate) fn semi_hourly_prices() -> Dataset {
    Dataset::load(SEMI_HOURLY_PRICES).unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;

    const ECONOMIC_SERIES: &str = "economic-series-daily";

    fn rejects(change: impl FnOnce(&mut Value, &mut Value), reason: &str) {
        let mut registry: Value = serde_json::from_str(DATASET_REGISTRY).unwrap();
        let mut schema: Value =
            serde_json::from_str(schema_text("price-aggregate.v1.schema.json").unwrap()).unwrap();
        change(&mut registry, &mut schema);
        let error = Dataset::from_parts(&registry, &schema, SEMI_HOURLY_PRICES).unwrap_err();
        assert!(
            error.to_string().contains(reason),
            "expected '{reason}', got '{error}'"
        );
    }

    #[test]
    fn price_row_conforms_to_shared_json_schema() {
        let row = Row {
            time: "2026-11-25T13:00:00Z".parse().unwrap(),
            tags: vec![
                Tag::Text("AAPL".to_owned()),
                Tag::Text("Apple Inc.".to_owned()),
                Tag::Flag(false),
            ],
            fields: vec![240.0, 240.75, 241.0, 239.5, 240.5, 240_500.0],
        };
        row.assert_conforms_to_shared_schema(&semi_hourly_prices());
    }

    #[test]
    fn economic_row_conforms_to_shared_json_schema() {
        let row = Row {
            time: "2026-12-29T00:00:00Z".parse().unwrap(),
            tags: vec![Tag::Text("DGS10".to_owned())],
            fields: vec![4.18, 3.0],
        };
        row.assert_conforms_to_shared_schema(&Dataset::load(ECONOMIC_SERIES).unwrap());
    }

    #[test]
    fn loads_every_dataset_it_owns() {
        let registry: Value = serde_json::from_str(DATASET_REGISTRY).unwrap();
        for id in owned_dataset_ids(&registry).unwrap() {
            if let Err(error) = Dataset::load(id) {
                panic!("{id}: {error:#}");
            }
        }
    }

    #[test]
    fn loads_the_economic_series_with_the_series_in_the_ticker_tag() {
        let dataset = Dataset::load(ECONOMIC_SERIES).unwrap();
        assert_eq!(dataset.measurement, ECONOMIC_SERIES);
        assert_eq!(dataset.table, "economic_series_daily");
        assert_eq!(dataset.partition_period, PartitionPeriod::Year);
        assert_eq!(dataset.interval_seconds, 86_400);
        let columns = dataset
            .columns
            .iter()
            .map(|column| {
                (
                    column.name.as_str(),
                    column.influx.as_str(),
                    column.glue_type(),
                )
            })
            .collect::<Vec<_>>();
        assert_eq!(
            columns,
            [
                ("market_timestamp", "_time", "timestamp"),
                ("series_id", "ticker", "string"),
                ("value", "value", "double"),
                ("carried_forward_days", "carriedForwardDays", "double"),
            ]
        );
    }

    fn column(registry: &mut Value, index: usize) -> &mut Value {
        &mut registry["datasets"][SEMI_HOURLY_PRICES]["athena"]["columns"][index]
    }

    #[test]
    fn loads_the_semi_hourly_prices() {
        let dataset = semi_hourly_prices();
        assert_eq!(dataset.measurement, "securities-semi-hourly-bars-raw");
        assert_eq!(dataset.table, "securities_semi_hourly_prices");
        assert_eq!(dataset.partition_period, PartitionPeriod::Month);
        assert_eq!(dataset.interval_seconds, 1800);
        assert_eq!(dataset.columns.len(), 10);
        assert_eq!(dataset.columns[0].influx, "_time");
        assert!(
            dataset
                .description
                .starts_with("One scheduled 30-minute aggregate per security,")
        );
        let timestamp_note = dataset_note(SEMI_HOURLY_PRICES, "timestampSemantics");
        assert!(dataset.columns[0].comment.ends_with(&timestamp_note));
        assert_eq!(dataset.columns[1].glue_type(), "string");
    }

    fn dataset_note(id: &str, field: &str) -> String {
        let registry: Value = serde_json::from_str(DATASET_REGISTRY).unwrap();
        registry["datasets"][id][field].as_str().unwrap().to_owned()
    }

    #[test]
    fn rejects_a_property_without_a_description() {
        rejects(
            |_, schema| schema["properties"]["ticker"]["description"] = "".into(),
            "no description of ticker",
        );
    }

    #[test]
    fn rejects_a_glue_comment_over_255_bytes() {
        rejects(
            |_, schema| schema["properties"]["ticker"]["description"] = "x".repeat(256).into(),
            "ticker: the Glue comment exceeds 255 bytes",
        );
    }

    #[test]
    fn loads_the_daily_changes() {
        for (id, table) in [
            (
                "securities-daily-change-regular-hours",
                "securities_daily_change_regular_hours",
            ),
            (
                "index-daily-change-regular-hours-cap-weight",
                "index_daily_change_regular_hours_cap_weight",
            ),
            (
                "index-daily-change-regular-hours-equal-weight",
                "index_daily_change_regular_hours_equal_weight",
            ),
        ] {
            let dataset = Dataset::load(id).unwrap();
            assert_eq!(dataset.measurement, id);
            assert_eq!(dataset.table, table);
            assert_eq!(dataset.partition_period, PartitionPeriod::Year);
            assert_eq!(dataset.interval_seconds, 86_400);
            assert_eq!(dataset.columns.len(), 13);
            assert!(dataset.includes_session_in_progress, "{id}");
        }
    }

    #[test]
    fn exports_the_session_in_progress_of_all_but_the_economic_series() {
        let registry: Value = serde_json::from_str(DATASET_REGISTRY).unwrap();
        let in_progress = owned_dataset_ids(&registry)
            .unwrap()
            .into_iter()
            .filter(|id| Dataset::load(id).unwrap().includes_session_in_progress)
            .collect::<BTreeSet<_>>();
        assert_eq!(
            in_progress,
            BTreeSet::from([
                "index-daily-change-regular-hours-cap-weight",
                "index-daily-change-regular-hours-equal-weight",
                "securities-daily-change-regular-hours",
                "securities-semi-hourly-prices",
            ])
        );
    }

    #[test]
    fn refuses_datasets_it_does_not_own() {
        let error = Dataset::load("securities-daily-prices").unwrap_err();
        assert!(
            error
                .to_string()
                .contains("only datasets whose athena.owner is floorist")
        );
        assert!(Dataset::load("no-such-dataset").is_err());
    }

    #[test]
    fn owns_only_the_datasets_that_name_it() {
        let mut registry: Value = serde_json::from_str(DATASET_REGISTRY).unwrap();
        assert!(
            owned_dataset_ids(&registry)
                .unwrap()
                .contains(&SEMI_HOURLY_PRICES)
        );

        registry["datasets"][SEMI_HOURLY_PRICES]["athena"]["owner"] = "beacons".into();
        assert!(
            !owned_dataset_ids(&registry)
                .unwrap()
                .contains(&SEMI_HOURLY_PRICES)
        );

        let athena = registry["datasets"][SEMI_HOURLY_PRICES]["athena"]
            .as_object_mut()
            .unwrap();
        athena.remove("owner");
        assert!(
            !owned_dataset_ids(&registry)
                .unwrap()
                .contains(&SEMI_HOURLY_PRICES)
        );
    }

    #[test]
    fn reads_minute_hour_and_day_periods() {
        assert_eq!(interval_seconds("PT30M").unwrap(), 1_800);
        assert_eq!(interval_seconds("PT1H").unwrap(), 3_600);
        assert_eq!(interval_seconds("P1D").unwrap(), 86_400);
        for invalid in ["P0D", "PT1D", "P1M", "1D", "PT-5M"] {
            assert!(interval_seconds(invalid).is_err(), "{invalid}");
        }
    }

    #[test]
    fn rejects_an_unsupported_partition_period() {
        rejects(
            |registry, _| {
                registry["datasets"][SEMI_HOURLY_PRICES]["athena"]["partitionPeriod"] = "P1W".into()
            },
            "athena.partitionPeriod",
        );
    }

    #[test]
    fn rejects_a_session_in_progress_flag_that_is_not_true_or_false() {
        rejects(
            |registry, _| {
                registry["datasets"][SEMI_HOURLY_PRICES]["athena"]["includesSessionInProgress"] =
                    "yes".into()
            },
            "athena.includesSessionInProgress must be true or false",
        );
    }

    #[test]
    fn rejects_a_table_name_unfit_for_s3_paths() {
        rejects(
            |registry, _| {
                registry["datasets"][SEMI_HOURLY_PRICES]["athena"]["table"] = "../prices".into()
            },
            "lowercase letters",
        );
    }

    #[test]
    fn rejects_a_glue_type_that_does_not_match_the_arrow_type() {
        rejects(
            |registry, _| column(registry, 4)["glueType"] = "float".into(),
            "glueType must be double",
        );
    }

    #[test]
    fn rejects_a_schema_property_without_a_column() {
        rejects(
            |registry, _| {
                registry["datasets"][SEMI_HOURLY_PRICES]["athena"]["columns"]
                    .as_array_mut()
                    .unwrap()
                    .pop();
            },
            "cover the schema properties",
        );
    }

    #[test]
    fn rejects_a_column_whose_type_disagrees_with_the_influx_mapping() {
        rejects(
            |registry, _| column(registry, 4)["arrowType"] = "utf8".into(),
            "must be an Influx tag",
        );
    }

    #[test]
    fn rejects_a_column_whose_type_disagrees_with_the_schema() {
        rejects(
            |_, schema| schema["properties"]["openingPrice"]["type"] = "string".into(),
            "schema type number",
        );
    }

    #[test]
    fn rejects_nullable_columns() {
        rejects(
            |registry, _| column(registry, 1)["nullable"] = true.into(),
            "non-nullable",
        );
    }
}
