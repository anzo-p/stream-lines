# Floorist

<div align="center">
  <img src="docs/parquet.png" alt="Floorist image" />
</div>

Floorist lays **parquets** with the loving care and nimble hands of a **florist**.

This service exports price data from InfluxDB to Parquet files on S3 and publishes them as Athena tables, for [Tug](../tug/readme.md).

## Run

Use Rust 1.100 or later. Set these in `.env`, log in to AWS, and have InfluxDB running.

```bash
INFLUXDB_URL=
INFLUXDB_ORG=
INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL=
INFLUXDB_TOKEN=
FLOORIST_OUTPUT=s3://your-bucket/parquet
```

In AWS, `INFLUXDB_TOKEN_SECRET` names a Secrets Manager secret to take the token from, from its `influxdb.token` field.

```bash
set -a; source .env; set +a
DATASET=securities-semi-hourly-prices

# first sync needs a start, later ones continue where the last one ended
cargo run --locked -- sync --dataset $DATASET --from 2016-01-01T00:00:00Z
cargo run --locked -- sync --dataset $DATASET

# export everything again, and publish only when all of it is done
cargo run --locked -- rebuild --dataset $DATASET --release monthly \
  --from 2016-01-01T00:00:00Z --to 2026-12-01T00:00:00Z

# only update the Athena table, such as after editing a description
cargo run --locked -- publish-manifests --dataset $DATASET

# export to a local file, to look at, in this case up to 31 days
cargo run --locked -- --dataset $DATASET --output sample.parquet \
  --from 2026-11-01T00:00:00Z --to 2026-12-01T00:00:00Z
```

`--from` is included, `--to` is not. Add `--help` to any command for the rest. If InfluxDB times out, lower `--batch-days`.

Sync is safe to run at any time. It stays two hours behind the clock. Each run exports the unfinished Parquet file again, and a finished one for two more days, to pick up late changes. Older changes need a rebuild.

## The schema decides

Tables come from [protocol/json-schema](../protocol/json-schema): every dataset in `datasets.json` whose `athena.owner` is `floorist`. Floorist refuses to run if they do not match. To add a dataset:

1. Add its schema, also to `SCHEMAS` in `src/datasets.rs`
2. Describe it in `datasets.json`, owned by `floorist`
3. Deploy infra, which lets Floorist write the table.

`athena.partitionPeriod` is the time one Parquet file covers: `P1M`, `P1Y`, or days such as `P7D`. Changing it needs a rebuild.

## Files on S3

```
{prefix}/{table}/manifest.txt         the active release
{prefix}/{table}/state/               checkpoints
{prefix}/{table}/snapshots/           what Athena reads
{prefix}/{table}/releases/{release}/  Parquet files
{prefix}/staging/{table}/             one-off exports
```

## Check

```bash
cargo fmt --check && cargo clippy --locked --all-targets && cargo test --locked
```
