# Bridge

The web page for [Brook](../brook/README.md): ask the equity research agent, or a language model, and watch the answers stream in.

## Run

Use Node 24 or later.

```bash
npm install
npm run dev
```

Open http://localhost:5173, and sign in with an invited email: see [Infra](../infra/readme.md#let-someone-in). Cognito emails you a code each time.

The page talks to the deployed Bridge at `https://bridge.anzop.net`, for Brook, signing in and `config.json`, or to `BRIDGE_URL` if you set it. `BROOK_URL` sends only Brook's calls elsewhere, such as to a local Brook.

## Deploy

Deploying StreamLines-Experience uploads `build/`: see [Infra](../infra/readme.md#2-deploying-experience).

## Starters

The starters on the first page come from [protocol/conversations/starters.json](../protocol/conversations/starters.json). To change them, see [Tug's starters](../tug/starters/readme.md).

## The conversations API

The types of what Bridge and Brook send each other are generated from [protocol/conversations/conversations-api.v1.json](../protocol/conversations/conversations-api.v1.json). After a change there, run `npm run api-types`.

## Check

```bash
npm run lint && npm run check && npm test
```
