# Brook

<div align="center">
  <img src="docs/brook.png" alt="Brook image" />
</div>

Brook is a gateway to LLMs. It **brokers** prompts to them and **streams** back their responses. One such is [Tug](../tug/readme.md), our equity research agent.

## Run

Use Rust 1.100 or later, and log in to AWS.

```bash
python3 scripts/auth.py --renew   # local key, and an access token for one day
AUTH="${XDG_CONFIG_HOME:-$HOME/.config}/brook/dev-auth"

export AWS_REGION=eu-north-1
export BROOK_JWT_PUBLIC_KEY_FILE="$AUTH/public-key.pem"
export BROOK_JWT_ISSUER=https://brook.local
export BROOK_JWT_CLIENT_ID=brook-local
export BROOK_JWT_SCOPE=brook/conversations
export BROOK_JWT_REQUEST_HEADER=authorization
export TUG_RUNTIME_ARN="$(aws cloudformation describe-stacks \
  --stack-name StreamLines-Experience \
  --query 'Stacks[0].Outputs[?OutputKey==`TugRuntimeArn`].OutputValue' \
  --output text)"

cargo run --locked
```

## Ask

In another terminal:

```bash
TOKEN="$(cat "${XDG_CONFIG_HOME:-$HOME/.config}/brook/dev-auth/access-token")"

curl -N http://127.0.0.1:8080/v1/language-model \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"What is a stock index?"}]}'
```

This one assumes that [Tug](../tug/readme.md) is deployed:

```bash
curl -N http://127.0.0.1:8080/v1/equity-research \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"prompt":"Which companies drove the index this month?"}'
```

| Path | Body | Streams |
|---|---|---|
| `/v1/equity-research` | `prompt`, optional `model` such as `nova` | `progress` and `delta` events, then `done` or `error` |
| `/v1/equity-research/suggestions` | `draft` | Not a stream: JSON with up to three better wordings, and a note on what the data can't answer |
| `/v1/equity-research/stop` | `questionId` | Not a stream: 204. Tug stops its work on the answer at its next step |
| `/v1/language-model` | `messages`, each with `role` and `content` | `delta` events, then `done` or `error` |
| `/v1/titles` | `question` | Not a stream: JSON with a title of a few words, from the language model |

The equity research agent notes each user's preferences from their questions, and uses them in later answers. `DELETE /v1/equity-research/preferences` forgets them, when `BROOK_PREFERENCES_MEMORY_ID` names the AgentCore memory that keeps them.

Users' conversations are saved in DynamoDB, when `BROOK_CONVERSATIONS_TABLE` names the table. Each user reaches only their own, and they expire 90 days after the last save.

| Call | Does |
|---|---|
| `GET /v1/conversations` | Lists them, newest first |
| `GET /v1/conversations/<id>` | Reads one |
| `PUT /v1/conversations/<id>` | Saves one. 409 `conversation_outdated` if it has changed since you read it |
| `DELETE /v1/conversations/<id>` | Deletes one |

With `answerIds` in the body of a question, Brook adds the answer to a saved conversation before it sends `done`, even if the caller has left. In equity research, Brook also records the question and the answer, if the turns it sent Tug are the saved answers before them, as Brook recorded them. A save keeps recorded messages as Brook recorded them.

A user can share a finished answer of equity research, with its question and the questions and answers before this one on the same branch, when `BROOK_SHARED_ANSWERS_TABLE` names a second table and `BROOK_USER_POOL_ID` the Cognito user pool, where Brook looks up the sharer's email. It shares only for a user whose email is verified, and only an answer that Brook recorded, after messages that Brook recorded too. Any signed-in user with the ID can read it, until the sharer stops sharing it, or 90 days after the last share.

| Call | Does |
|---|---|
| `POST /v1/shared-answers` | Shares an answer of a saved conversation. The same answer always gets the same ID |
| `GET /v1/shared-answers/<id>` | Reads one |
| `DELETE /v1/shared-answers/<id>` | Stops sharing one. Only the user who shared it can |
| `POST /v1/shared-answers/<id>/copy` | Keeps one as a conversation of the caller's own, under the same ID |

Every call, with what it takes and returns, is in [conversations-api.v1.json](../protocol/conversations/conversations-api.v1.json), in the OpenAPI format. The tests of Brook, Bridge and the CloudFront guard check them against it.

The language model, the longest prompt and the longest conversation with the language model are in [settings.json](../protocol/conversations/settings.json), which Bridge, Brook and Tug all read. Bridge leaves out a conversation's oldest turns to fit.

Both answer with server-sent events, described in [reply-stream.v1.schema.json](../protocol/conversations/reply-stream.v1.schema.json). Brook calls Tug as [equity-research-agent-api.v1.json](../protocol/conversations/equity-research-agent-api.v1.json) describes.

## Ask the deployed Brook

It takes only the tokens that you get by signing in to [Bridge](../bridge/README.md), so ask through Bridge. Without a key file, Brook checks tokens against the keys that `BROOK_JWT_ISSUER` publishes, as the deployed one does with Cognito's.

CloudFront signs each call to Brook, so a direct call to Brook's function URL gets 403. CloudFront needs the SHA-256 of each body, as hex in `x-amz-content-sha256`, and passes the token on to Brook in `x-viewer-authorization`.

CloudFront drops a reply that takes over 60 seconds unless it is streamed. If Tug is not running, equity research replies 503 `equity_research_offline`.

## Check

```bash
cargo fmt --check && cargo clippy --locked --all-targets && cargo test --locked
```
