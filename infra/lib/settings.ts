import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

export type BrookSettings = {
  /** Bridge's page, which reaches Brook at its own address. */
  bridgeDomainName: string;
  domainName: string;
  hostedZoneName: string;
  jwtPublicKey: string;
  modelId: string;
};

export type BudgetSettings = {
  alertEmail: string;
  alertsUsd: number[];
};

export type InfluxSettings = {
  historicalBucket: string;
  org: string;
  port: number;
  realtimeBucket: string;
  trainingDataBucket: string;
  url: string;
};

export type InfraCoreSettings = {
  influx: InfluxSettings;
  influxDataVolumeId: string;
  influxInitMode: string;
  influxInitRetention: string;
  influxInitUsername: string;
  influxKeyPairName: string;
  privateNamespace: string;
};

export type ParthenonSettings = {
  appBucketName: string;
  parquetPath: string;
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
  ripplesFlinkBucketName: string;
  tug: TugSettings;
};

export type TugSettings = {
  maxModelTurns: string;
  maxPythonSessions: string;
  maxQueryAttempts: string;
  promptInjectionThreshold: string;
};

export type Settings = {
  account: string;
  brook: BrookSettings;
  budget: BudgetSettings;
  infraCore: InfraCoreSettings;
  parthenon: ParthenonSettings;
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

  /** An email address, or '' when the variable is not set. */
  optionalEmail(name: string): string {
    const value = this.withDefault(name, '').trim();
    if (value !== '' && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(value)) {
      this.problems.push(`${name} must be an email address`);
    }
    return value;
  }

  /** The text of the file that the variable names, or of the default file. */
  fileText(name: string, defaultPath: string, hint: string): string {
    const filePath = this.withDefault(name, defaultPath);
    try {
      return fs.readFileSync(filePath, 'utf8');
    } catch {
      this.problems.push(`${name}: cannot read ${filePath}. ${hint}`);
      return '';
    }
  }

  /** Comma-separated positive amounts, in increasing order. */
  amounts(name: string, defaultValue: string): number[] {
    const value = this.withDefault(name, defaultValue);
    const amounts = value.split(',').map((amount) => Number(amount.trim()));
    const increasing = amounts.every((amount, i) => amount > 0 && (i === 0 || amount > amounts[i - 1]));
    if (!increasing) {
      this.problems.push(`${name} must be increasing amounts such as 66,100, not ${value}`);
    }
    return amounts;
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

  const brookDomainName = read.required('BROOK_DOMAIN_NAME');
  const hostedZoneName = read.required('BROOK_HOSTED_ZONE_NAME');
  const configHome = environment.XDG_CONFIG_HOME || path.join(os.homedir(), '.config');

  const settings: Settings = {
    account: read.required('AWS_ACCOUNT_ID'),
    brook: {
      bridgeDomainName: read.withDefault('BRIDGE_DOMAIN_NAME', `bridge.${hostedZoneName}`),
      domainName: brookDomainName,
      hostedZoneName,
      jwtPublicKey: brookDomainName
        ? read.fileText(
            'BROOK_JWT_PUBLIC_KEY_FILE',
            path.join(configHome, 'brook', brookDomainName, 'public-key.pem'),
            `Run brook/scripts/auth.py --domain ${brookDomainName}`
          )
        : '',
      modelId: read.withDefault('BROOK_MODEL_ID', 'eu.amazon.nova-2-lite-v1:0')
    },
    budget: {
      alertEmail: read.optionalEmail('BUDGET_ALERT_EMAIL'),
      alertsUsd: read.amounts('BUDGET_ALERTS_USD', '66,100')
    },
    infraCore: {
      influx,
      influxDataVolumeId: read.required('INFLUXDB_FILE_SYSTEM_ID'),
      influxInitMode: read.required('INFLUXDB_INIT_MODE'),
      influxInitRetention: read.required('INFLUXDB_INIT_RETENTION'),
      influxInitUsername: read.required('INFLUXDB_INIT_USERNAME'),
      influxKeyPairName: read.required('KEY_NAME_INFLUXDB'),
      privateNamespace: read.required('PRIVATE_NAMESPACE')
    },
    parthenon: {
      appBucketName: read.required('S3_APP_BUCKET'),
      parquetPath: read.withDefault('PARQUET_PATH', 'parquet')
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
      ripplesFlinkBucketName: read.required('S3_RIPPLES_BUCKET'),
      tug: {
        maxModelTurns: read.withDefault('TUG_MAX_MODEL_TURNS', '20'),
        maxPythonSessions: read.withDefault('TUG_MAX_PYTHON_SESSIONS', '4'),
        maxQueryAttempts: read.withDefault('TUG_MAX_QUERY_ATTEMPTS', '12'),
        promptInjectionThreshold: read.withDefault('TUG_PROMPT_INJECTION_THRESHOLD', '0.6')
      }
    }
  };

  read.failOnProblems();
  return settings;
}
