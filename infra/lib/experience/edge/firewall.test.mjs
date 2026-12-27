import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const require = createRequire(import.meta.url);
require('ts-node').register({ transpileOnly: true });
const cdk = require('aws-cdk-lib');
const { Template } = require('aws-cdk-lib/assertions');
const { Firewall } = require('./firewall.ts');

const bridgeHost = 'bridge.test';
const stack = new cdk.Stack();
new Firewall(stack, 'Firewall', { bridgeDomainName: bridgeHost });
const [webAcl] = Object.values(Template.fromStack(stack).findResources('AWS::WAFv2::WebACL'));
const onlyPublicRoutes = webAcl.Properties.Rules.find(({ Name }) => Name === 'OnlyPublicRoutes');

const conversationsApi = JSON.parse(
  readFileSync(new URL('../../../../protocol/conversations/conversations-api.v1.json', import.meta.url), 'utf8')
);
const someId = '6f1c2a9e-3b7d-4c51-9a0e-2d8f4b6c1e73';
const calls = Object.entries(conversationsApi.paths).flatMap(([path, operations]) => {
  const uri = path.replace(/\{[^}]+\}/g, someId);
  const described = Object.keys(operations).map((method) => method.toUpperCase());
  return ['GET', 'PUT', 'POST', 'DELETE', 'PATCH'].map((method) => ({
    described: described.includes(method),
    request: { headers: { host: bridgeHost }, method, uri }
  }));
});

function valueOf({ Method, SingleHeader, UriPath }, request) {
  if (Method) return request.method;
  if (UriPath) return request.uri;
  if (SingleHeader) return request.headers[SingleHeader.Name.toLowerCase()] ?? '';
  throw new Error('The test reads only the method, the path and single headers');
}

function transformed(value, { Type }) {
  if (Type === 'NONE') return value;
  if (Type === 'LOWERCASE') return value.toLowerCase();
  throw new Error(`The test cannot transform with ${Type}`);
}

function matches(statement, request) {
  const { AndStatement, ByteMatchStatement, NotStatement, OrStatement } = statement;
  if (AndStatement) return AndStatement.Statements.every((part) => matches(part, request));
  if (OrStatement) return OrStatement.Statements.some((part) => matches(part, request));
  if (NotStatement) return !matches(NotStatement.Statement, request);
  if (ByteMatchStatement) {
    const { FieldToMatch, PositionalConstraint, SearchString, TextTransformations } = ByteMatchStatement;
    const value = TextTransformations.reduce(transformed, valueOf(FieldToMatch, request));
    if (PositionalConstraint === 'EXACTLY') return value === SearchString;
    if (PositionalConstraint === 'STARTS_WITH') return value.startsWith(SearchString);
    if (PositionalConstraint === 'ENDS_WITH') return value.endsWith(SearchString);
    throw new Error(`The test cannot match ${PositionalConstraint}`);
  }
  throw new Error(`The test cannot read ${Object.keys(statement)}`);
}

const blocks = (request) => matches(onlyPublicRoutes.Statement, request);

test('lets through every call that the API describes', () => {
  assert.deepEqual(onlyPublicRoutes.Action, { Block: {} });
  for (const { request } of calls.filter(({ described }) => described)) {
    assert.ok(!blocks(request), `${request.method} ${request.uri} is blocked`);
  }
});

test('blocks the other methods on the paths of the API', () => {
  for (const { request } of calls.filter(({ described }) => !described)) {
    assert.ok(blocks(request), `${request.method} ${request.uri} gets through`);
  }
});
