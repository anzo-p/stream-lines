# Bridge

The web page for [Brook](../brook/README.md): ask Tug about market data, or chat with a model, and watch the answers stream in.

## Run

Use Node 24 or later.

```bash
npm install
npm run dev
```

Open http://localhost:5173. The page talks to the deployed Brook at `https://brook.anzop.net`, or to `BROOK_URL` if you set it. Paste a token from `python3 ../brook/scripts/auth.py --domain brook.anzop.net --renew`.

## Check

```bash
npm run lint && npm run check && npm test
```
