import { readFileSync } from 'node:fs';
import { join } from 'node:path';

type AthenaSection = { database: string; owner?: string; table: string };
type FileSection = { owner: string; storage: { key: string } };
type DatasetRegistry = { datasets: Record<string, { athena?: AthenaSection; file?: FileSection }> };

export type ProtocolGlueTable = { datasetId: string; name: string; owner: string };
export type ProtocolGlueDatabase = { name: string; tables: ProtocolGlueTable[] };

const datasetsJson = join(__dirname, '../../../protocol/datasets/datasets.json');
const glueName = /^[a-z0-9_]+$/;

export function protocolFileKey(datasetId: string): string {
  const key = readRegistry().datasets[datasetId]?.file?.storage.key;
  if (!key) {
    throw new Error(`datasets.json has no dataset ${datasetId} kept as a file`);
  }
  return key;
}

export const companyShareCountsKey = protocolFileKey('company-share-counts');

export function protocolGlueDatabase(): ProtocolGlueDatabase {
  const { datasets } = readRegistry();
  const athenaSections = Object.entries(datasets).flatMap(([datasetId, { athena }]) =>
    athena ? [{ athena, datasetId }] : []
  );
  if (athenaSections.length === 0) {
    throw new Error('datasets.json has no dataset with an athena section');
  }
  const databases = new Set(athenaSections.map(({ athena }) => athena.database));
  if (databases.size !== 1) {
    throw new Error(`datasets.json must use one athena.database, not ${[...databases].join(', ')}`);
  }
  const [name] = databases;
  if (!glueName.test(name)) {
    throw new Error(`athena.database ${name} must use lowercase letters, digits and underscores`);
  }
  return { name, tables: athenaSections.map(({ athena, datasetId }) => glueTableOf(datasetId, athena)) };
}

function readRegistry(): DatasetRegistry {
  return JSON.parse(readFileSync(datasetsJson, 'utf8')) as DatasetRegistry;
}

function glueTableOf(datasetId: string, { owner, table }: AthenaSection): ProtocolGlueTable {
  if (!glueName.test(table)) {
    throw new Error(`athena.table ${table} must use lowercase letters, digits and underscores`);
  }
  if (!owner) {
    throw new Error(`athena.owner of ${datasetId} is missing`);
  }
  return { datasetId, name: table, owner };
}
