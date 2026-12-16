# Brook

<div align="center">
  <img src="docs/brook.png" alt="Brook image" />
</div>

Brook is a gateway to LLMs. It **brokers** prompts to them and **streams** back their responses. One such is [Tug](../tug/readme.md), our market data agent.

## Run

Use Rust 1.100 or later, and log in to AWS.

```bash
python3 scripts/auth.py --renew   # local key, and an access token for one day
AUTH="${XDG_CONFIG_HOME:-$HOME/.config}/brook/dev-auth"

export AWS_REGION=eu-north-1
export BROOK_MODEL_ID=amazon.nova-lite-v1:0   # for /v1/chat
export BROOK_JWT_PUBLIC_KEY_FILE="$AUTH/public-key.pem"
export BROOK_JWT_ISSUER=https://brook.local
export BROOK_JWT_AUDIENCE=https://brook.local/api
export BROOK_JWT_CLIENT_ID=brook-local
export TUG_RUNTIME_ARN="$(aws cloudformation describe-stacks \
  --stack-name StreamLines-Services \
  --query 'Stacks[0].Outputs[?OutputKey==`TugRuntimeArn`].OutputValue' \
  --output text)"

cargo run --locked
```

## Ask

In another terminal:

```bash
TOKEN="$(cat "${XDG_CONFIG_HOME:-$HOME/.config}/brook/dev-auth/access-token")"

curl -N http://127.0.0.1:8080/v1/chat \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"What is a stock index?"}]}'
```

This one assumes that [Tug](../tug/readme.md) is deployed:

```bash
curl -N http://127.0.0.1:8080/v1/market-data/chat \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"stream":true,"prompt":"Which companies drove the index this month?"}'
```

| Path | Body | Streams |
|---|---|---|
| `/v1/chat` | `messages`, each with `role` and `content` | `delta` events, then `done` or `error` |
| `/v1/market-data/chat` | `prompt`, optional `model` such as `nova` | `progress` events, then `answer` or `error` |

The longest prompt, chat question and chat are in [conversation.json](../protocol/json-schema/conversation.json), which Bridge, Brook and Tug all read. Bridge leaves out a chat's oldest turns to fit.

`"stream": false` gives one JSON reply instead. That is the default for market data, while `/v1/chat` streams by default.

## Ask the deployed Brook

[Deploy it](../infra/readme.md#deploy-brook) first. Its tokens last an hour:

```bash
python3 scripts/auth.py --domain brook.example.com --renew
TOKEN="$(cat "${XDG_CONFIG_HOME:-$HOME/.config}/brook/brook.example.com/access-token")"

curl -N https://brook.example.com/v1/market-data/chat \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"stream":true,"prompt":"Which companies drove the index this month?"}'
```

Use `"stream": true`. CloudFront drops a reply that takes over 60 seconds unless it is streamed. While Services is down, market data replies 503 `tug_offline`.

## Check

```bash
cargo fmt --check && cargo clippy --locked --all-targets && cargo test --locked
```
