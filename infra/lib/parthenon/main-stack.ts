import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as athena from 'aws-cdk-lib/aws-athena';
import * as glue from 'aws-cdk-lib/aws-glue';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { ParthenonSettings } from '../settings';

const protocolDirectory = join(__dirname, '../../../protocol/json-schema');

/** The writers that may own a Glue table, by the owner value in datasets.json. */
const glueTableOwners = ['beacons', 'floorist'] as const;
export type GlueTableOwner = (typeof glueTableOwners)[number];

type AthenaSection = { database: string; owner?: string; table: string };

export type ProtocolGlueTable = { datasetId: string; name: string; owner: GlueTableOwner };

/** The Glue table of each dataset in datasets.json that has an athena section, and the writer that creates it. */
function protocolGlueTables(databaseName: string): ProtocolGlueTable[] {
  const registry = JSON.parse(readFileSync(join(protocolDirectory, 'datasets.json'), 'utf8')) as {
    datasets: Record<string, { athena?: AthenaSection }>;
  };
  const tables = Object.entries(registry.datasets).flatMap(([datasetId, { athena }]) => {
    if (!athena) {
      return [];
    }
    if (!/^[a-z0-9_]+$/.test(athena.table)) {
      throw new Error(`athena.table ${athena.table} must use lowercase letters, digits and underscores`);
    }
    if (athena.database !== databaseName) {
      throw new Error(`athena.database of ${datasetId} must be ${databaseName}, not ${athena.database}`);
    }
    const owner = glueTableOwners.find((known) => known === athena.owner);
    if (!owner) {
      throw new Error(
        `athena.owner of ${datasetId} must be one of ${glueTableOwners.join(', ')}, not ${athena.owner ?? 'missing'}`
      );
    }
    return [{ datasetId, name: athena.table, owner }];
  });
  if (tables.length === 0) {
    throw new Error('datasets.json has no dataset with an athena section');
  }
  return tables;
}

export type ParthenonStackProps = cdk.StackProps & {
  settings: ParthenonSettings;
};

/*
  The Glue catalog and the Athena workgroup.
  A stack of its own that stays up, so that the tables published into it survive when Services is removed.
*/
export class ParthenonStack extends cdk.Stack {
  readonly parquetPrefix: string;
  readonly databaseName: string;
  readonly manifestPublisherPolicyArn: string;
  readonly workgroupName: string;
  readonly allProtocolDatasetsGlueTables: string[];
  private readonly glueTables: ProtocolGlueTable[];

  constructor(scope: Construct, id: string, props: ParthenonStackProps) {
    super(scope, id, props);

    const { appBucketName, parquetPath } = props.settings;
    const appBucket = s3.Bucket.fromBucketName(this, 'AppBucket', appBucketName);
    const prefix = parquetPath.replace(/\/+$/, '');
    if (!prefix.split('/').every((part) => /^[\w.-]+$/.test(part) && part !== '.' && part !== '..')) {
      throw new Error('PARQUET_PATH must be a relative S3 prefix with nonempty path components');
    }

    this.parquetPrefix = prefix;

    const databaseName = 'stream_lines_market_data';
    const database = new glue.CfnDatabase(this, 'MarketDataDatabase', {
      catalogId: this.account,
      databaseInput: {
        name: databaseName,
        description: 'Data exported to Parquet, Glue for Athena'
      }
    });

    this.glueTables = protocolGlueTables(databaseName);
    const flooristTables = this.tablesOwnedBy('floorist').map(({ name }) => ({ name, archive: `${prefix}/${name}` }));

    const publisher = new iam.ManagedPolicy(this, 'ManifestPublisherPolicy', {
      description: 'Allows Floorist to write the protocol Glue tables and publish their partition manifest snapshots',
      statements: [
        new iam.PolicyStatement({
          actions: ['s3:GetObject'],
          resources: flooristTables.flatMap(({ archive }) => [
            appBucket.arnForObjects(`${archive}/manifest.txt`),
            appBucket.arnForObjects(`${archive}/state/*.json`)
          ])
        }),
        new iam.PolicyStatement({
          actions: ['s3:GetObject', 's3:PutObject'],
          resources: flooristTables.map(({ archive }) =>
            appBucket.arnForObjects(`${archive}/snapshots/*/partition_start=*/manifest.txt`)
          )
        }),
        new iam.PolicyStatement({
          actions: ['glue:GetTable', 'glue:CreateTable', 'glue:UpdateTable'],
          resources: [
            this.formatArn({ service: 'glue', resource: 'catalog' }),
            this.formatArn({ service: 'glue', resource: 'database', resourceName: database.ref }),
            ...flooristTables.map(({ name }) =>
              this.formatArn({ service: 'glue', resource: 'table', resourceName: `${database.ref}/${name}` })
            )
          ]
        })
      ]
    });

    const workgroup = new athena.CfnWorkGroup(this, 'AthenaWorkGroup', {
      name: 'athenaWorkGroup',
      description: 'Queries over market data exported from InfluxDB',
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
    this.allProtocolDatasetsGlueTables = this.glueTables.map(({ name }) => name);
    this.manifestPublisherPolicyArn = publisher.managedPolicyArn;
    this.workgroupName = workgroup.ref;

    new cdk.CfnOutput(this, 'ManifestPublisherPolicyArn', { value: this.manifestPublisherPolicyArn });
  }

  tablesOwnedBy(owner: GlueTableOwner): ProtocolGlueTable[] {
    return this.glueTables.filter((table) => table.owner === owner);
  }
}
