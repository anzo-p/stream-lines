import * as cdk from 'aws-cdk-lib';
import * as athena from 'aws-cdk-lib/aws-athena';
import * as glue from 'aws-cdk-lib/aws-glue';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';

export type FlooristAthenaStackProps = cdk.NestedStackProps & {
  appBucket: s3.IBucket;
  parquetPath: string;
};

export class FlooristAthenaStack extends cdk.NestedStack {
  readonly parquetPrefix: string;
  readonly databaseName: string;
  readonly tableName: string;
  readonly manifestPublisherPolicyArn: string;
  readonly workgroupName: string;

  constructor(scope: Construct, id: string, props: FlooristAthenaStackProps) {
    super(scope, id, props);

    const { appBucket, parquetPath } = props;
    const prefix = parquetPath.replace(/\/+$/, '');
    if (!prefix.split('/').every((part) => /^[\w.-]+$/.test(part) && part !== '.' && part !== '..')) {
      throw new Error('FLOORIST_PARQUET_PATH must be a relative S3 prefix with nonempty path components');
    }

    this.parquetPrefix = prefix;

    const database = new glue.CfnDatabase(this, 'MarketDataDatabase', {
      catalogId: this.account,
      databaseInput: {
        name: 'stream_lines_market_data',
        description: 'Published Floorist market data'
      }
    });

    // Floorist takes over the table location and projection once it publishes a snapshot.
    const bars = new glue.CfnTable(this, 'Bars30mTable', {
      catalogId: this.account,
      databaseName: database.ref,
      tableInput: {
        name: 'bars_30m',
        description: 'Historical 30-minute bars from the current Floorist release',
        tableType: 'EXTERNAL_TABLE',
        parameters: { classification: 'parquet' },
        partitionKeys: [],
        storageDescriptor: {
          location: appBucket.s3UrlForObject(`${prefix}/published/bars_30m/`),
          inputFormat: 'org.apache.hadoop.hive.ql.io.SymlinkTextInputFormat',
          outputFormat: 'org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat',
          serdeInfo: {
            serializationLibrary: 'org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe'
          },
          columns: [
            {
              name: 'market_timestamp',
              type: 'timestamp',
              comment: 'UTC bar start'
            },
            { name: 'ticker', type: 'string' },
            { name: 'company', type: 'string' },
            { name: 'regular_trading_hours', type: 'boolean' },
            { name: 'opening_price', type: 'double' },
            { name: 'closing_price', type: 'double' },
            { name: 'high_price', type: 'double' },
            { name: 'low_price', type: 'double' },
            { name: 'volume_weighted_avg_price', type: 'double' },
            {
              name: 'total_trading_value',
              type: 'double',
              comment: 'Bar VWAP multiplied by share volume'
            }
          ]
        }
      }
    });

    const manifestPrefix = `${prefix}/published/bars_30m_partitioned/snapshots`;
    const publisher = new iam.ManagedPolicy(this, 'ManifestPublisherPolicy', {
      description: 'Allows Floorist to publish the Athena partition manifest snapshot',
      statements: [
        new iam.PolicyStatement({
          actions: ['s3:GetObject'],
          resources: [
            appBucket.arnForObjects(`${prefix}/published/bars_30m/manifest.txt`),
            appBucket.arnForObjects(`${prefix}/state/*.json`)
          ]
        }),
        new iam.PolicyStatement({
          actions: ['s3:GetObject', 's3:PutObject'],
          resources: [appBucket.arnForObjects(`${manifestPrefix}/*/partition_start=*/manifest.txt`)]
        }),
        new iam.PolicyStatement({
          actions: ['glue:GetTable', 'glue:UpdateTable'],
          resources: [
            this.formatArn({ service: 'glue', resource: 'catalog' }),
            this.formatArn({ service: 'glue', resource: 'database', resourceName: database.ref }),
            this.formatArn({ service: 'glue', resource: 'table', resourceName: `${database.ref}/${bars.ref}` })
          ]
        })
      ]
    });

    const workgroup = new athena.CfnWorkGroup(this, 'FlooristWorkGroup', {
      name: 'floorist',
      description: 'Queries over published Floorist market data',
      recursiveDeleteOption: true,
      workGroupConfiguration: {
        engineVersion: { selectedEngineVersion: 'Athena engine version 3' },
        enforceWorkGroupConfiguration: true,
        bytesScannedCutoffPerQuery: 5 * 1024 ** 3,
        resultConfiguration: {
          outputLocation: appBucket.s3UrlForObject(`${prefix}/athena-results/`)
        }
      }
    });

    this.databaseName = database.ref;
    this.tableName = bars.ref;
    this.manifestPublisherPolicyArn = publisher.managedPolicyArn;
    this.workgroupName = workgroup.ref;
  }
}
