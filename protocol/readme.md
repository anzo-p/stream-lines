# Protocol

What more than one service must agree on: the shape of the data, shared settings and the values that control them. They are defined here once, instead of in any one service, and each service reads them from here.

| Path | Holds | Read by |
|---|---|---|
| `conversations/` | What Bridge, Brook and Tug send each other, their shared settings, and the starters | Bridge, Brook, Infra, Tug |
| `datasets/` | The datasets in InfluxDB and Athena | Beacons, Currents, Floorist, Gather, Infra, Narwhal, Tug |
| `market-feed/` | The real-time trades and quotes, as Protobuf | Ingest, Ripples |
| `companies.yaml` | The companies to follow | Beacons, Gather, Tug |

A change here can affect every service that reads it, so their CI runs when it changes. CI watches whole folders, so put a new file in the folder of the services that read it.

## Words

- **Equity research data**: what the system gathers to judge whether a stock's price is attractive. Its parts are **market data** (prices and trades), **fundamentals** (the companies' statements) and **macro data** (coming later).
- **Equity research agent**: Tug. It answers questions from the equity research data. Its mode in Bridge is `equity-research`.
- **Language model**: a model on Bedrock that Brook asks directly, without the data. Its mode in Bridge is `language-model`.
