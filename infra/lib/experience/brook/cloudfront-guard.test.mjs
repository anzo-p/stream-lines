import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const code = readFileSync(new URL('./cloudfront-guard.js', import.meta.url), 'utf8');
const handler = new Function(`${code}\nreturn handler;`)();
const token = 'Bearer aaa.bbb.ccc';
const bodyHash = { value: 'a'.repeat(64) };

function call(headers) {
  return handler({ request: { method: 'POST', uri: '/v1/chat', headers } });
}

test('refuses a call without a well-formed bearer token', () => {
  for (const authorization of [undefined, 'Bearer not-a-jwt', 'Basic aaa.bbb.ccc']) {
    const reply = call(authorization ? { authorization: { value: authorization } } : {});
    assert.equal(reply.statusCode, 401);
    assert.deepEqual(JSON.parse(reply.body.data), { code: 'unauthorized', message: 'Missing or invalid bearer token' });
  }
});

test('refuses a POST without the hex SHA-256 of its body, which AWS needs to check the signature', () => {
  for (const hash of [undefined, 'UNSIGNED-PAYLOAD', 'A'.repeat(64), 'a'.repeat(63)]) {
    const reply = call({
      authorization: { value: token },
      ...(hash ? { 'x-amz-content-sha256': { value: hash } } : {})
    });
    assert.equal(reply.statusCode, 400);
    assert.equal(JSON.parse(reply.body.data).code, 'missing_body_hash');
  }
});

test('passes the token on, over any copy that the caller sent', () => {
  const request = call({
    authorization: { value: token },
    'x-amz-content-sha256': bodyHash,
    VIEWER_TOKEN_HEADER: { value: 'Bearer forged.forged.forged' }
  });
  assert.equal(request.headers.VIEWER_TOKEN_HEADER.value, token);
  assert.equal(request.headers['x-amz-content-sha256'], bodyHash);
});
