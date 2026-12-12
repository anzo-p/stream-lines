import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as athena from 'aws-cdk-lib/aws-athena';
import * as glue from 'aws-cdk-lib/aws-glue';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';

const protocolDirectory = join(__dirname, '../../../protocol/json-schema');

/** The writers that may own a Glue table, by the athena.owner value in datasets.json. */
const glueTableOwners = ['floorist'] as const;
type GlueTableOwner = (typeof glueTableOwners)[number];

/** The Glue table of each dataset with an athena section in datasets.json, and the writer that creates it. */
function protocolGlueTables(): Array<{ name: string; owner: GlueTableOwner }> {
  const registry = JSON.parse(readFileSync(join(protocolDirectory, 'datasets.json'), 'utf8')) as {
    datasets: Record<string, { athena?: { table: string; owner?: string } }>;
  };
  const tables = Object.entries(registry.datasets).flatMap(([datasetId, { athena }]) => {
    if (!athena) {
      return [];
    }
    if (!/^[a-z0-9_]+$/.test(athena.table)) {
      throw new Error(`athena.table ${athena.table} must use lowercase letters, digits and underscores`);
    }
    const owner = glueTableOwners.find((known) => known === athena.owner);
    if (!owner) {
      throw new Error(
        `athena.owner of ${datasetId} must be one of ${glueTableOwners.join(', ')}, not ${athena.owner ?? 'missing'}`
      );
    }
    return [{ name: athena.table, owner }];
  });
  if (tables.length === 0) {
    throw new Error('datasets.json has no dataset with an athena section');
  }
  return tables;
}

export type AthenaStackProps = cdk.NestedStackProps & {
  appBucket: s3.IBucket;
  parquetPath: string;
};

export class AthenaStack extends cdk.NestedStack {
  readonly parquetPrefix: string;
  readonly databaseName: string;
  readonly manifestPublisherPolicyArn: string;
  readonly workgroupName: string;
  readonly allProtocolDatasetsGlueTables: string[];

  constructor(scope: Construct, id: string, props: AthenaStackProps) {
    super(scope, id, props);

    const { appBucket, parquetPath } = props;
    const prefix = parquetPath.replace(/\/+$/, '');
    if (!prefix.split('/').every((part) => /^[\w.-]+$/.test(part) && part !== '.' && part !== '..')) {
      throw new Error('PARQUET_PATH must be a relative S3 prefix with nonempty path components');
    }

    this.parquetPrefix = prefix;

    const database = new glue.CfnDatabase(this, 'MarketDataDatabase', {
      catalogId: this.account,
      databaseInput: {
        name: 'stream_lines_market_data',
        description: 'Data exported to Parquet, Glue for Athena'
      }
    });

    const protocolTables = protocolGlueTables();
    const flooristTables = protocolTables
      .filter(({ owner }) => owner === 'floorist')
      .map(({ name }) => ({ name, archive: `${prefix}/${name}` }));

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
    this.allProtocolDatasetsGlueTables = protocolTables.map(({ name }) => name);
    this.manifestPublisherPolicyArn = publisher.managedPolicyArn;
    this.workgroupName = workgroup.ref;
  }
}
