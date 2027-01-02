# Tug

<div align="center">
  <img src="docs/tug.png" alt="Tug image" />
</div>

Tug is an AI Agent that **tugs** around an LLM for it to reach and settle into discoveries in the financial data of stream-lines.

It runs on AWS Bedrock AgentCore. The LLM queries our Athena tables, may analyze the results in a Python sandbox, and answers.

## Run locally

Use Python 3.10 or later, and log in to AWS.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

export AWS_REGION=eu-north-1 AWS_DEFAULT_REGION=eu-north-1
export TUG_ATHENA_WORKGROUP=athenaWorkGroup
# optional, for the Python sandbox
export TUG_CODE_INTERPRETER_ID="$(aws bedrock-agentcore-control list-code-interpreters \
  --query 'codeInterpreterSummaries[?name==`tug_equity_research_python`].codeInterpreterId' --output text)"
# optional, for the users' preferences
export TUG_PREFERENCES_MEMORY_ID="$(aws bedrock-agentcore-control list-memories \
  --query 'memories[?starts_with(id, `equity_research_preferences-`)].id' --output text)"

flask --app tug.app run --port 8081
```

```bash
curl -N http://127.0.0.1:8081/invocations \
  -H 'Content-Type: application/json' \
  --data '{"prompt":"Which companies drove the index this month?"}'
```

Tug answers with events as it works: updates on each step, then the answer. With an `actorId`, which Brook makes for each user, Tug uses the preferences that AgentCore Memory has noted of the user, and keeps the question and the answer for it to note more. If it is sent `{"draft": "..."}` instead, then it suggests better wordings of the question as plain JSON. `{"stop": "<questionId>"}` stops the work on the answer to a question that came with that `questionId`, at its next step. The call is described in [equity-research-agent-api.v1.json](../protocol/conversations/equity-research-agent-api.v1.json), and the events in [reply-stream.v1.schema.json](../protocol/conversations/reply-stream.v1.schema.json).

## Call it on AWS

```bash
export TUG_RUNTIME_ARN="$(aws cloudformation describe-stacks \
  --region eu-north-1 --stack-name StreamLines-Experience \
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

`model` is optional. The choices and the default are in [settings.json](../protocol/conversations/settings.json), which Bridge, Brook, Tug and infra all read.

## Call it through Brook

Start [Brook](../brook/README.md), which calls the Tug on AWS and streams the steps:

```bash
TOKEN="$(cat "${XDG_CONFIG_HOME:-$HOME/.config}/brook/dev-auth/access-token")"

curl -N http://127.0.0.1:8080/v1/equity-research \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"prompt":"Which companies drove the index this month?"}'
```

## The schema decides

What the LLM knows about the tables comes from [protocol/datasets](../protocol/datasets). To change it, edit the descriptions there, and [review them](../protocol/readme.md#review-the-descriptions). Example queries are in `src/tug/model_context/recipes.py`.

Tug refuses to answer if a table in Athena does not match the schema. Then publish it again with the service in its `athena.owner`, such as [Floorist](../floorist/README.md).

## Live settings

Tug reads these from an SSM parameter once a minute, so they change without a deploy. [Infra's readme](../infra/readme.md#change-tugs-live-settings) shows how to set them.

`maxModelTurns`, `maxPythonSessions` and `maxQueryAttempts` limit each answer. Without them, Tug takes `TUG_MAX_MODEL_TURNS`, `TUG_MAX_PYTHON_SESSIONS` and `TUG_MAX_QUERY_ATTEMPTS` from its environment, or 20, 5 and 10.

`guidance` is `guided` or `exploratory`. Guided names the calculated measures, the notes on market indicators in [protocol/datasets](../protocol/datasets/market-indicators.json) and the examples that pick an indicator. Exploratory names only the building blocks among the measures and leaves the choice of indicators to the model. A question's own `guidance`, which Bridge sends from its toggle, comes first. Without one, Tug takes this setting, then `TUG_GUIDANCE`, then `guided`; a new value applies from the next question. Each reply starts with a `guidance` event that names the mode it used, and the log says it too.

Deleting the parameter brings back the defaults. A value Tug can't read keeps the last good settings, with a warning in the log.

## Check

```bash
ruff check . && ruff format --check . && mypy && python -m unittest discover -s tests
```

## Model evaluation

See [evaluation](evaluation/readme.md) for feeding Tug questions with known answers to grade the real models. This operation costs money.

## Conversation starters

Bridge's starters are filled by an LLM: see [starters](starters/readme.md).
