# Floorist

<div align="center">
  <img src="docs/parquet.png" alt="Floorist image" />
</div>

Floorist pushes data from influxDb to **parquets** on S3 for Athena queries as required by Bedrock AgentCore - with the loving care and nimble hands of a florist.

Use Rust 1.100 or later.

## Run locally

`--from` is inclusive. `--to` is exclusive. Use windows of up to 31 days. Each query has a 120-second timeout and a 64 MiB decoded CSV limit. Shorten the window if the query exceeds either limit. The exporter validates the full response before publishing and emits an empty Parquet file for an empty window. Explicit output filenames must be new. `--output` allows to store results locally for inspection.

## Sync and rebuild

`sync` starts from `--from` on the first run. Subsequent runs resume from the published state. An explicit `--to` is an exclusive cutoff. For a schedule, omit `--to` to round down to a completed dataset aggregation boundary after a 120-minute delay. Configure `--lag-minutes` for your producer schedule. The delay is a heuristic. To align with a known `gather` completion, have the caller pass its confirmed cutoff.

```sh
export FLOORIST_OUTPUT=s3://your-bucket/parquet
floorist sync --from 2016-01-01T00:00:00Z
floorist sync
```

### Sync mode

Sync initializes the parquets, extends the tail partition, or adds files for new partitions, whichever remains undone.
```
# --from and --to optional after first run
cargo run --locked -- sync \
  --from yyyy-mm-ddThh:mm:ssZ \
  --to yyyy-mm-ddThh:mm:ssZ
```

### Rebuild mode

Rebuild writes an entirely new set of parquets and publishes it all only after the full range finishes. This leaves Glue and Athena to read the currently manifested parquets.

```
cargo run --locked -- rebuild \
  --partition-period 7d
  --release seven-day-partitions \
  --from yyyy-mm-ddT00:00:00Z
```

### Command-line parameters

| param | mode | description |
|---|---|---|
| ‑‑from | one-off <br>first sync on empty <br>rebuild | Inclusive start, as an RFC 3339 timestamp. |
| ‑‑to   | one-off <br>rebuild | Exclusive cutoff, in the same timestamp format. Optional for sync. |
| ‑‑output | one-off only | Overrides FLOORIST_OUTPUT. Accept a new local filename, a new S3 .parquet object key, or an S3 prefix. |
| --batch‑days | sync <br>rebuild | Maximum days per InfluxDB query, 1–31, default 7. Lower it if queries exceed the 120-second timeout or 64 MiB response limit. |
| ‑‑partition‑period | sync <br>rebuild | Length of one Parquet partition and its Athena manifest. Use `month` for UTC calendar months or a positive whole number of days such as `7d` or `1d`. Defaults to the saved period, or `month` for a new archive. |
| ‑‑lag‑minutes | sync only | Unless `--to` will omit this lag from wall time. Default 120. |
| ‑‑release | rebuild | Names the release under `releases/`.|

## Verify

Run `cargo test --locked`. For the first live run, compare the row count and sampled OHLC, VWAP, and trading values against InfluxDB for the same window before loading the file into an analytical table.
