# Protocol

What more than one service must agree on: the shape of the data, shared settings and the values that control them. They are defined here once, instead of in any one service, and each service reads them from here.

| Path | Holds | Read by |
|---|---|---|
| `conversations/` | What Bridge, Brook and Tug send each other, their shared settings, and the starters | Bridge, Brook, Infra, Tug |
| `datasets/` | The datasets in InfluxDB and Athena | Beacons, Currents, Floorist, Gather, Infra, Narwhal, Tug |
| `market-feed/` | The real-time trades and quotes, as Protobuf | Ingest, Ripples |
| `companies.yaml` | The companies to follow | Beacons, Gather, Tug |

A change here can affect every service that reads it, so their CI runs when it changes. CI watches whole folders, so put a new file in the folder of the services that read it.

## Review the descriptions

Tug's LLM reads the descriptions in `datasets/`. To review them, give this prompt to an agent that can read this repository, such as Claude Code at max effort:

```text
Review the texts that Tug's LLM reads about the data, in protocol/datasets.

1. Find texts that contradict each other, also against Tug's own texts in tug/src/tug/model_context/ (instructions.py, tools.py and recipes.py) and in tug/src/tug/question_helper.py.
2. Find texts that leave a rule open, such as a sign, a table or a date boundary, and claims that the data may not bear out, such as "always null so far".
3. Ask before anything that costs money: an Athena query, which also writes its result to S3, or a model run.

Report a numbered list: the file and field, the current text, the proposed text, and why. Change nothing until I approve.
```

## Words

- **Equity research data**: what the system gathers to judge whether a stock's price is attractive. Its parts are **market data** (prices and trades), **fundamentals** (the companies' statements) and **macro data** (interest rates, yield spreads and the VIX).
- **Equity research agent**: Tug. It answers questions from the equity research data. Its mode in Bridge is `equity-research`.
- **Language model**: a model on Bedrock that Brook asks directly, without the data. Its mode in Bridge is `language-model`.
