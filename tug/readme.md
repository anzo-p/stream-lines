# Tug

<div align="center">
  <img src="docs/tug.png" alt="Brook image" />
</div>

Tug is an AI Agent for AWS Bedrock AgentCore that uses our own data from InfluxDb as its context, though a parquet-glue-athena setup.

### Run locally

From the Tug directory, install the package in a virtual environment.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

Configure AWS credentials and set the variables below. `TUG_BEDROCK_MODELS` holds the models a request can name, and `TUG_DEFAULT_MODEL` is the one used when it names none. `infra/lib/services/tug-stack.ts` has the deployed ones.

```sh
export AWS_REGION=eu-north-1
export TUG_ATHENA_WORKGROUP=athenaWorkGroup
export TUG_BEDROCK_MODELS='{"ergo": {"model_id": "global.amazon.ergo-1.0", "max_tokens": 16384}}'
export TUG_DEFAULT_MODEL=ergo
python -m flask --app tug.app run --port 8080
```

A model can have `calls_per_minute`. Tug then spaces out its calls to that model, so Bedrock throttles them less. The first five can go at once, and time spent in Athena or Python counts as waiting. Each Tug process keeps its own count.

### Tables

Tug learns its Athena tables from `protocol/json-schema`: every dataset in `datasets.json` with an `athena` section, with its columns, key, partitions and what its rows mean. It reads the protocol from `../protocol/json-schema` in a checkout, or from `TUG_PROTOCOL_DIR`, which the image sets. Tug refuses to start unless the protocol fully describes each table.

The system prompt is built from the same protocol: what each table's rows mean, its columns, and how the tables relate. To change what the model knows about a table, edit the protocol. `src/tug/model_context/recipes.py` adds example queries for common questions. An example is left out when a table it needs is not in the protocol.

Before each answer, Tug checks every table in Glue. If a table is missing, has other columns or types, or is not published with the partition period that `datasets.json` gives, Tug stops and returns 503 with the differences. The writer named in each table's `athena.owner`, today floorist, creates and publishes it. Run `floorist publish-manifests` for a table that is missing or not published yet.

Build the image from the repository root, so it gets the protocol too:

```sh
docker build -f tug/Dockerfile .
```

### Call deployed bedrock AgentCore runtime form CLI

```sh
  export TUG_RUNTIME_ARN="$(
    aws bedrock-agentcore-control list-agent-runtimes \
      --region eu-north-1 \
      --query "agentRuntimes[?agentRuntimeName=='tug_market_data'].agentRuntimeArn" \
      --output text
  )"

  aws bedrock-agentcore invoke-agent-runtime \
    --region eu-north-1 \
    --agent-runtime-arn "$TUG_RUNTIME_ARN" \
    --content-type application/json \
    --cli-binary-format raw-in-base64-out \
    --cli-read-timeout 610 \
    --payload '{"model":"ergo","prompt":"What was the VWAP and start time of the latest regular-session bar for NVDA?"}' \
    tug-response.json &&
  cat tug-response.json
```

### Progress updates

With `"stream": true` in the payload, Tug replies with server-sent events: `{"progress": "Running query 1"}` for each step, then the usual reply as the last one. Call it through Brook to see the updates as they happen. The AWS CLI saves the reply to a file instead.

### Analyze query results with Python

The Tug stack provisions an AgentCore Code Interpreter in `SANDBOX` mode and
passes its ID to Tug as `TUG_CODE_INTERPRETER_ID`. A standalone Tug enables the
tool when that variable points to a sandbox and its AWS identity can start,
invoke, and stop sessions on that interpreter.

Each Python call gets a fresh session and up to two successful Athena results
from the current request. The model sees at most 100 rows of a result. Python gets
all of them: Tug copies the CSV file that Athena wrote to S3 into the sandbox, and
loads it as a pandas DataFrame. A result can have up to 500,000 rows and 30 MB.
The sandbox has no execution role or storage mounts.
Tug stops the session after execution and allows up to two Python attempts
within the request's research limits.

Example prompt

> Fetch NVDA daily regular-session closes for November 2026 in Athena. Use
> Python to calculate the sample standard deviation of close-to-close
> percentage returns and report the number of returns used.

### Evaluate the models

`evaluation/` asks this checkout of Tug questions with known answers and checks the numbers in its replies. DuckDB works the known answers out from the published Parquet files, so they follow the data when it is reloaded.

```sh
python -m pip install -e '.[dev]'
python -m evaluation --answers-only
python -m evaluation --models nova sonnet --repeat 3
```

It needs the Tug stack deployed, because it takes the model profiles and limits from that runtime, and AWS credentials that can call Bedrock, Athena, Glue and S3. Every run calls the real models and costs money. Replies, SQL and timings go to `evaluation/output/`, which Git ignores. Add questions in `evaluation/questions.py`.
