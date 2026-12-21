# Stream Lines

An AI equity research agent for some 200 of the largest S&P 500 companies, and the data platform behind it. It collects market data from live streams and REST APIs, analyses it with Flink, trains models on it with SageMaker, and publishes it to Athena for the agent to query. Polyglot by choice, AWS infrastructure included.

**Try it** at [bridge.anzop.net](https://bridge.anzop.net). Access is by invitation.

## Agentic AI on your own data

The market data stands in for any company's own data. The same pattern lets an AI agent work on it safely:

1. **The data is exported for the agent.** [Floorist](floorist/README.md) and [Beacons](beacons/README.md) write it as Parquet on S3 and publish it as Glue tables, which the agent queries with Athena.
2. **The tables are described for an LLM.** Each table and column has a description in [protocol/datasets](protocol/datasets), written for the model to read: what a row means, the units, how to join the tables, their pitfalls, and how to calculate the measures that no column holds. The agent gets them in its prompt.
3. **A chat client**, [Bridge](bridge/README.md), signs the user in and sends the question.
4. **A gateway**, [Brook](brook/README.md), checks who is asking, passes the question on and streams back the progress and the answer. It also keeps the user's conversations.
5. **The agent**, [Tug](tug/readme.md), runs in Bedrock AgentCore, an environment that AWS manages, with each user in a session of their own. It queries the data in Athena, analyses the results in a sandboxed Python runtime, and answers.

The agent sees only the data that is published to it. Every prompt is screened for injection before a model sees it, and every query is checked to be read-only before it runs. The model is a setting, and the agent is evaluated with questions that have known answers.

## Also an exercise in

- **Time-series databases**: InfluxDB for the prices, the index and the training data, and Parquet on S3, partitioned by time and queried with Athena.
- **Streaming pipelines**: the live market feed through Kinesis into Flink.
- **Low-latency and real-time applications**: a Rust websocket client for the live feed, and answers streamed to the browser as they come.
- **Authentication and authorization**: sign-in with emailed codes and by invitation only, tokens screened at the edge and verified in the gateway, and each user reaching only their own conversations.
- **Schema-driven design**: the data and the APIs are defined once, in [Protocol](protocol/readme.md). Rust, TypeScript and Python test against the same files, and the agent refuses to answer when the tables disagree with them.
- **Infrastructure as code**: every AWS resource in CDK, and CI that uploads a new image for each commit without stored keys.
- **Serverless deployments**: CloudFront, Lambda, AgentCore, DynamoDB, Glue and Athena serve the users, with no servers to manage.
- **Frugal cloud use**: Services run on ARM and mostly on Fargate Spot, behind a NAT instance instead of a NAT gateway. Serverless whenever possible which is a cost-effective choice when trying out elaborate setups. The agent's queries are held to date partitions so that Athena scans less, and the models' prompts are cached. Etc.
- **Machine learning**: XGBoost models trained on SageMaker, from the time series.
- **Defence in depth**: firewall rate limits, the prompt screening, the read-only query check and the sandbox, each a layer of its own.

```mermaid
%%{init: {"flowchart": {"htmlLabels": false}} }%%
flowchart LR
  %% data sources
  alpacaWebSocket[/"Alpaca WebSocket"/]
  alpacaRestApi[/"Alpaca Rest API"/]
  fredRestApi[/"Fred Rest API"/]
  alphaVantageRestApi[/"Alpha Vantage Rest API"/]

  kinesis[AWS Kinesis]

  %% persistence
  influxDb[(InfluxDB)]
  athena[(AWS Athena)]

  %% AI
  sagemaker["AWS SageMaker"]
  
  %% services
  ingest("`**Ingest**
  Rust
  tokio, tungstenite`")

  gather("`**Gather**
  Kotlin
  Spring Boot`")

  ripples("`**Ripples**
  Scala
  Apache Flink`")

  currents("`**Currents**
  Scala
  Apache Flink`")

  beacons("`**Beacons**
  Python
  Parquet, AWS Glue`")

  narwhal("`**Narwhal**
  Python
  Numpy, XGBoost`")

  floorist("`**Floorist**
  Rust
  Parquet, AWS Glue`")

  tug("`**Tug**
  Python
  Flask`")

  pythonRuntime("`**Isolated runtime**
  Python
  NumPy, Polars`")

  cognito["AWS Cognito"]

  brook("`**Brook**
  Rust`")

  bridge("`**Bridge**
  TypeScript
  Svelte`")

  subgraph "Data Sources"
    alpacaWebSocket
    alpacaRestApi
    fredRestApi
    alphaVantageRestApi
  end

  alpacaWebSocket --> ingest
  ingest --> kinesis
  kinesis --> ripples
  ripples --> influxDb

  alpacaRestApi --> gather
  fredRestApi --> gather
  gather --> influxDb
  influxDb <--> currents

  alphaVantageRestApi --> beacons

  subgraph "Analytics"
    ripples
    currents
  end
  
  subgraph ml["Machine Learning"]
    direction TB
    narwhal --AWS EventBridge--> sagemaker
  end
  influxDb <--> ml

  cognito --> webEdge
  subgraph webEdge["AWS CloudFront"]
    direction TB
    bridge --> brook
  end

  subgraph bedrock["AWS Bedrock AgentCore"]
    direction TB
    tug --> athena
    tug --> pythonRuntime
  end
  influxDb --> floorist
  floorist --> bedrock
  beacons --> bedrock
  bedrock <--> webEdge
```

## Services

| Service | In | Does |
|---|---|---|
| [Ingest](ingest/readme.md) | Rust | Streams real-time trades and quotes from Alpaca onto Kinesis |
| [Ripples](ripples/readme.md) | Scala, Flink | Computes microstructure measures from that stream, into InfluxDB |
| [Gather](gather/readme.md) | Kotlin, Spring Boot | Fetches 30-minute price bars since 2016 and the VIX, and calculates an index that loosely follows the S&P 500 |
| [Currents](currents) | Scala, Flink | Finds trends in what Gather stores |
| [Narwhal](narwhal/readme.md) | Python, XGBoost | Predicts how deep the index will fall, with models trained on SageMaker |
| [Beacons](beacons/README.md) | Python | Fetches the companies' income statements, balance sheets and cash flows, as Athena tables |
| [Floorist](floorist/README.md) | Rust | Exports the prices from InfluxDB to Parquet, as Athena tables |
| [Tug](tug/readme.md) | Python, Flask | The equity research agent on Bedrock AgentCore: it queries Athena, analyses in a Python sandbox, and answers |
| [Brook](brook/README.md) | Rust | The gateway for the web page: it streams the answers and keeps the conversations |
| [Bridge](bridge/README.md) | TypeScript, Svelte | The web page: ask, and watch the answers stream in |

Shared by them: [Infra](infra/readme.md), the AWS CDK stacks; [Protocol](protocol/readme.md), what the services agree on; [InfluxDB](influxdb/readme.md).

## Questions

**What can I ask?** About prices, trading and the index, the companies' financials, or both together. For example:
- Which companies drove the index this month?
- How did Microsoft's free cash flow margin compare with Alphabet's over the last three fiscal years?
- Which five companies with positive free cash flow last fiscal year fell the most this week?

**Which models answer?** Amazon Ergo by default, or Nova 2 Lite, on Bedrock. The models in use are listed in [settings.json](protocol/conversations/settings.json).

**Can I trust the answers?** Check them. AI can make mistakes, and the data can have errors. The agent answers from SQL queries on the published data, and it is evaluated with questions that have known answers: see [Tug](tug/readme.md#check).

**How do I run it?** The service readmes tell how to run each one locally, and [Infra](infra/readme.md#deploy) how to deploy it all to AWS.

**What does it cost to run?** [Infra](infra/readme.md#stacks) lists what each stack costs while idle. The backend pipeline can be torn down between runs, while the data, the agent and the page stay up.

**Why so many languages?** By choice: each part is written in a language that suits it. What they must agree on is defined once, in [Protocol](protocol/readme.md), and the services test themselves against it.
