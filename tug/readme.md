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

## Runtime logs

Tug emits one JSON completion record per invocation to stdout. It includes the request ID, outcome, HTTP status, timings for guardrail screening, Glue, Bedrock, and Athena, and the Athena query IDs. The screening fields record the check category, decision, score, and error code where available. `athena_bytes_scanned` is `null` when an execution has yet to report scan statistics. Warnings use the same request ID and include error codes where available. Prompts, SQL statements, and result rows stay out of these logs.
