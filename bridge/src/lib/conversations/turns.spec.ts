import { describe, expect, it } from 'vitest';
import conversationsApi from '../../../../protocol/conversations/conversations-api.v1.json';
import type { Turn } from '../brook/client.ts';
import type { SentConversation } from '../brook/conversations.ts';
import { equityResearchLimits, languageModelLimits } from '../protocol/settings.ts';
import type { Message } from './message-tree.ts';
import { completedTurns, recentTurns } from './turns.ts';
import { messageIn } from './wire.ts';

const message = (role: Message['role'], text: string, failed = false): Message => ({
	id: text,
	parentId: null,
	role,
	text,
	progress: [],
	failure: failed ? { code: 'x', message: 'x' } : null,
	pending: false,
	answeredAt: role === 'assistant' ? 0 : null
});

describe('completedTurns', () => {
	it('makes the turns of the test data in the protocol', () => {
		const testData =
			conversationsApi.components.schemas.EquityResearchQuestion.properties.turns['x-test-data'];
		const messages = testData.messages as SentConversation['messages'];

		expect(completedTurns(messages.map(messageIn))).toEqual(testData.turns as Turn[]);
	});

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

const pair = (question: string, answer: string): Turn[] => [
	{ role: 'user', content: question },
	{ role: 'assistant', content: answer }
];

describe('recentTurns', () => {
	it("leaves out the oldest turns past Brook's limit on characters", () => {
		const half = languageModelLimits.maxChars / 2;
		const turns = [
			...pair('one', 'a'.repeat(half)),
			...pair('two', 'b'.repeat(half)),
			...pair('three', 'answer three')
		];

		expect(recentTurns(turns, 'four', languageModelLimits)).toEqual(turns.slice(2));
	});

	it("leaves out the oldest turns past Brook's limit on messages, with the question", () => {
		const turns = Array.from({ length: languageModelLimits.maxMessages }, (_, i) =>
			pair(`q${i}`, `a${i}`)
		);
		const pairsThatFit = Math.floor((languageModelLimits.maxMessages - 1) / 2);

		expect(recentTurns(turns.flat(), 'next', languageModelLimits)).toEqual(
			turns.slice(-pairsThatFit).flat()
		);
	});

	it('keeps to the limits of the mode it is given', () => {
		const turns = Array.from({ length: equityResearchLimits.maxMessages }, (_, i) =>
			pair(`q${i}`, `a${i}`)
		);
		const pairsThatFit = Math.floor((equityResearchLimits.maxMessages - 1) / 2);

		expect(recentTurns(turns.flat(), 'next', equityResearchLimits)).toEqual(
			turns.slice(-pairsThatFit).flat()
		);
	});
});
