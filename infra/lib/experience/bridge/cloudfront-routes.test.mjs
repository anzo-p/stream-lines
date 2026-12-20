import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const code = readFileSync(new URL('./cloudfront-routes.js', import.meta.url), 'utf8');
const handler = new Function(`${code}\nreturn handler;`)();
const servedFor = (uri) => handler({ request: { method: 'GET', uri, headers: {} } }).uri;

test("serves Bridge's page for its own routes", () => {
  assert.equal(servedFor('/conversations/6f1c2a9e-3b7d-4c51-9a0e-2d8f4b6c1e73'), '/200.html');
});

test('leaves files and the root alone', () => {
  for (const uri of ['/', '/config.json', '/robots.txt', '/_app/immutable/chunks/C52dCUST.js']) {
    assert.equal(servedFor(uri), uri);
  }
});
