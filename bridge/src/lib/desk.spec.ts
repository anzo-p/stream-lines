import { describe, expect, it } from 'vitest';
import { completedTurns, type Message } from './desk.svelte.ts';

const message = (role: Message['role'], text: string, failed = false): Message => ({
	id: text,
	role,
	text,
	progress: [],
	failure: failed ? { code: 'x', message: 'x' } : null,
	pending: false
});

describe('completedTurns', () => {
	it('leaves out questions whose answer failed, so the roles alternate', () => {
		expect(
			completedTurns([
				message('user', 'one'),
				message('assistant', 'answer one'),
				message('user', 'two'),
				message('assistant', '', true),
				message('user', 'three'),
				message('assistant', 'answer three')
			])
		).toEqual([
			{ role: 'user', content: 'one' },
			{ role: 'assistant', content: 'answer one' },
			{ role: 'user', content: 'three' },
			{ role: 'assistant', content: 'answer three' }
		]);
	});
});
