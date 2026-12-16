import { describe, expect, it } from 'vitest';
import { completedTurns, recentTurns, storeFitting, type Message } from './desk.svelte.ts';
import type { ChatTurn } from './brook/client.ts';
import { chatLimits } from './conversation.ts';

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

const pair = (question: string, answer: string): ChatTurn[] => [
	{ role: 'user', content: question },
	{ role: 'assistant', content: answer }
];

describe('recentTurns', () => {
	it("leaves out the oldest turns past Brook's limit on characters", () => {
		const half = chatLimits.maxChars / 2;
		const turns = [
			...pair('one', 'a'.repeat(half)),
			...pair('two', 'b'.repeat(half)),
			...pair('three', 'answer three')
		];

		expect(recentTurns(turns, 'four')).toEqual(turns.slice(2));
	});

	it("leaves out the oldest turns past Brook's limit on messages, with the question", () => {
		const turns = Array.from({ length: chatLimits.maxMessages }, (_, i) => pair(`q${i}`, `a${i}`));
		const pairsThatFit = Math.floor((chatLimits.maxMessages - 1) / 2);

		expect(recentTurns(turns.flat(), 'next')).toEqual(turns.slice(-pairsThatFit).flat());
	});
});

describe('storeFitting', () => {
	const conversation = (id: string, updatedAt: number) => ({ id, updatedAt });
	const fitsOne = (json: string) => {
		if ((JSON.parse(json) as unknown[]).length > 1) {
			throw new DOMException('The storage is full', 'QuotaExceededError');
		}
	};

	it('drops the oldest conversations until the rest fit, but keeps the open one', () => {
		const conversations = [conversation('a', 1), conversation('b', 2), conversation('c', 3)];

		expect(storeFitting(conversations, 'a', fitsOne)).toEqual([conversation('a', 1)]);
	});

	it('passes on other failures', () => {
		const refuse = () => {
			throw new DOMException('Not allowed', 'SecurityError');
		};

		expect(() => storeFitting([conversation('a', 1)], null, refuse)).toThrow('Not allowed');
	});
});
