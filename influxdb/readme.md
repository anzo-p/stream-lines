# InfluxDB

Keeps the market data, the index and the training data. See the [example queries](queries/example_queries.flux) and [dashboards](dashboards).

## Run locally

Create `.env` with a new password and admin token. This leaves an existing `.env` as it is:

```bash
[ -e .env ] || (umask 077; cat > .env <<END
DOCKER_INFLUXDB_INIT_MODE=setup
DOCKER_INFLUXDB_INIT_USERNAME=stream-lines
DOCKER_INFLUXDB_INIT_PASSWORD=$(openssl rand -hex 16)
DOCKER_INFLUXDB_INIT_ORG=stream-lines
DOCKER_INFLUXDB_INIT_BUCKET=stream-lines-market-data-historical
DOCKER_INFLUXDB_INIT_RETENTION=0
DOCKER_INFLUXDB_INIT_ADMIN_TOKEN=$(openssl rand -hex 32)
END
)
```

Then start it. This also creates the buckets that the services use, if they are missing:

```bash
docker compose up -d
```

It answers on http://localhost:8086, or `http://host.docker.internal:8086` from another container. Give the services the organization `stream-lines`, and the admin token from `.env` as `INFLUXDB_TOKEN`. In Gather it is called `influxdb.token`.

Without `INFLUXDB_TOKEN`, Narwhal, Currents and Ripples fetch the token of the InfluxDB on AWS.

## Choose local or AWS

The commands below read these variables. The token goes straight into the environment, so you never see or copy it.

Local:

```bash
export INFLUX_HOST=http://localhost:8086 INFLUX_ORG=stream-lines
export INFLUX_TOKEN="$(grep '^DOCKER_INFLUXDB_INIT_ADMIN_TOKEN=' .env | cut -d= -f2-)"
```

AWS, after [opening the tunnel](../infra/readme.md#open-influxdb):

```bash
export INFLUX_HOST=http://localhost:8086 INFLUX_ORG=stream-lines
export INFLUX_TOKEN="$(aws ssm get-parameter --region eu-north-1 --with-decryption \
  --name /prod/influxdb/market-data-historical/read-write --query Parameter.Value --output text)"
```

This token only covers the historical bucket. The [infra readme](../infra/readme.md#set-up-a-new-account) lists the others. To manage buckets and tokens, use the admin token:

```bash
export INFLUX_TOKEN="$(aws ssm get-parameter --region eu-north-1 --with-decryption \
  --name /prod/influxdb/admin-token/init --query Parameter.Value --output text)"
```

In the browser, http://localhost:8086 opens the Data Explorer and the [dashboards](dashboards), for queries such as the [examples](queries/example_queries.flux). On AWS, log in with this password, which also gives admin rights. Locally, it is `DOCKER_INFLUXDB_INIT_PASSWORD` in `.env`.

```bash
aws ssm get-parameter --region eu-north-1 --with-decryption \
  --name /prod/influxdb/password --query Parameter.Value --output text | pbcopy   # to the clipboard
```

**Both use port 8086, so run only one at a time,** and check which one it is before you delete anything.

## Commands

Install the CLI with `brew install influxdb-cli`.

```bash
# buckets
influx bucket list
influx bucket create --name <name> --retention 30d     # 0 keeps the data forever
influx bucket delete --name <name>

# tokens
influx auth list                                       # shows the tokens
influx auth create --description "read" --read-buckets
influx auth create --description "read and write" --read-buckets --write-buckets
influx auth create --description "one bucket" --read-bucket <bucket id> --write-bucket <bucket id>

# query
influx query 'from(bucket: "stream-lines-market-data-historical") |> range(start: -1h)'

# delete one ticker from one measurement. Leave out the ticker to delete the whole measurement
influx delete --bucket stream-lines-market-data-historical \
  --start 2016-01-01T00:00:00Z --stop 2099-12-31T00:00:00Z \
  --predicate '_measurement="<measurement>" AND ticker="<ticker>"'
```

To set up an empty InfluxDB that was started without `.env`:

```bash
influx setup --org stream-lines --bucket stream-lines-market-data-historical \
  --username <name> --password <password> --token <token> --retention 0 --force
```

The same delete over the REST API:

```bash
curl --fail-with-body -X POST \
  "$INFLUX_HOST/api/v2/delete?org=$INFLUX_ORG&bucket=stream-lines-market-data-historical" \
  -H "Authorization: Token $INFLUX_TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"start":"2016-01-01T00:00:00Z","stop":"2099-12-31T00:00:00Z","predicate":"_measurement=\"<measurement>\" AND ticker=\"<ticker>\""}'
```

## The image for AWS

AWS runs our own image: InfluxDB 2.7 with Botocore added. It comes from our own repository, which also avoids the download limits of Docker Hub. CI does not build it.

```bash
export AWS_DEFAULT_REGION=eu-north-1
REGISTRY="$(aws sts get-caller-identity --query Account --output text).dkr.ecr.eu-north-1.amazonaws.com"
aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY"
docker build --platform linux/arm64 -t "$REGISTRY/stream-lines-influxdb:2.7" -t "$REGISTRY/stream-lines-influxdb:latest" .
docker push --all-tags "$REGISTRY/stream-lines-influxdb"
```

The machine on AWS downloads it only when it first starts, so a new image needs a [new machine](../infra/readme.md#set-up-a-new-account).
