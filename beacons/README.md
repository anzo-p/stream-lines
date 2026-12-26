# Beacons

<div align="center">
  <img src="docs/beacons.png" alt="Beacon image" />
</div>

Beacons are something to look out for when the weather is foggy or stormy, like company fundamentals when the markets go wild.

This service fetches the income statements, balance sheets and cash flows of some 200 companies from Alpha Vantage and publishes them as Athena tables, for [Tug](../tug). It also writes each company's newest quarterly share count to S3, which weighs [Gather](../gather)'s cap-weight indexes.

## Run locally

Use Python 3.11. Set `AWS_REGION` and `S3_DATA_BUCKET` in `.env`, and log in to AWS.

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
set -a; source .env; set +a

beacons                  # fetch 25 statements and publish
beacons --calls 10       # fetch fewer
beacons --ticker VZ      # fetch all statements of one company
beacons --publish-only   # only rebuild glue tables
```

First fetches what is missing, then statements whose newest report lacked its currency a week ago or longer, since Alpha Vantage fills in new reports over days, then what was fetched longest ago. Free tier gives 25 API calls per day. Enough to fill the 200 companies in about a month, which is more frequent than the quarterly reports.

## Run as an ECS Task

```
export AWS_DEFAULT_REGION=eu-north-1
CLUSTER="$(aws ecs list-clusters --query "clusterArns[?contains(@, 'StreamLines')] | [0]" --output text)"
SUBNET="$(aws ec2 describe-subnets --filters Name=tag:aws-cdk:subnet-name,Values=private \
  --query 'Subnets[0].SubnetId' --output text)"
GROUP="$(aws ec2 describe-security-groups --filters Name=group-name,Values='*Beacons*' \
  --query 'SecurityGroups[0].GroupId' --output text)"

aws ecs run-task \
  --cluster "$CLUSTER" \
  --task-definition BeaconsTaskDefinition \
  --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNET],securityGroups=[$GROUP],assignPublicIp=DISABLED}"
```


## The schema decides

Fields and tables come from [protocol/datasets](../protocol/datasets). Beacons refuses to start if it does not match. To add a statement:

1. Add its schema
2. Describe its table in `datasets.json`, owned by `beacons`
3. Add its endpoint to `DATASET_IDS_BY_FUNCTION` in `statements.py`.

Files are laid out in S3 as in [Floorist](../floorist/README.md).

## Mind the data

Single amounts can be wrong or missing, above all in the latest quarter. The table and column descriptions say what to watch for.

## Check

```bash
ruff check . && ruff format --check . && mypy && pytest
```
