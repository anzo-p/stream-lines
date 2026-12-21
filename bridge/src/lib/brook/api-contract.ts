import Ajv2020 from 'ajv/dist/2020.js';
import addFormats from 'ajv-formats';
import { createHash } from 'node:crypto';
import conversationsApi from '../../../../protocol/conversations/conversations-api.v1.json';
import replyStream from '../../../../protocol/conversations/reply-stream.v1.schema.json';
import equityResearchAgentApi from '../../../../protocol/conversations/equity-research-agent-api.v1.json';

const folder = 'file:///protocol/conversations/';
const validator = new Ajv2020({ strict: false, allErrors: true });
addFormats(validator);
validator.addSchema(replyStream, `${folder}reply-stream.v1.schema.json`);
validator.addSchema(equityResearchAgentApi, `${folder}equity-research-agent-api.v1.json`);
validator.addSchema(conversationsApi, `${folder}conversations-api.v1.json`);

type Operation = {
	parameters?: { $ref: string }[];
	requestBody?: { content: Record<string, { schema: { $ref: string } }> };
	responses: Record<string, unknown>;
};

/** Each call that the API describes, as `METHOD /path/{id}`. */
export const describedCalls = Object.entries(conversationsApi.paths).flatMap(
	([template, operations]) =>
		Object.keys(operations)
			.filter((method) => method !== 'parameters')
			.map((method) => `${method.toUpperCase()} ${template}`)
);

export function describedCallOf(method: string, path: string): string {
	const found = describedCalls.find((call) => {
		const [expectedMethod, template] = call.split(' ');
		const expected = template.split('/');
		const given = path.split('/');
		return (
			expectedMethod === method &&
			expected.length === given.length &&
			expected.every((part, i) => part === given[i] || part.startsWith('{'))
		);
	});
	if (!found) throw new Error(`The API has no ${method} ${path}`);
	return found;
}

function operationOf(call: string): Operation {
	const [method, template] = call.split(' ');
	const operations = conversationsApi.paths[template as keyof typeof conversationsApi.paths];
	const operation: Operation = operations[method.toLowerCase() as keyof typeof operations];
	return operation;
}

/** Throws, naming what differs, if the value does not fit the shape the API names. */
export function expectToFit(shape: string, value: unknown) {
	const address = shape.startsWith('./')
		? `${folder}${shape.slice(2)}`
		: `${folder}conversations-api.v1.json${shape}`;
	const check = validator.getSchema(address);
	if (!check) throw new Error(`The API has no ${shape}`);
	if (!check(value)) {
		throw new Error(
			`${JSON.stringify(value)} does not fit ${shape}: ${validator.errorsText(check.errors)}`
		);
	}
}

/** Throws if a call that Bridge makes is not one that the API describes. */
export function expectCallAsDescribed(path: string, init: RequestInit) {
	const call = describedCallOf(init.method ?? 'GET', path);
	const operation = operationOf(call);
	const headers = new Headers(init.headers);
	if (!/^Bearer \S+$/.test(headers.get('authorization') ?? '')) {
		throw new Error(`${call} is sent without the access token`);
	}
	const body = init.body as string | undefined;
	const bodyShape = operation.requestBody?.content['application/json'].schema.$ref;
	if (bodyShape) expectToFit(bodyShape, JSON.parse(body ?? 'null'));
	else if (body !== undefined)
		throw new Error(`${call} sends a body that the API does not describe`);
	const needsBodyHash = (operation.parameters ?? []).some(
		({ $ref }) => $ref === '#/components/parameters/BodyHash'
	);
	const bodyHash = headers.get('x-amz-content-sha256');
	const expected = needsBodyHash
		? createHash('sha256')
				.update(body ?? '', 'utf8')
				.digest('hex')
		: null;
	if (bodyHash !== expected)
		throw new Error(`${call} sends the body hash ${bodyHash}, not ${expected}`);
}
