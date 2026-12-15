export type InfluxSettings = {
  historicalBucket: string;
  org: string;
  port: number;
  realtimeBucket: string;
  trainingDataBucket: string;
  url: string;
};

export type InfraCoreSettings = {
  bastionAmiId: string;
  bastionKeyPairName: string;
  influx: InfluxSettings;
  influxAmiId: string;
  influxDataVolumeId: string;
  influxInitMode: string;
  influxInitPassword: string;
  influxInitRetention: string;
  influxInitUsername: string;
  influxKeyPairName: string;
  privateNamespace: string;
};

export type ServicesSettings = {
  appBucketName: string;
  currentsFlinkBucketName: string;
  currentsInfluxSourceMeasurement: string;
  gatherDynamoDbTableName: string;
  gatherServerPort: number;
  gatherSpringProfile: string;
  influx: InfluxSettings;
  ingestMaxTickerCount: string;
  ingestMaxWebsocketReadsPerSec: string;
  ingestTickersOverride: string;
  ingestTopTickersApi: string;
  kinesisMarketDataUpstreamName: string;
  narwhalModelsLatestPath: string;
  narwhalModelsRunsPath: string;
  narwhalTrainingDataPath: string;
  parquetPath: string;
  ripplesFlinkBucketName: string;
  sagemakerXgboostImage: string;
  tug: TugSettings;
};

export type TugSettings = {
  maxModelTurns: string;
  maxQueryAttempts: string;
  promptInjectionThreshold: string;
};

export type Settings = {
  account: string;
  infraCore: InfraCoreSettings;
  region: string;
  services: ServicesSettings;
};

class EnvironmentReader {
  private readonly problems: string[] = [];

  constructor(private readonly environment: NodeJS.ProcessEnv) {}

  required(name: string): string {
    const value = this.environment[name];
    if (value === undefined || value.trim() === '') {
      this.problems.push(`${name} is missing`);
      return '';
    }
    return value;
  }

  withDefault(name: string, defaultValue: string): string {
    return this.environment[name] ?? defaultValue;
  }

  port(name: string): number {
    const value = this.required(name);
    const port = Number(value);
    if (value !== '' && !(Number.isInteger(port) && port > 0 && port < 65536)) {
      this.problems.push(`${name} must be a port number, not ${value}`);
    }
    return port;
  }

  failOnProblems(): void {
    if (this.problems.length > 0) {
      throw new Error(`Fix these in infra/.env:\n  ${this.problems.join('\n  ')}`);
    }
  }
}

export function readSettings(environment: NodeJS.ProcessEnv = process.env): Settings {
  const read = new EnvironmentReader(environment);

  const influx: InfluxSettings = {
    historicalBucket: read.required('INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL'),
    org: read.required('INFLUXDB_INIT_ORG'),
    port: read.port('INFLUXDB_SERVER_PORT'),
    realtimeBucket: read.required('INFLUXDB_BUCKET_MARKET_DATA_REALTIME'),
    trainingDataBucket: read.required('INFLUXDB_BUCKET_TRAINING_DATA'),
    url: read.required('INFLUXDB_URL')
  };

  const settings: Settings = {
    account: read.required('AWS_ACCOUNT_ID'),
    infraCore: {
      bastionAmiId: read.required('AMI_BASTION'),
      bastionKeyPairName: read.required('KEY_NAME_BASTION'),
      influx,
      influxAmiId: read.required('AMI_INFLUXDB'),
      influxDataVolumeId: read.required('INFLUXDB_FILE_SYSTEM_ID'),
      influxInitMode: read.required('INFLUXDB_INIT_MODE'),
      influxInitPassword: read.required('INFLUXDB_INIT_PASSWORD'),
      influxInitRetention: read.required('INFLUXDB_INIT_RETENTION'),
      influxInitUsername: read.required('INFLUXDB_INIT_USERNAME'),
      influxKeyPairName: read.required('KEY_NAME_INFLUXDB'),
      privateNamespace: read.required('PRIVATE_NAMESPACE')
    },
    region: read.required('AWS_REGION'),
    services: {
      appBucketName: read.required('S3_APP_BUCKET'),
      currentsFlinkBucketName: read.required('S3_CURRENTS_BUCKET'),
      currentsInfluxSourceMeasurement: read.required('CURRENTS_INFLUXDB_SOURCE_MEASURE'),
      gatherDynamoDbTableName: read.required('GATHER_DYNAMODB_TABLE_NAME'),
      gatherServerPort: read.port('GATHER_SERVER_PORT'),
      gatherSpringProfile: read.required('GATHER_SPRING_PROFILES_ACTIVE'),
      influx,
      ingestMaxTickerCount: read.required('INGEST_MAX_TICKER_COUNT'),
      ingestMaxWebsocketReadsPerSec: read.required('INGEST_MAX_WS_READS_PER_SEC'),
      ingestTickersOverride: read.withDefault('INGEST_TICKERS_OVERRIDE', ''),
      ingestTopTickersApi: read.required('INGEST_TOP_TICKERS_API'),
      kinesisMarketDataUpstreamName: read.required('KINESIS_MARKET_DATA_UPSTREAM'),
      narwhalModelsLatestPath: read.required('NARWHAL_MODELS_LATEST_PATH'),
      narwhalModelsRunsPath: read.required('NARWHAL_MODELS_RUNS_PATH'),
      narwhalTrainingDataPath: read.required('NARWHAL_TRAINING_DATA_PATH'),
      parquetPath: read.withDefault('PARQUET_PATH', 'parquet'),
      ripplesFlinkBucketName: read.required('S3_RIPPLES_BUCKET'),
      sagemakerXgboostImage: read.required('SAGEMAKER_XGBOOST_IMAGE'),
      tug: {
        maxModelTurns: read.withDefault('TUG_MAX_MODEL_TURNS', '20'),
        maxQueryAttempts: read.withDefault('TUG_MAX_QUERY_ATTEMPTS', '12'),
        promptInjectionThreshold: read.withDefault('TUG_PROMPT_INJECTION_THRESHOLD', '0.6')
      }
    }
  };

  read.failOnProblems();
  return settings;
}
