import { readFileSync } from 'node:fs';
import { join } from 'node:path';

type AthenaSection = { database: string; owner?: string; table: string };
type DatasetRegistry = { datasets: Record<string, { athena?: AthenaSection }> };

export type ProtocolGlueTable = { datasetId: string; name: string; owner: string };

const datasetsJson = join(__dirname, '../../../protocol/json-schema/datasets.json');
const glueTableName = /^[a-z0-9_]+$/;

export function protocolGlueTables(databaseName: string): ProtocolGlueTable[] {
  const { datasets } = JSON.parse(readFileSync(datasetsJson, 'utf8')) as DatasetRegistry;
  const tables = Object.entries(datasets).flatMap(([datasetId, { athena }]) =>
    athena ? [glueTableOf(datasetId, athena, databaseName)] : []
  );
  if (tables.length === 0) {
    throw new Error('datasets.json has no dataset with an athena section');
  }
  return tables;
}

function glueTableOf(
  datasetId: string,
  { database, owner, table }: AthenaSection,
  databaseName: string
): ProtocolGlueTable {
  if (!glueTableName.test(table)) {
    throw new Error(`athena.table ${table} must use lowercase letters, digits and underscores`);
  }
  if (database !== databaseName) {
    throw new Error(`athena.database of ${datasetId} must be ${databaseName}, not ${database}`);
  }
  if (!owner) {
    throw new Error(`athena.owner of ${datasetId} is missing`);
  }
  return { datasetId, name: table, owner };
}
