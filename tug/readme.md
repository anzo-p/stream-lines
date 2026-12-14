# Tug

<div align="center">
  <img src="docs/tug.png" alt="Tug image" />
</div>

Tug is an AI Agent that *tugs* around an LLM for it to reach and settle into discoveries in the financial data of stream-lines.

It runs on AWS Bedrock AgentCore. The LLM queries our Athena tables, may analyze the results in a Python sandbox, and answers.

## Run locally

Use Python 3.10 or later, and log in to AWS.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

export AWS_REGION=eu-north-1 AWS_DEFAULT_REGION=eu-north-1
export TUG_ATHENA_WORKGROUP=athenaWorkGroup
export TUG_DEFAULT_MODEL=ergo
export TUG_BEDROCK_MODELS='{
  "ergo": {"model_id": "global.amazon.ergo-1.0", "max_tokens": 16384, "calls_per_minute": 9},
  "nova": {"model_id": "eu.amazon.nova-2-lite-v1:0", "max_tokens": 4096, "temperature": 0}
}'
# optional, for the Python sandbox
export TUG_CODE_INTERPRETER_ID="$(aws bedrock-agentcore-control list-code-interpreters \
  --query 'codeInterpreterSummaries[?name==`tug_market_data_python`].codeInterpreterId' --output text)"

flask --app tug.app run --port 8081
```

```bash
curl -N http://127.0.0.1:8081/invocations \
  -H 'Content-Type: application/json' \
  --data '{"stream":true,"prompt":"Which companies drove the index this month?"}'
```

`"stream": true` shows each step as it happens. Without it you get one JSON reply at the end.

## Call it on AWS

```bash
export TUG_RUNTIME_ARN="$(aws cloudformation describe-stacks \
  --region eu-north-1 --stack-name StreamLines-Services \
  --query 'Stacks[0].Outputs[?OutputKey==`TugRuntimeArn`].OutputValue' --output text)"

aws bedrock-agentcore invoke-agent-runtime \
  --region eu-north-1 \
  --agent-runtime-arn "$TUG_RUNTIME_ARN" \
  --content-type application/json \
  --cli-binary-format raw-in-base64-out \
  --cli-read-timeout 610 \
  --payload '{"model":"nova","prompt":"Which companies drove the index this month?"}' \
  tug-response.json && cat tug-response.json
```

`model` is optional. The choices are in [tug-stack.ts](../infra/lib/services/tug-stack.ts).

## Call it through Brook

Start [Brook](../brook/README.md), which calls the Tug on AWS and streams the steps:

```bash
TOKEN="$(cat "${XDG_CONFIG_HOME:-$HOME/.config}/brook/dev-auth/access-token")"

curl -N http://127.0.0.1:8080/v1/market-data/chat \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"stream":true,"prompt":"Which companies drove the index this month?"}'
```

## The schema decides

What the LLM knows about the tables comes from [protocol/json-schema](../protocol/json-schema). To change it, edit the descriptions there. Example queries are in `src/tug/model_context/recipes.py`.

Tug refuses to answer if a table in Athena does not match the schema. Then publish it again with the service in its `athena.owner`, such as [Floorist](../floorist/README.md).

## Check

```bash
ruff check . && ruff format --check . && mypy && python -m unittest discover -s tests
```

This asks the real models questions with known answers, and costs money. It needs Tug deployed.

```bash
python -m evaluation --models nova ergo --repeat 3
```
