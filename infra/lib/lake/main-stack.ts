import * as cdk from 'aws-cdk-lib';
import * as athena from 'aws-cdk-lib/aws-athena';
import * as glue from 'aws-cdk-lib/aws-glue';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { LakeSettings } from '../settings';
import { ProtocolGlueTable, protocolGlueDatabase } from './schema-lookups';

export type LakeStackProps = cdk.StackProps & {
  settings: LakeSettings;
};

export class LakeStack extends cdk.Stack {
  readonly appBucketName: string;
  readonly parquetPrefix: string;
  readonly databaseName: string;
  readonly manifestPublisherPolicyArn: string;
  readonly workgroupName: string;
  readonly allProtocolDatasetsGlueTables: string[];
  private readonly glueTables: ProtocolGlueTable[];
  private readonly ownersThatAskedForTables = new Set<string>();

  constructor(scope: Construct, id: string, props: LakeStackProps) {
    super(scope, id, props);

    const { appBucketName, parquetPath } = props.settings;
    const appBucket = s3.Bucket.fromBucketName(this, 'AppBucket', appBucketName);
    const prefix = parquetPath.replace(/\/+$/, '');
    if (!prefix.split('/').every((part) => /^[\w.-]+$/.test(part) && part !== '.' && part !== '..')) {
      throw new Error('PARQUET_PATH must be a relative S3 prefix with nonempty path components');
    }

    this.appBucketName = appBucketName;
    this.parquetPrefix = prefix;

    const { name: databaseName, tables } = protocolGlueDatabase();
    const database = new glue.CfnDatabase(this, 'EquityResearchDatabase', {
      catalogId: this.account,
      databaseInput: {
        name: databaseName,
        description: 'The equity research data in Parquet, for Athena'
      }
    });

    this.glueTables = tables;
    this.node.addValidation({ validate: () => this.tablesNoStackAskedFor() });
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
      description: 'Queries over the equity research data',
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

    // The name, not database.ref: CloudFormation can not change a value that another stack imports.
    this.databaseName = databaseName;
    this.allProtocolDatasetsGlueTables = this.glueTables.map(({ name }) => name);
    this.manifestPublisherPolicyArn = publisher.managedPolicyArn;
    this.workgroupName = workgroup.ref;

    new cdk.CfnOutput(this, 'ManifestPublisherPolicyArn', { value: this.manifestPublisherPolicyArn });
  }

  tablesOwnedBy(owner: string): ProtocolGlueTable[] {
    const tables = this.glueTables.filter((table) => table.owner === owner);
    if (tables.length === 0) {
      throw new Error(`datasets.json has no athena table owned by ${owner}`);
    }
    this.ownersThatAskedForTables.add(owner);
    return tables;
  }

  private tablesNoStackAskedFor(): string[] {
    return this.glueTables
      .filter(({ owner }) => !this.ownersThatAskedForTables.has(owner))
      .map(({ datasetId, owner }) => `datasets.json gives ${datasetId} to ${owner}, but no stack writes for ${owner}`);
  }
}
