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

/** Tug queries the tables in athena sections. The others wait in athenaPendingTugSupport sections. */
const glueTableSections = ['athena', 'athenaPendingTugSupport'] as const;
type GlueTableSection = { database: string; owner?: string; table: string };

export type ProtocolGlueTable = { datasetId: string; name: string; owner: GlueTableOwner; queriedByTug: boolean };

/** The Glue table of each dataset in datasets.json that has one, and the writer that creates it. */
function protocolGlueTables(databaseName: string): ProtocolGlueTable[] {
  const registry = JSON.parse(readFileSync(join(protocolDirectory, 'datasets.json'), 'utf8')) as {
    datasets: Record<string, Partial<Record<(typeof glueTableSections)[number], GlueTableSection>>>;
  };
  const tables = Object.entries(registry.datasets).flatMap(([datasetId, sections]) =>
    glueTableSections.flatMap((sectionName) => {
      const section = sections[sectionName];
      if (!section) {
        return [];
      }
      if (!/^[a-z0-9_]+$/.test(section.table)) {
        throw new Error(`${sectionName}.table ${section.table} must use lowercase letters, digits and underscores`);
      }
      if (section.database !== databaseName) {
        throw new Error(`${sectionName}.database of ${datasetId} must be ${databaseName}, not ${section.database}`);
      }
      const owner = glueTableOwners.find((known) => known === section.owner);
      if (!owner) {
        throw new Error(
          `${sectionName}.owner of ${datasetId} must be one of ${glueTableOwners.join(', ')}, not ${section.owner ?? 'missing'}`
        );
      }
      return [{ datasetId, name: section.table, owner, queriedByTug: sectionName === 'athena' }];
    })
  );
  if (!tables.some(({ queriedByTug }) => queriedByTug)) {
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
    this.allProtocolDatasetsGlueTables = this.glueTables
      .filter(({ queriedByTug }) => queriedByTug)
      .map(({ name }) => name);
    this.manifestPublisherPolicyArn = publisher.managedPolicyArn;
    this.workgroupName = workgroup.ref;

    new cdk.CfnOutput(this, 'ManifestPublisherPolicyArn', { value: this.manifestPublisherPolicyArn });
  }

  tablesOwnedBy(owner: GlueTableOwner): ProtocolGlueTable[] {
    return this.glueTables.filter((table) => table.owner === owner);
  }
}
