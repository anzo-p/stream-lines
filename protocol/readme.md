# Protocol

What more than one service must agree on: the shape of the data, shared settings and the values that control them. They are defined here once, instead of in any one service, and each service reads them from here.

| Path | Holds | Read by |
|---|---|---|
| `conversations/` | What Bridge, Brook and Tug send each other, their shared settings, and the starters | Bridge, Brook, Infra, Tug |
| `datasets/` | The datasets in InfluxDB and Athena | Beacons, Currents, Floorist, Gather, Infra, Narwhal, Tug |
| `market-feed/` | The real-time trades and quotes, as Protobuf | Ingest, Ripples |
| `companies.yaml` | The companies to follow | Beacons, Gather, Tug |

A change here can affect every service that reads it, so their CI runs when it changes. CI watches whole folders, so put a new file in the folder of the services that read it.

## Formal descriptions

Tug's LLM reads the descriptions in `datasets/`. Each can also have a formal version for the LLM: a `formal` object beside the human text, with the same field names, such as `"formal": {"description": "…"}` in a schema property or `"formal": {"grain": "…"}` in a dataset. [Tug's live settings](../tug/readme.md#live-settings) choose which the LLM reads. Glue keeps the human text. In Tug, `python -m descriptions formal` prints them as the LLM reads them, with the size of each style.

- Meanings in short plain words, split by `;`, without filler.
- Names exactly as in the data.
- Conditions and arithmetic in Athena SQL, such as `fiscal_period_type = 'annual'`.
- Words rather than symbols: they cost as many tokens, and every model reads them. Inside SQL, SQL's own operators, such as `<=`.
- Always the unit, the sign and what null means.
- Every rule that changes the SQL or the reading of a result stays. An example stays when it shows a trap.
- A text that is already short and exact needs no formal version: the human one serves both.
- Change the human and the formal text together.

To review them, give this prompt to an agent that can read this repository, such as Claude Code at max effort:

```text
Review the texts that Tug's LLM reads about the data, and their formal versions.

1. In tug/, print them as the LLM reads them: `PYTHONPATH=src .venv/bin/python -m descriptions human`, then `formal`. Only those texts reach the LLM. Their sources are in protocol/datasets.
2. Keep to the notation rules in protocol/readme.md, under "Formal descriptions".
3. Check every formal text: the same facts as its human text, no more and no fewer; the rules kept; valid Athena engine 3 SQL whose names exist. Tug turns property names, such as marketTimestamp, into column names.
4. Find texts whose conditions, fallbacks or arithmetic SQL would make exact, and formal texts that could be more exact or use fewer tokens, or that no longer earn their place.
5. Find texts that contradict each other, also against Tug's own texts in tug/src/tug/model_context/ (instructions.py, tools.py and recipes.py) and in tug/src/tug/question_helper.py.
6. Find human texts that leave a rule open, such as a sign, a table or a date boundary, and claims that the data may not bear out, such as "always null so far".
7. Count tokens, not characters, such as with tiktoken's o200k_base.
8. Ask before anything that costs money: an Athena query, which also writes its result to S3, or a model run.

Report a numbered list: the file and field, the current texts, the proposed human and formal texts, and why. Change nothing until I approve.
```

## Words

- **Equity research data**: what the system gathers to judge whether a stock's price is attractive. Its parts are **market data** (prices and trades), **fundamentals** (the companies' statements) and **macro data** (coming later).
- **Equity research agent**: Tug. It answers questions from the equity research data. Its mode in Bridge is `equity-research`.
- **Language model**: a model on Bedrock that Brook asks directly, without the data. Its mode in Bridge is `language-model`.
