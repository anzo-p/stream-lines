## Stream Lines

Collects market data from live streams and REST APIs, computes analytics on it with Flink, trains models on it with SageMaker, and exports it to Parquet so that an agent on Bedrock AgentCore can answer questions about it. AWS infra included. Polyglot by choice.

```mermaid
%%{init: {"flowchart": {"htmlLabels": false}} }%%
flowchart LR
  %% data sources
  alpacaWebSocket[/"Alpaca WebSocket"/]
  alpacaRestApi[/"Alpaca Rest API"/]
  alphaVantageRestApi[/"Alpha Vantage Rest API"/]
  fredRestApi[/"Fred Rest API"/]

  kinesis[AWS Kinesis]

  %% persistence
  influxDb[(InfluxDB)]
  athena[(AWS Athena)]

  %% AI
  sagemaker["AWS SageMaker"]
  
  %% services
  ingest("`**Ingest**
  Rust`")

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
  Python`")

  brook("`**Brook**
  Rust`")

  subgraph "data sources"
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

  subgraph "analytics"
    ripples
    currents
  end
  
  subgraph ml["Machine Learning"]
    direction TB
    narwhal --AWS EventBridge--> sagemaker
  end
  influxDb <--> ml

  subgraph bedrock["AWS Bedrock AgentCore"]
    direction TB
    athena --> tug
  end
  influxDb --> floorist
  floorist --> bedrock
  beacons --> bedrock
  bedrock <--> brook
  brook <--> frontend
```

### Ingest

Consumes a websocket from an external provider. In this case market data feed from [Alpaca](https://alpaca.markets/data). This data is cached internally onto Kinesis from where it can be processed by data stream processing jobs.

### Gather

Consumes rest api from an external provider. Currently bar data for historical transactions from Alpaca.

### Ripples

Compute any interesting values ot of the data stream provided by Ingest. These could quickly and easily become many DataStreams and even Flink Apps that feed input to each others to do further, deeper computations.

Ripples writes its results to InfluxDB.

### Currents

Compute analytical results out of data provided by Gather.

### Beacons

Becons would compute analytical results from company financials themselves and also from interesting relationships between fundamentals and stock price development.

### Narwhal

Narwhal commposes learning data for AWS Sagemaker to calculate a model using XGBoost and then uses that model to run predictions.
