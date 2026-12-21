import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { expect, it } from 'vitest';

it('has the types of the protocol: after a change there, run npm run api-types', () => {
	const fresh = path.join(
		mkdtempSync(path.join(tmpdir(), 'conversations-api-')),
		'conversations-api.ts'
	);
	execFileSync('node_modules/.bin/openapi-typescript', [
		'../protocol/conversations/conversations-api.v1.json',
		'--output',
		fresh
	]);
	expect(readFileSync(fresh, 'utf8')).toBe(
		readFileSync('src/lib/protocol/conversations-api.ts', 'utf8')
	);
});
