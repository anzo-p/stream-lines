# Narwhal

<div align="center">
  <img src="doc/images/narwhal.png" alt="Narwhal image" />
</div>

Narwhals are [a sea species](https://en.wikipedia.org/wiki/Narwhal) remarkably well adapted to sense themselves around in the waters.

Narwhal predicts how deep the index calculated by [Gather](../gather/readme.md) will fall. It composes training data from what Gather stores in InfluxDB, has AWS SageMaker train an XGBoost model on it, and then runs predictions with that model.

XGBoost trains and predicts fast, and suits financial data, which is continuous, noisy, and of widely varying magnitudes.

## Models

| Program                           | Predicts                                        |
|-----------------------------------|-------------------------------------------------|
| `drawdown-next-bank-day`          | The drawdown on the next bank day               |
| `forward-max-drawdown-two-weeks`  | The deepest drawdown within the next two weeks  |
| `forward-max-drawdown-five-weeks` | The deepest drawdown within the next five weeks |

The training data starts in June 2016, when Alpaca's history is in shape. All of it goes to InfluxDB, but SageMaker gets all but the last 1.5 years, so the model must truly predict that period. The predictions also go to InfluxDB, to compare with the actual drawdown:

![Prediction chart](doc/images/prediction.png)

Above, the training data spans Aug 2016 – Aug 2024. Until then the prediction follows it well, since the model has seen that data. After that, the prediction is on its own.

## How it runs

On AWS, Narwhal runs as a task scheduled on weekdays at 12 and 16 New York time:

1. **:20 `weekdaily_training_job`** writes the training data to InfluxDB, and to S3 as `<training path>/<program>/latest/training-data.csv`.
2. That file starts SageMaker training. The model is saved under `<runs path>/<program>/`, and copied to `<latest path>/<program>/`.
3. **:40 `weekdaily_intraday_prediction_job`** predicts with the latest model of each program, and writes the predictions to InfluxDB.

## Run locally

Use Python 3.11, log in to AWS for S3, and start [InfluxDB](../influxdb/readme.md). Set these in `.env`:

```bash
AWS_REGION=eu-north-1
INFLUXDB_URL=http://localhost:8086
INFLUXDB_ORG=stream-lines
INFLUXDB_TOKEN=
INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL=stream-lines-market-data-historical
INFLUXDB_BUCKET_MARKET_DATA_REALTIME=stream-lines-market-data-realtime
INFLUXDB_BUCKET_TRAINING_DATA=stream-lines-training-data
S3_DATA_BUCKET=
S3_TRAINING_KEY=
S3_MODELS_LATEST_KEY=
S3_MODELS_RUNS_KEY=
```

Training writes to `S3_DATA_BUCKET`. With the bucket on AWS, it also starts SageMaker training there.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
set -a; source .env; set +a

SCHEDULED_JOB_NAME=weekdaily_training_job python -m narwhal.scheduler
SCHEDULED_JOB_NAME=weekdaily_intraday_prediction_job python -m narwhal.scheduler
```

Or run it as an API, which starts the jobs in the background. In Docker, use `INFLUXDB_URL=http://host.docker.internal:8086`. The container has no AWS login, so give it one in `.env`, or both jobs fail at S3.

```bash
docker compose up --build
curl localhost:8000/health
curl -X POST localhost:8000/train
curl -X POST localhost:8000/predict
curl -X POST "localhost:8000/predict?program=<program>&model-id=<model ID>"
```

The model ID picks an earlier SageMaker run instead of the latest model. Runs before XGBoost 3.2, from before December 2026, no longer load.

## Run as an ECS Task

To start a job at once, here the prediction:

```bash
export AWS_DEFAULT_REGION=eu-north-1
CLUSTER="$(aws ecs list-clusters --query "clusterArns[?contains(@, 'StreamLines')] | [0]" --output text)"
SUBNET="$(aws ec2 describe-route-tables --filters Name=route.nat-gateway-id,Values='nat-*' \
  --query 'RouteTables[0].Associations[0].SubnetId' --output text)"
GROUP="$(aws ec2 describe-security-groups --filters Name=group-name,Values='*Narwhal*' \
  --query 'SecurityGroups[0].GroupId' --output text)"

aws ecs run-task \
  --cluster "$CLUSTER" \
  --task-definition NarwhalTaskDefinition \
  --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNET],securityGroups=[$GROUP],assignPublicIp=DISABLED}" \
  --overrides '{"containerOverrides":[{"name":"NarwhalContainer","environment":[{"name":"SCHEDULED_JOB_NAME","value":"weekdaily_intraday_prediction_job"}]}]}'
```

## The schema decides

[protocol/json-schema/datasets.json](../protocol/json-schema/datasets.json) names the measurements and fields Narwhal reads. A test fails if a query reads one that is not there. `drawdown-analysis` and `vix-daily` are not in the schema yet.

## Check

```bash
pytest
```
