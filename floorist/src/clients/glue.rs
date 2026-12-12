use anyhow::{Context, Result, ensure};
use aws_config::SdkConfig;
use aws_sdk_glue::{
    Client,
    types::{Column, Table, TableInput},
};
use chrono::NaiveDate;
use uuid::Uuid;

use crate::partition::{self, PartitionPeriod};

use super::s3::{Archive, SNAPSHOTS};

pub const DEFAULT_DATABASE: &str = "stream_lines_market_data";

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

    pub fn is_current(&self, table: &Table) -> bool {
        has_partition_key(table)
            && table
                .storage_descriptor()
                .and_then(|descriptor| descriptor.location())
                == Some(self.location.as_str())
            && table.parameters().is_some_and(|params| {
                self.parameters
                    .iter()
                    .all(|(key, value)| params.get(*key) == Some(value))
            })
    }
}

pub struct ManifestTable {
    client: Client,
    database: String,
    table: String,
}

impl ManifestTable {
    pub fn new(database: String, table: String, config: &SdkConfig) -> Result<Self> {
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
            table,
        })
    }

    pub async fn current(&self, archive: &Archive) -> Result<Option<Table>> {
        let response = self
            .client
            .get_table()
            .database_name(&self.database)
            .name(&self.table)
            .send()
            .await;
        let table = match response {
            Ok(output) => output.table.context("Glue returned no table")?,
            Err(error)
                if error
                    .as_service_error()
                    .is_some_and(|error| error.is_entity_not_found_exception()) =>
            {
                return Ok(None);
            }
            Err(error) => {
                return Err(error)
                    .with_context(|| format!("read Glue table {}.{}", self.database, self.table));
            }
        };
        let storage = table
            .storage_descriptor()
            .context("Glue table has no storage descriptor")?;
        if !storage.location().is_some_and(|location| {
            is_archive_location(location, &archive.s3_url(""), &archive.s3_url(SNAPSHOTS))
        }) {
            return Ok(None);
        }
        ensure!(
            table.table_type() == Some("EXTERNAL_TABLE")
                && storage.input_format()
                    == Some("org.apache.hadoop.hive.ql.io.SymlinkTextInputFormat")
                && (table.partition_keys().is_empty() || has_partition_key(&table)),
            "Glue table {}.{} does not have a supported Floorist schema",
            self.database,
            self.table,
        );
        Ok(Some(table))
    }

    pub async fn activate(&self, table: Table, projection: Projection) -> Result<bool> {
        let version = table
            .version_id()
            .context("Glue returned no table version")?;
        let input = snapshot_table_input(&table, projection)?;
        let result = self
            .client
            .update_table()
            .database_name(&self.database)
            .version_id(version)
            .skip_archive(true)
            .table_input(input)
            .send()
            .await;
        match result {
            Ok(_) => Ok(true),
            Err(error)
                if error
                    .as_service_error()
                    .is_some_and(|error| error.is_concurrent_modification_exception()) =>
            {
                Ok(false)
            }
            Err(error) => Err(error).with_context(|| {
                format!(
                    "publish manifest snapshot to {}.{}",
                    self.database, self.table
                )
            }),
        }
    }
}

/// The table's location is the archive root, which infra sets before the first
/// publication, or one of the archive's snapshots.
fn is_archive_location(location: &str, root: &str, snapshots: &str) -> bool {
    location.trim_end_matches('/') == root.trim_end_matches('/')
        || location
            .strip_prefix(snapshots)
            .is_some_and(|id| Uuid::parse_str(id.trim_end_matches('/')).is_ok())
}

fn has_partition_key(table: &Table) -> bool {
    matches!(table.partition_keys(), [key] if key.name() == partition::KEY && key.r#type() == Some("string"))
}

fn snapshot_table_input(table: &Table, projection: Projection) -> Result<TableInput> {
    let mut storage = table
        .storage_descriptor()
        .cloned()
        .context("Glue table has no storage descriptor")?;
    storage.location = Some(projection.location);
    let mut parameters = table.parameters().cloned().unwrap_or_default();
    parameters.extend(
        projection
            .parameters
            .map(|(key, value)| (key.to_owned(), value)),
    );
    TableInput::builder()
        .name(table.name())
        .set_description(table.description.clone())
        .set_owner(table.owner.clone())
        .retention(table.retention)
        .set_last_access_time(table.last_access_time)
        .set_last_analyzed_time(table.last_analyzed_time)
        .set_table_type(table.table_type.clone())
        .partition_keys(
            Column::builder()
                .name(partition::KEY)
                .r#type("string")
                .build()?,
        )
        .storage_descriptor(storage)
        .set_parameters(Some(parameters))
        .build()
        .context("build Glue manifest table update")
}

#[cfg(test)]
mod tests {
    use super::*;
    use aws_sdk_glue::types::StorageDescriptor;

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
    fn snapshot_update_adds_projection_to_the_existing_table() {
        let table = Table::builder()
            .name("securities_semi_hourly_prices")
            .table_type("EXTERNAL_TABLE")
            .parameters("classification", "parquet")
            .storage_descriptor(
                StorageDescriptor::builder()
                    .location("s3://bucket/unpublished/")
                    .columns(
                        Column::builder()
                            .name("market_timestamp")
                            .r#type("timestamp")
                            .build()
                            .unwrap(),
                    )
                    .build(),
            )
            .build()
            .unwrap();
        let root = "s3://bucket/snapshots/active/";
        let projection = Projection::new(
            root.to_owned(),
            "2026-11-03".parse().unwrap(),
            "2026-11-17".parse().unwrap(),
            "P7D".parse().unwrap(),
        );
        let update = snapshot_table_input(&table, projection).unwrap();
        let storage = update.storage_descriptor().unwrap();
        let params = update.parameters().unwrap();

        assert_eq!(update.name(), "securities_semi_hourly_prices");
        assert_eq!(storage.location(), Some(root));
        assert_eq!(
            storage.columns(),
            table.storage_descriptor().unwrap().columns()
        );
        assert!(
            matches!(update.partition_keys(), [key] if key.name() == "partition_start" && key.r#type() == Some("string"))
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
            "s3://bucket/parquet/index_daily_change_regular_hours/",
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
