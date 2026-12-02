# Floorist

<div align="center">
  <img src="docs/parquet.png" alt="Floorist logo" />
</div>

Floorist pushes data from influxDb to parquets on S3 for Athena queries as required by Bedrock AgentCore.

Use Rust 1.100 or later.

## Run locally

`--from` is inclusive. `--to` is exclusive. Use windows of up to 31 days. Each query has a 120-second timeout and a 64 MiB decoded CSV limit. Shorten the window if the query exceeds either limit. The exporter validates the full response before publishing and emits an empty Parquet file for an empty window. Explicit output filenames must be new. `--output` allows to store results locally for inspection.

## Sync and rebuild

`sync` starts from `--from` on the first run. Subsequent runs resume from the published state. An explicit `--to` is an exclusive cutoff. For a schedule, omit `--to` to round down to a completed 30-minute boundary after a 120-minute delay. Configure `--lag-minutes` for your producer schedule. The delay is a heuristic. To align with a known `gather` completion, have the caller pass its confirmed cutoff.

```sh
export FLOORIST_OUTPUT=s3://your-bucket/parquet
floorist sync --from 2016-01-01T00:00:00Z
floorist sync
```

Floorist writes one file per UTC month by reading one batch at a time into the same Parquet writer. `--batch-days` defaults to 7 and can be reduced if InfluxDB hits the timeout or response size limit. `sync` publishes each successful month and refreshes the last partial month as the cutoff advances. It rejects a refresh if the previously published range now has fewer rows in InfluxDB. Use a rebuild to apply historical deletions or changes to completed months.

```sh
floorist rebuild \
  --release ticker-repair-2026-11 \
  --from 2016-01-01T00:00:00Z --to 2026-11-30T00:00:00Z
```

## Query the published data in Athena

The [Floorist Athena nested stack](../infra/lib/services/athena-stack.ts) registers `stream_lines_market_data.bars_30m` and creates the `floorist` Athena workgroup. It reuses `S3_APP_BUCKET` and accepts a relative `FLOORIST_PARQUET_PATH` that defaults to `parquet`. Set `FLOORIST_OUTPUT` to the corresponding S3 URI when running Floorist.

After deployment, publish data with `sync` or `rebuild`. In Athena, select the `floorist` workgroup and run:

```sql
SELECT count(*) FROM stream_lines_market_data.bars_30m;
```

## Verify

Run `cargo test --locked`. For the first live run, compare the row count and sampled OHLC, VWAP, and trading values against InfluxDB for the same window before loading the file into an analytical table.
