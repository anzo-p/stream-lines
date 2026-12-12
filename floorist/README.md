# Floorist

<div align="center">
  <img src="docs/parquet.png" alt="Floorist image" />
</div>

Floorist pushes data from influxDb to **parquets** on S3 for Athena queries as required by Bedrock AgentCore - with the loving care and nimble hands of a florist.

Use Rust 1.100 or later.

## Datasets

Every command takes `--dataset`, an id in `protocol/json-schema/datasets.json`. Floorist exports the datasets whose `athena.owner` is `floorist`: today `securities-semi-hourly-prices`, `securities-daily-change-regular-hours` and `index-daily-change-regular-hours`. It reads the Influx measurement, the columns, the aggregation period and the partition period from there, and refuses to run if the schema, the Influx mapping and the Athena columns disagree. A new JSON Schema file must also be added to `SCHEMAS` in `src/datasets.rs`.

`athena.partitionPeriod` sets the span of one Parquet file and Athena partition: `P1M` for UTC calendar months, `P1Y` for calendar years, or a number of days such as `P7D`. Pick it from the data volume: the 30-minute prices use months, about 4 MB per file, and the daily datasets use years. Sync exports the unfinished partition again on every run, so a longer period also means more data read from InfluxDB per sync. To change the period of a published dataset, edit it in datasets.json and rebuild into a new release; sync refuses a release with a different period.

Each dataset has its own archive under the S3 prefix, named after its Athena table:

```
{prefix}/{table}/manifest.txt          active release; its checkpoint is in the object metadata
{prefix}/{table}/state/{id}.json       release checkpoints
{prefix}/{table}/snapshots/{id}/...    Athena partition manifests
{prefix}/{table}/releases/{release}/   Parquet files and rebuild checkpoints
{prefix}/staging/{table}/...           one-off exports
```

Floorist owns the Glue table of each of these datasets in the Athena database, by default `stream_lines_market_data`. Every publish, after sync, rebuild or `publish-manifests`, writes the whole table from datasets.json and the JSON Schema: the description, the columns and their comments, the partition key, the projection and the active snapshot. It creates the table if Glue has none, and skips the write if Glue already serves it as written. It leaves alone a table of the same name that reads another archive. Infra reads the same `athena.owner` to grant Floorist write access to exactly these tables. It creates only the database, so a deploy never changes them.

## Run locally

`--from` is inclusive. `--to` is exclusive. Use windows of up to 31 days. Each query has a 120-second timeout and a 64 MiB decoded CSV limit. Shorten the window if the query exceeds either limit. The exporter validates the full response before publishing and emits an empty Parquet file for an empty window. Explicit output filenames must be new. `--output` allows to store results locally for inspection.

## Sync and rebuild

`sync` starts from `--from` on the first run. Subsequent runs resume from the published state. An explicit `--to` is an exclusive cutoff. For a schedule, omit `--to` to round down to a completed dataset aggregation boundary after a 120-minute delay. For daily datasets the boundary is UTC midnight, so the current day is left out. Configure `--lag-minutes` for your producer schedule. The delay is a heuristic. To align with a known `gather` completion, have the caller pass its confirmed cutoff.

Sync is idempotent and does not depend on how often it runs. Each run exports whatever is missing up to the cutoff, and exports the unfinished partition again from its start. Partitions that end within `--settle-days` of the cutoff are also exported again, which picks up late data and values the producer rewrites. Changes older than that need a rebuild.

```sh
export FLOORIST_OUTPUT=s3://your-bucket/parquet
floorist sync --dataset securities-semi-hourly-prices --from 2016-01-01T00:00:00Z
floorist sync --dataset securities-semi-hourly-prices
```

### Sync mode

Sync initializes the parquets, extends the tail partition, or adds files for new partitions, whichever remains undone.
```
# --from and --to optional after first run
cargo run --locked -- sync \
  --dataset securities-semi-hourly-prices \
  --from yyyy-mm-ddThh:mm:ssZ \
  --to yyyy-mm-ddThh:mm:ssZ
```

### Rebuild mode

Rebuild writes an entirely new set of parquets and publishes it all only after the full range finishes. This leaves Glue and Athena to read the currently manifested parquets.

```
cargo run --locked -- rebuild \
  --dataset securities-semi-hourly-prices \
  --release monthly-partitions \
  --from yyyy-mm-ddT00:00:00Z
```

### Command-line parameters

| param | mode | description |
|---|---|---|
| ‑‑dataset | all | Dataset id in `protocol/json-schema/datasets.json`. Required. |
| ‑‑from | one-off <br>first sync on empty <br>rebuild | Inclusive start, as an RFC 3339 timestamp. |
| ‑‑to   | one-off <br>rebuild | Exclusive cutoff, in the same timestamp format. Optional for sync. |
| ‑‑output | one-off only | Overrides FLOORIST_OUTPUT. Accept a new local filename, a new S3 .parquet object key, or an S3 prefix. |
| --batch‑days | sync <br>rebuild | Maximum days per InfluxDB query, 1–31, default 7. Lower it if queries exceed the 120-second timeout or 64 MiB response limit. |
| ‑‑lag‑minutes | sync only | Unless `--to` will omit this lag from wall time. Default 120. |
| ‑‑settle‑days | sync only | Days before the cutoff in which the source may still change. Partitions that end within them are exported again. Default 2. |
| ‑‑release | rebuild | Names the release under `releases/`.|

## Verify

Run `cargo test --locked`. For the first live run, compare the row count and sampled OHLC, VWAP, and trading values against InfluxDB for the same window before loading the file into an analytical table.
