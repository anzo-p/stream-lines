import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const require = createRequire(import.meta.url);
require('ts-node').register({ transpileOnly: true });
const { companyShareCountsKey, protocolFileKey } = require('./schema-lookups.ts');

const datasets = JSON.parse(
  readFileSync(new URL('../../../protocol/datasets/datasets.json', import.meta.url), 'utf8')
).datasets;

test('the share counts key is the one Beacons writes and Gather reads', () => {
  assert.equal(companyShareCountsKey, datasets['company-share-counts'].file.storage.key);
});

test('a dataset that is not kept as a file has no key', () => {
  assert.throws(
    () => protocolFileKey('company-balance-sheets'),
    /has no dataset company-balance-sheets kept as a file/
  );
});
