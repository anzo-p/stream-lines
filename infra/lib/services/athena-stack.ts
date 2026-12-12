import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as athena from 'aws-cdk-lib/aws-athena';
import * as glue from 'aws-cdk-lib/aws-glue';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';

const protocolDirectory = join(__dirname, '../../../protocol/json-schema');

type Dataset = {
  schema: string;
  grain: string;
  timestampSemantics?: string;
  regularTradingHoursSemantics?: string;
  athena?: {
    table: string;
    columns: Array<{ property: string; name: string; glueType: string }>;
  };
};

type TableMetadata = {
  datasetId: string;
  name: string;
  description: string;
  columns: glue.CfnTable.ColumnProperty[];
};

/** One Glue table for each dataset with an athena section in datasets.json. */
function jsonSchemaBasedTables(): TableMetadata[] {
  const registry = JSON.parse(readFileSync(join(protocolDirectory, 'datasets.json'), 'utf8')) as {
    datasets: Record<string, Dataset>;
  };
  const tables = Object.entries(registry.datasets).flatMap(([datasetId, dataset]) =>
    dataset.athena ? [tableMetadata(datasetId, dataset, dataset.athena)] : []
  );
  if (tables.length === 0) {
    throw new Error('datasets.json has no dataset with an athena section');
  }
  return tables;
}

function tableMetadata(datasetId: string, dataset: Dataset, athena: NonNullable<Dataset['athena']>): TableMetadata {
  const schema = JSON.parse(readFileSync(join(protocolDirectory, dataset.schema), 'utf8')) as {
    description?: string;
    properties: Record<string, { description?: string } | undefined>;
    required: string[];
  };
  if (!schema.description?.trim()) {
    throw new Error(`${dataset.schema} must define a description for the Athena table`);
  }
  const mappedProperties = new Set(athena.columns.map((column) => column.property));
  for (const property of schema.required) {
    if (!mappedProperties.has(property)) {
      throw new Error(`datasets.json has no Athena column for required property ${property} in ${datasetId}`);
    }
  }

  const datasetNotes: Partial<Record<string, string>> = {
    marketTimestamp: dataset.timestampSemantics,
    regularTradingHours: dataset.regularTradingHoursSemantics
  };
  const columns = athena.columns.map(({ property, name, glueType }): glue.CfnTable.ColumnProperty => {
    const description = schema.properties[property]?.description;
    if (!description?.trim()) {
      throw new Error(`${dataset.schema} must describe property ${property} for Athena column ${name}`);
    }
    const comment = [description, datasetNotes[property]].filter(Boolean).join(' ').trim().replace(/\s+/g, ' ');
    if (Buffer.byteLength(comment, 'utf8') > 255) {
      throw new Error(`Glue column comment for ${athena.table}.${name} exceeds 255 bytes`);
    }
    return { name, type: glueType, comment };
  });
  const description = `${dataset.grain} ${schema.description}`;
  if (Buffer.byteLength(description, 'utf8') > 2048) {
    throw new Error(`Glue table description for ${athena.table} exceeds 2048 bytes`);
  }
  return { datasetId, name: athena.table, description, columns };
}

/** securities_semi_hourly_prices -> SecuritiesSemiHourlyPrices */
function pascalCase(name: string): string {
  return name
    .split('_')
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join('');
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
  private readonly tableNames: Map<string, string>;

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

    // Floorist takes over each table's location and projection once it publishes a snapshot.
    const tables = jsonSchemaBasedTables().map(({ datasetId, name, description, columns }) => {
      const table = new glue.CfnTable(this, `${pascalCase(name)}Table`, {
        catalogId: this.account,
        databaseName: database.ref,
        tableInput: {
          name,
          description,
          tableType: 'EXTERNAL_TABLE',
          parameters: { classification: 'parquet' },
          partitionKeys: [],
          storageDescriptor: {
            // Floorist's archive root for the dataset: {prefix}/{table}/.
            location: appBucket.s3UrlForObject(`${prefix}/${name}/`),
            inputFormat: 'org.apache.hadoop.hive.ql.io.SymlinkTextInputFormat',
            outputFormat: 'org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat',
            serdeInfo: {
              serializationLibrary: 'org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe'
            },
            columns
          }
        }
      });
      return { datasetId, name: table.ref, archive: `${prefix}/${table.ref}` };
    });

    const publisher = new iam.ManagedPolicy(this, 'ManifestPublisherPolicy', {
      description: 'Allows Floorist to publish the Athena partition manifest snapshots',
      statements: [
        new iam.PolicyStatement({
          actions: ['s3:GetObject'],
          resources: tables.flatMap(({ archive }) => [
            appBucket.arnForObjects(`${archive}/manifest.txt`),
            appBucket.arnForObjects(`${archive}/state/*.json`)
          ])
        }),
        new iam.PolicyStatement({
          actions: ['s3:GetObject', 's3:PutObject'],
          resources: tables.map(({ archive }) =>
            appBucket.arnForObjects(`${archive}/snapshots/*/partition_start=*/manifest.txt`)
          )
        }),
        new iam.PolicyStatement({
          actions: ['glue:GetTable', 'glue:UpdateTable'],
          resources: [
            this.formatArn({ service: 'glue', resource: 'catalog' }),
            this.formatArn({ service: 'glue', resource: 'database', resourceName: database.ref }),
            ...tables.map(({ name }) =>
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
    this.tableNames = new Map(tables.map(({ datasetId, name }) => [datasetId, name]));
    this.manifestPublisherPolicyArn = publisher.managedPolicyArn;
    this.workgroupName = workgroup.ref;
  }

  /** The Glue table of a dataset in datasets.json. */
  tableName(datasetId: string): string {
    const name = this.tableNames.get(datasetId);
    if (!name) {
      throw new Error(`datasets.json has no athena section for ${datasetId}`);
    }
    return name;
  }
}
