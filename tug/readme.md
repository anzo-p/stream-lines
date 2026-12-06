# Tug

<div align="center">
  <img src="docs/tug.png" alt="Brook image" />
</div>

Tug is an AI Agent for AWS Bedrock AgentCore that uses our own data from InfluxDb as its context, though a parquet-athena setup.

## Run locally

From the Tug directory, install the package in a virtual environment.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

Configure AWS credentials and set `AWS_REGION`, `BEDROCK_MODEL_ID`, `TUG_ATHENA_DATABASE`, `TUG_ATHENA_TABLE`, and `TUG_ATHENA_WORKGROUP`. Then start the Flask development server.

```sh
python -m flask --app tug.app run --port 8080
```
