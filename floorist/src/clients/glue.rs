use anyhow::{Context, Result, ensure};
use aws_config::SdkConfig;
use aws_sdk_glue::{
    Client,
    types::{Column, SerDeInfo, StorageDescriptor, Table, TableInput},
};
use chrono::NaiveDate;
use uuid::Uuid;

use crate::{
    datasets::Dataset,
    partition::{self, PartitionPeriod},
};

use super::s3::{Archive, SNAPSHOTS};

const TABLE_TYPE: &str = "EXTERNAL_TABLE";
const INPUT_FORMAT: &str = "org.apache.hadoop.hive.ql.io.SymlinkTextInputFormat";
const OUTPUT_FORMAT: &str = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat";
const SERDE: &str = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe";

pub fn snapshot_root(state_key: &str) -> Result<String> {
    let id = state_key
        .strip_prefix("state/")
        .and_then(|key| key.strip_suffix(".json"))
        .context("unexpected published checkpoint path")?;
    let id = Uuid::parse_str(id).context("unexpected published checkpoint ID")?;
    Ok(format!("{SNAPSHOTS}{id}/"))
}

pub struct Projection {
    location: String,
    parameters: [(&'static str, String); 7],
}

impl Projection {
    pub fn new(
        location: String,
        first: NaiveDate,
        last: NaiveDate,
        period: PartitionPeriod,
    ) -> Self {
        let key = partition::KEY;
        let (interval, unit) = period.projection_interval();
        Self {
            parameters: [
                ("projection.enabled", "true".to_owned()),
                ("projection.partition_start.type", "date".to_owned()),
                ("projection.partition_start.format", "yyyy-MM-dd".to_owned()),
                (
                    "storage.location.template",
                    format!("{location}{key}=${{{key}}}/"),
                ),
                (
                    "projection.partition_start.range",
                    format!("{first},{last}"),
                ),
                ("projection.partition_start.interval", interval.to_string()),
                ("projection.partition_start.interval.unit", unit.to_owned()),
            ],
            location,
        }
    }
}

/// The Glue table of a dataset, as protocol/datasets/datasets.json describe it.
/// Floorist owns the table: each publication writes all of it.
pub struct TableDefinition {
    database: String,
    name: String,
    description: String,
    columns: Vec<Column>,
}

impl TableDefinition {
    pub fn new(dataset: &Dataset) -> Result<Self> {
        let columns = dataset
            .columns
            .iter()
            .map(|column| {
                Column::builder()
                    .name(&column.name)
                    .r#type(column.glue_type())
                    .comment(&column.comment)
                    .build()
                    .context("build Glue column")
            })
            .collect::<Result<_>>()?;
        Ok(Self {
            database: dataset.database.clone(),
            name: dataset.table.clone(),
            description: dataset.description.clone(),
            columns,
        })
    }

    pub fn database(&self) -> &str {
        &self.database
    }

    pub fn name(&self) -> &str {
        &self.name
    }

    pub fn table_input(&self, projection: Projection) -> Result<TableInput> {
        let storage = StorageDescriptor::builder()
            .location(projection.location)
            .input_format(INPUT_FORMAT)
            .output_format(OUTPUT_FORMAT)
            .serde_info(SerDeInfo::builder().serialization_library(SERDE).build())
            .set_columns(Some(self.columns.clone()))
            .build();
        let parameters = [("classification", "parquet".to_owned())]
            .into_iter()
            .chain(projection.parameters)
            .map(|(key, value)| (key.to_owned(), value))
            .collect();
        TableInput::builder()
            .name(&self.name)
            .description(&self.description)
            .table_type(TABLE_TYPE)
            .partition_keys(
                Column::builder()
                    .name(partition::KEY)
                    .r#type("string")
                    .build()?,
            )
            .storage_descriptor(storage)
            .set_parameters(Some(parameters))
            .build()
            .context("build Glue table definition")
    }
}

/// What Glue holds under the dataset's table name.
pub enum PublishedTable {
    Missing,
    /// The table reads another dataset's archive or another bucket, so Floorist leaves it alone.
    OtherArchive,
    Archive(Box<Table>),
}

pub struct ManifestTable {
    client: Client,
    database: String,
    definition: TableDefinition,
}

impl ManifestTable {
    pub fn new(database: String, definition: TableDefinition, config: &SdkConfig) -> Result<Self> {
        ensure!(
            !database.is_empty()
                && database
                    .bytes()
                    .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'_'),
            "FLOORIST_ATHENA_DATABASE must be a lowercase Glue database name"
        );
        Ok(Self {
            client: Client::new(config),
            database,
            definition,
        })
    }

    pub fn definition(&self) -> &TableDefinition {
        &self.definition
    }

    pub async fn current(&self, archive: &Archive) -> Result<PublishedTable> {
        let response = self
            .client
            .get_table()
            .database_name(&self.database)
            .name(&self.definition.name)
            .send()
            .await;
        let table = match response {
            Ok(output) => output.table.context("Glue returned no table")?,
            Err(error)
                if error
                    .as_service_error()
                    .is_some_and(|error| error.is_entity_not_found_exception()) =>
            {
                return Ok(PublishedTable::Missing);
            }
            Err(error) => {
                return Err(error).with_context(|| {
                    format!("read Glue table {}.{}", self.database, self.definition.name)
                });
            }
        };
        let reads_archive = table
            .storage_descriptor()
            .and_then(|storage| storage.location())
            .is_some_and(|location| {
                is_archive_location(location, &archive.s3_url(""), &archive.s3_url(SNAPSHOTS))
            });
        Ok(if reads_archive {
            PublishedTable::Archive(Box::new(table))
        } else {
            PublishedTable::OtherArchive
        })
    }

    /// Writes the whole table. Returns false when another run changed it first.
    pub async fn activate(&self, existing: Option<Table>, input: TableInput) -> Result<bool> {
        let context = || {
            format!(
                "publish manifest snapshot to {}.{}",
                self.database, self.definition.name
            )
        };
        let Some(table) = existing else {
            return match self
                .client
                .create_table()
                .database_name(&self.database)
                .table_input(input)
                .send()
                .await
            {
                Ok(_) => Ok(true),
                Err(error)
                    if error
                        .as_service_error()
                        .is_some_and(|error| error.is_already_exists_exception()) =>
                {
                    Ok(false)
                }
                Err(error) => Err(error).with_context(context),
            };
        };
        let version = table
            .version_id()
            .context("Glue returned no table version")?;
        match self
            .client
            .update_table()
            .database_name(&self.database)
            .version_id(version)
            .skip_archive(true)
            .table_input(input)
            .send()
            .await
        {
            Ok(_) => Ok(true),
            Err(error)
                if error
                    .as_service_error()
                    .is_some_and(|error| error.is_concurrent_modification_exception()) =>
            {
                Ok(false)
            }
            Err(error) => Err(error).with_context(context),
        }
    }
}

/// The table's location is the archive root, where a table made before Floorist owned it
/// points, or one of the archive's snapshots.
fn is_archive_location(location: &str, root: &str, snapshots: &str) -> bool {
    location.trim_end_matches('/') == root.trim_end_matches('/')
        || location
            .strip_prefix(snapshots)
            .is_some_and(|id| Uuid::parse_str(id.trim_end_matches('/')).is_ok())
}

/// Whether Glue already serves the table as written. Glue may add parameters of its own.
pub fn is_current(table: &Table, input: &TableInput) -> bool {
    fn columns(columns: &[Column]) -> Vec<(&str, Option<&str>, Option<&str>)> {
        columns
            .iter()
            .map(|column| (column.name(), column.r#type(), column.comment()))
            .collect()
    }
    type StorageSignature<'a> = (
        Option<&'a str>,
        Option<&'a str>,
        Option<&'a str>,
        Option<&'a str>,
        Vec<(&'a str, Option<&'a str>, Option<&'a str>)>,
    );
    fn storage(descriptor: Option<&StorageDescriptor>) -> Option<StorageSignature<'_>> {
        descriptor.map(|storage| {
            (
                storage.location(),
                storage.input_format(),
                storage.output_format(),
                storage
                    .serde_info()
                    .and_then(|serde| serde.serialization_library()),
                columns(storage.columns()),
            )
        })
    }
    table.description() == input.description()
        && table.table_type() == input.table_type()
        && columns(table.partition_keys()) == columns(input.partition_keys())
        && storage(table.storage_descriptor()) == storage(input.storage_descriptor())
        && input.parameters().is_some_and(|wanted| {
            let actual = table.parameters();
            wanted
                .iter()
                .all(|(key, value)| actual.and_then(|params| params.get(key)) == Some(value))
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn semi_hourly_prices() -> TableDefinition {
        TableDefinition::new(&Dataset::load("securities-semi-hourly-prices").unwrap()).unwrap()
    }

    fn projection(location: &str) -> Projection {
        Projection::new(
            location.to_owned(),
            "2026-11-03".parse().unwrap(),
            "2026-11-17".parse().unwrap(),
            "P7D".parse().unwrap(),
        )
    }

    /// The table Glue would return after the input is written.
    fn written(input: &TableInput) -> Table {
        Table::builder()
            .name(input.name())
            .set_description(input.description.clone())
            .set_table_type(input.table_type.clone())
            .set_partition_keys(input.partition_keys.clone())
            .set_storage_descriptor(input.storage_descriptor.clone())
            .set_parameters(input.parameters.clone())
            .build()
            .unwrap()
    }

    #[test]
    fn snapshot_root_uses_the_published_checkpoint_id() {
        let id = "fda95c25-d7d7-4ec2-b9c3-4d90b81cda95";
        assert_eq!(
            snapshot_root(&format!("state/{id}.json")).unwrap(),
            format!("snapshots/{id}/")
        );
        assert!(snapshot_root("state/../other.json").is_err());
    }

    #[test]
    fn the_whole_table_comes_from_the_protocol_and_the_snapshot() {
        let dataset = Dataset::load("securities-semi-hourly-prices").unwrap();
        let root = "s3://bucket/snapshots/active/";
        let input = semi_hourly_prices().table_input(projection(root)).unwrap();
        let storage = input.storage_descriptor().unwrap();
        let params = input.parameters().unwrap();

        assert_eq!(input.name(), "securities_semi_hourly_prices");
        assert_eq!(input.description(), Some(dataset.description.as_str()));
        assert_eq!(input.table_type(), Some("EXTERNAL_TABLE"));
        assert_eq!(storage.location(), Some(root));
        assert_eq!(storage.input_format(), Some(INPUT_FORMAT));
        let columns = storage
            .columns()
            .iter()
            .map(|column| {
                (
                    column.name(),
                    column.r#type().unwrap(),
                    column.comment().unwrap(),
                )
            })
            .collect::<Vec<_>>();
        let expected = dataset
            .columns
            .iter()
            .map(|column| {
                (
                    column.name.as_str(),
                    column.glue_type(),
                    column.comment.as_str(),
                )
            })
            .collect::<Vec<_>>();
        assert_eq!(columns, expected);
        assert!(
            matches!(input.partition_keys(), [key] if key.name() == "partition_start" && key.r#type() == Some("string"))
        );
        assert_eq!(
            params["storage.location.template"],
            "s3://bucket/snapshots/active/partition_start=${partition_start}/"
        );
        assert_eq!(
            params["projection.partition_start.range"],
            "2026-11-03,2026-11-17"
        );
        assert_eq!(params["projection.partition_start.interval"], "7");
        assert_eq!(params["projection.partition_start.interval.unit"], "DAYS");
        assert_eq!(params["classification"], "parquet");
        assert_eq!(params["projection.enabled"], "true");
        assert_eq!(params["projection.partition_start.format"], "yyyy-MM-dd");
    }

    #[test]
    fn a_table_is_current_only_when_glue_serves_all_of_it() {
        let definition = semi_hourly_prices();
        let input = definition
            .table_input(projection("s3://bucket/snapshots/a/"))
            .unwrap();
        let table = written(&input);
        assert!(is_current(&table, &input));

        let mut with_glue_parameter = table.clone();
        with_glue_parameter
            .parameters
            .as_mut()
            .unwrap()
            .insert("transient_lastDdlTime".to_owned(), "1".to_owned());
        assert!(is_current(&with_glue_parameter, &input));

        let moved = definition
            .table_input(projection("s3://bucket/snapshots/b/"))
            .unwrap();
        assert!(!is_current(&table, &moved));

        let mut recommented = table.clone();
        recommented
            .storage_descriptor
            .as_mut()
            .unwrap()
            .columns
            .as_mut()
            .unwrap()[1]
            .comment = Some("An older description.".to_owned());
        assert!(!is_current(&recommented, &input));

        let mut redescribed = table.clone();
        redescribed.description = Some("An older description.".to_owned());
        assert!(!is_current(&redescribed, &input));
    }

    #[test]
    fn archive_location_does_not_match_another_output() {
        let root = "s3://bucket/parquet/securities_semi_hourly_prices/";
        let snapshots = "s3://bucket/parquet/securities_semi_hourly_prices/snapshots/";
        let id = "fda95c25-d7d7-4ec2-b9c3-4d90b81cda95";
        assert!(is_archive_location(root, root, snapshots));
        assert!(is_archive_location(
            &format!("{snapshots}{id}/"),
            root,
            snapshots
        ));
        assert!(!is_archive_location(
            "s3://bucket/parquet/index_daily_change_regular_hours_cap_weight/",
            root,
            snapshots
        ));
        assert!(!is_archive_location(
            &format!("{snapshots}not-a-checkpoint/"),
            root,
            snapshots
        ));
    }
}
