use anyhow::{Context, Result, ensure};
use serde_json::Value;

pub(crate) const DATASET_REGISTRY: &str = include_str!("../../protocol/json-schema/datasets.json");
pub(crate) const SEMI_HOURLY_PRICES: &str = "securities-semi-hourly-prices";

// Shared name for the Athena table and the S3 archive paths.
pub(crate) const PUBLISHED_DATASET_NAME: &str = "prices_30m";

pub(crate) fn semi_hourly_influx_measurement() -> Result<String> {
    semi_hourly_dataset()?["influx"]["measurement"]
        .as_str()
        .filter(|name| !name.trim().is_empty())
        .map(str::to_owned)
        .with_context(|| {
            format!("datasets.json has no Influx measurement for {SEMI_HOURLY_PRICES}")
        })
}

pub(crate) fn semi_hourly_interval_seconds() -> Result<i64> {
    let dataset = semi_hourly_dataset()?;
    let period = dataset["aggregationPeriod"].as_str().with_context(|| {
        format!("datasets.json has no aggregationPeriod for {SEMI_HOURLY_PRICES}")
    })?;
    let minutes = period
        .strip_prefix("PT")
        .and_then(|duration| duration.strip_suffix('M'))
        .and_then(|minutes| minutes.parse::<i64>().ok())
        .filter(|&minutes| minutes > 0)
        .with_context(|| format!("expected a positive whole-minute aggregationPeriod for {SEMI_HOURLY_PRICES}, got {period}"))?;
    minutes
        .checked_mul(60)
        .context("aggregation period is too large")
}

fn semi_hourly_dataset() -> Result<Value> {
    let mut registry: Value =
        serde_json::from_str(DATASET_REGISTRY).context("parse datasets.json")?;
    let dataset = registry["datasets"][SEMI_HOURLY_PRICES].take();
    ensure!(
        dataset.is_object(),
        "datasets.json has no dataset {SEMI_HOURLY_PRICES}"
    );
    Ok(dataset)
}
