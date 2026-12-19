import { afterEach, describe, expect, it, vi } from 'vitest';
import {
	branchesAt,
	branchOff,
	completedTurns,
	conversations,
	recentTurns,
	storeFitting,
	switchBranch,
	withCurrentNames,
	type Conversation,
	type Message
} from './conversations.svelte.ts';
import { askBedrockConverseStreamChat, type ChatTurn } from './brook/client.ts';
import { chatLimits } from './conversation.ts';

vi.mock('./session.svelte.ts', () => ({
	freshAccessToken: () => Promise.resolve('token'),
	refresh: vi.fn()
}));
vi.mock('./brook/client.ts', async (original) => ({
	...(await original<typeof import('./brook/client.ts')>()),
	askBedrockConverseStreamChat: vi.fn((turns: ChatTurn[]) => [
		{ kind: 'text', text: `answer to ${turns.at(-1)?.content}` }
	])
}));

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

describe('branches', () => {
	const texts = (messages: Message[]) => messages.map((m) => m.text);
	const asked = (...texts: string[]) =>
		texts.flatMap((text) => [message('user', text), message('assistant', `answer ${text}`)]);

	it('keeps what an edit replaced, with what followed it, as the earlier branch', () => {
		const conversation = { shownMessages: asked('one', 'two', 'three'), branchPoints: {} };

		branchOff(conversation, 2, asked('two again'));

		expect(texts(conversation.shownMessages)).toEqual([
			'one',
			'answer one',
			'two again',
			'answer two again'
		]);
		expect(branchesAt(conversation, 2)).toEqual({ shownBranchIndex: 1, branchCount: 2 });

		switchBranch(conversation, 2, 0);

		expect(texts(conversation.shownMessages)).toEqual(texts(asked('one', 'two', 'three')));
		expect(branchesAt(conversation, 2)).toEqual({ shownBranchIndex: 0, branchCount: 2 });
	});

	it('adds a new branch last, whichever branch was on screen', () => {
		const conversation = { shownMessages: asked('v1'), branchPoints: {} };
		branchOff(conversation, 0, asked('v2'));
		switchBranch(conversation, 0, 0);

		branchOff(conversation, 0, asked('v3'));

		expect(branchesAt(conversation, 0)).toEqual({ shownBranchIndex: 2, branchCount: 3 });
		const shownEach = [0, 1, 2].map((branchIndex) => {
			switchBranch(conversation, 0, branchIndex);
			return conversation.shownMessages[0].text;
		});
		expect(shownEach).toEqual(['v1', 'v2', 'v3']);
	});

	it('keeps the branches of a later question inside an earlier branch', () => {
		const conversation = { shownMessages: asked('one', 'two'), branchPoints: {} };
		branchOff(conversation, 2, asked('two again'));
		branchOff(conversation, 0, asked('one again'));

		switchBranch(conversation, 0, 0);

		expect(texts(conversation.shownMessages)).toEqual(texts(asked('one', 'two again')));
		expect(branchesAt(conversation, 2)).toEqual({ shownBranchIndex: 1, branchCount: 2 });
	});

	it('ignores a branch that does not exist', () => {
		const conversation = { shownMessages: asked('one'), branchPoints: {} };
		branchOff(conversation, 0, asked('one again'));

		switchBranch(conversation, 0, 5);
		switchBranch(conversation, 2, 0);

		expect(texts(conversation.shownMessages)).toEqual(texts(asked('one again')));
		expect(branchesAt(conversation, 2)).toBeNull();
	});
});

describe('conversations', () => {
	const stored = new Map<string, string>();
	afterEach(() => vi.unstubAllGlobals());

	it('asks an edited question again with only the turns before it', async () => {
		vi.stubGlobal('localStorage', {
			setItem: (key: string, value: string) => void stored.set(key, value),
			removeItem: (key: string) => void stored.delete(key)
		});
		conversations.newMode = 'chat';
		await conversations.send('one');
		await conversations.send('two');

		await conversations.edit(2, 'two again');

		expect(vi.mocked(askBedrockConverseStreamChat).mock.lastCall?.[0]).toEqual([
			{ role: 'user', content: 'one' },
			{ role: 'assistant', content: 'answer to one' },
			{ role: 'user', content: 'two again' }
		]);
		expect(conversations.active?.shownMessages.map((m) => m.text)).toEqual([
			'one',
			'answer to one',
			'two again',
			'answer to two again'
		]);

		await conversations.retry(3);
		const openId = conversations.activeId;

		conversations.open('no-such-conversation');
		expect(conversations.active).toBeNull();
		conversations.open(openId);
		expect(conversations.active?.id).toBe(openId);

		expect(branchesAt(conversations.active!, 2)).toEqual({ shownBranchIndex: 2, branchCount: 3 });
		expect(
			(JSON.parse(stored.get('bridge.conversations.v1') ?? '[]') as Conversation[])[0].branchPoints
		).toBeTruthy();
	});
});

describe('withCurrentNames', () => {
	const saved = { id: 'a', title: 'a', mode: 'market-data' as const, updatedAt: 1 };

	it('reads conversations saved under the earlier names', () => {
		const messages = [message('user', 'one'), message('assistant', 'answer one')];

		expect(withCurrentNames({ ...saved, model: 'nova', messages })).toEqual({
			...saved,
			tugModel: 'nova',
			shownMessages: messages,
			branchPoints: {}
		});
		expect(withCurrentNames({ ...saved, model: '', messages: [] })).toEqual({
			...saved,
			tugModel: undefined,
			shownMessages: [],
			branchPoints: {}
		});
	});
});
