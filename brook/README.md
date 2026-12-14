# Brook

<div align="center">
  <img src="docs/brook.png" alt="Brook image" />
</div>

Brook is a gateway to LLM's: **brokers** prompts to them and **streams** back their responses. One such is [Tug](../tug/readme.md), our market insights AWS Bedrock AgentCore Agent.

Use Rust 1.100 or later.

## Run locally

Launch service
```sh
python3 scripts/dev-auth.py
export AWS_REGION=eu-north-1
export BROOK_JWT_PUBLIC_KEY_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/brook/dev-auth/public-key.pem"
export BROOK_JWT_ISSUER=https://brook.local
export BROOK_JWT_AUDIENCE=https://brook.local/api
export BROOK_JWT_CLIENT_ID=brook-local
export BROOK_MODEL_ID=amazon.nova-lite-v1:0

BROOK_TUG_RUNTIME_ARN=$(aws cloudformation describe-stacks \
  --stack-name StreamLines-Services \
  --region eu-north-1 \
  --query 'Stacks[0].Outputs[?OutputKey==`TugRuntimeArn`].OutputValue | [0]' \
    --output text) &&
  export BROOK_TUG_RUNTIME_ARN

cargo run --locked
```

Send prompts

```sh
export BROOK_AUTH_TOKEN="$(cat "${XDG_CONFIG_HOME:-$HOME/.config}/brook/dev-auth/access-token")"

curl --include http://127.0.0.1:8080/v1/market-data/chat \
  -H "Authorization: Bearer $BROOK_AUTH_TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"prompt":"How many 30-minute bars are published, and what dates do they cover?"}'
```

Add `"stream": true` to see what Tug is doing while it works. `-N` makes curl print each update right away.

```sh
curl -N http://127.0.0.1:8080/v1/market-data/chat \
  -H "Authorization: Bearer $BROOK_AUTH_TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"stream":true,"prompt":"On the ten worst days of the index this year, did most companies fall?"}'
```

The reply is a stream of `progress` events, then one `answer` or `error` event.
