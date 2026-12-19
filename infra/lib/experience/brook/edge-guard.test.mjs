import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const code = readFileSync(new URL('./edge-guard.js', import.meta.url), 'utf8');
const handler = new Function(`${code}\nreturn handler;`)();
const token = 'Bearer aaa.bbb.ccc';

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

test('passes the token on, over any copy that the caller sent', () => {
  const request = call({
    authorization: { value: token },
    VIEWER_TOKEN_HEADER: { value: 'Bearer forged.forged.forged' }
  });
  assert.equal(request.headers.VIEWER_TOKEN_HEADER.value, token);
});
