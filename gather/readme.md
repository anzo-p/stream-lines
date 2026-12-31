# Gather

| From aggregated index value..               | to a breakdown of underlying development, and beyond..|
|---------------------------------------------|-------------------------------------------------------|
| ![](doc/images/index_trend_logarithmic.jpg) | ![](doc/images/securities_trend_logarithmic.jpg)      |

Gather fetches historical market data and calculates two synthetic indexes of its companies. The cap-weight one follows the S&P 500's weekly and monthly moves closely. The purpose is to peek into the developments behind those moves, not to copy the S&P 500.

- **Prices** from [Alpaca](https://docs.alpaca.markets/reference/stockbars-1), as 30-minute bars since 2016
- **VIX**, the volatility index, and **Treasury yields and spreads**, from [Fred](https://fred.stlouisfed.org/)

Everything goes to InfluxDB. See the [example queries](../influxdb/queries/example_queries.flux) for what to look for.

## The index

Both indexes move from close to close, and their weights are set again every day:

- **Equal weight**: every company weighs the same, so it shows the average company.
- **Cap weight**: each company weighs by its market cap at the previous close: the close times its newest quarterly share count, which Beacons writes to S3. It shows the market.

Each company's daily row carries its weight in both, so any move can be split into the companies behind it. A new company joins at the equal-weight index's previous close. Dividends and brokerage fees are left out.

## Run locally

Use Java 17, log in to AWS for the API keys, and start [InfluxDB](../influxdb/readme.md). Set these in `.env`:

```bash
AWS_REGION=eu-north-1
GATHER_DYNAMODB_TABLE_NAME=
S3_DATA_BUCKET=
INFLUXDB_URL=http://localhost:8086
INFLUXDB_ORG=stream-lines
INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL=stream-lines-market-data-historical
influxdb.token=
```

```bash
./gradlew bootRun
```

It starts fetching right away, and then on weekdays at 20 past every hour from 08:20 to 18:20 New York time, and at 09:55. The DynamoDB table remembers the state of the index, so use another table than the one on AWS.

## Run as an ECS Task

Deployed with `runMode=slim`, Gather runs as a task scheduled by AWS. To start one at once:

```bash
export AWS_DEFAULT_REGION=eu-north-1
CLUSTER="$(aws ecs list-clusters --query "clusterArns[?contains(@, 'StreamLines')] | [0]" --output text)"
SUBNET="$(aws ec2 describe-subnets --filters Name=tag:aws-cdk:subnet-name,Values=private \
  --query 'Subnets[0].SubnetId' --output text)"
GROUP="$(aws ec2 describe-security-groups --filters Name=group-name,Values='*Gather*' \
  --query 'SecurityGroups[0].GroupId' --output text)"

aws ecs run-task \
  --cluster "$CLUSTER" \
  --task-definition GatherTaskTaskDefinition \
  --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNET],securityGroups=[$GROUP],assignPublicIp=DISABLED}" \
  --overrides '{"containerOverrides":[{"name":"GatherContainer","environment":[{"name":"GATHER_JOB_NAME","value":"fetch_and_process_index"}]}]}'
```

This run mode does not serve out the `GET /market-data/total-trading-volumes`.

## The schema decides

[protocol/datasets](../protocol/datasets) decides what Gather stores in InfluxDB:

- `datasets.json` names the measurements, and maps each value to a tag or a field.
- `price-aggregate.v1.schema.json` gives the shape of `BarData`, the fetched bars.
- `price-change.v1.schema.json` gives the shape of `PriceChange`, the daily changes of the companies and the index.
- `economic-series.v1.schema.json` gives the shape of `EconomicObservation`, the daily FRED values. Gather fetches every series that its `seriesId` lists.

Gather refuses to start if its classes do not match. Renaming a measurement does not move the data already stored. Only `vix-daily`, which Narwhal reads, is still written by hand.

## When tickers change

Companies are listed in [companies.yaml](../protocol/companies.yaml). After any change, Gather fetches the missing history and recalculates the index by itself.

- **New company:** add it to the list, and push a new image.
- **Renamed ticker:** change it in the list, delete the old ticker, and push a new image right after.
- **Split or merger:** wait a few days for Alpaca to adjust its history. Run `./gradlew alpacaPriceTest`, which tells if the price corrections in the list need a change. Then delete the ticker.

Delete a ticker:

```bash
curl --fail-with-body -X POST \
  "$INFLUXDB_URL/api/v2/delete?org=$INFLUXDB_ORG&bucket=$INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL" \
  -H "Authorization: Token $INFLUXDB_TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"start":"2016-01-01T00:00:00Z","stop":"2099-12-31T00:00:00Z","predicate":"ticker=\"<ticker>\""}'
```

Finally rebuild the Athena tables with [Floorist](../floorist/README.md), because the history has changed.

## Check

```bash
./gradlew test
```
