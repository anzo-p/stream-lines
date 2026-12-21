import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const code = readFileSync(new URL('./cloudfront-guard.js', import.meta.url), 'utf8');
const handler = new Function(`${code}\nreturn handler;`)();
const token = 'Bearer aaa.bbb.ccc';
const bodyHash = { value: 'a'.repeat(64) };
const conversationsApi = JSON.parse(
  readFileSync(new URL('../../../../protocol/conversations/conversations-api.v1.json', import.meta.url), 'utf8')
);
const describedCalls = Object.values(conversationsApi.paths).flatMap((operations) =>
  Object.entries(operations).filter(([method]) => method !== 'parameters')
);
const methodsOf = (calls) => [...new Set(calls.map(([method]) => method.toUpperCase()))];
const needsBodyHash = ([, operation]) =>
  (operation.parameters ?? []).some(({ $ref }) => $ref === '#/components/parameters/BodyHash');
const methodsWithBodyHash = methodsOf(describedCalls.filter(needsBodyHash));
const methodsWithoutBodyHash = methodsOf(describedCalls.filter((call) => !needsBodyHash(call)));

function call(headers, method = 'POST') {
  return handler({ request: { method, uri: '/v1/language-model', headers } });
}

test('the API names the methods with a body hash, and only those', () => {
  assert.deepEqual(methodsWithBodyHash.sort(), ['POST', 'PUT']);
  assert.ok(methodsWithoutBodyHash.every((method) => !methodsWithBodyHash.includes(method)));
});

test('refuses any call of the API without a well-formed bearer token, as the API says', () => {
  assert.deepEqual(conversationsApi.security, [{ accessToken: [] }]);
  for (const method of methodsOf(describedCalls)) {
    for (const authorization of [undefined, 'Bearer not-a-jwt', 'Basic aaa.bbb.ccc']) {
      const reply = call(authorization ? { authorization: { value: authorization } } : {}, method);
      assert.equal(reply.statusCode, 401);
      assert.deepEqual(JSON.parse(reply.body.data), {
        code: 'unauthorized',
        message: 'Missing or invalid bearer token'
      });
    }
  }
});

test('refuses a POST or PUT without the hex SHA-256 of its body, which AWS needs to check the signature', () => {
  for (const hash of [undefined, 'UNSIGNED-PAYLOAD', 'A'.repeat(64), 'a'.repeat(63)]) {
    for (const method of methodsWithBodyHash) {
      const headers = {
        authorization: { value: token },
        ...(hash ? { 'x-amz-content-sha256': { value: hash } } : {})
      };
      const reply = call(headers, method);
      assert.equal(reply.statusCode, 400);
      assert.equal(JSON.parse(reply.body.data).code, 'missing_body_hash');
    }
  }
});

test('asks for no hash from calls that have no body', () => {
  for (const method of methodsWithoutBodyHash) {
    const request = call({ authorization: { value: token } }, method);
    assert.equal(request.headers.VIEWER_TOKEN_HEADER.value, token);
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
