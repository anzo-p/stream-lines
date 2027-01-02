import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import conversationsApi from '../../../../protocol/conversations/conversations-api.v1.json';
import type { AnswerIds, ReplyUpdate, Turn } from '../brook/client.ts';
import { askEquityResearchAgent, stopEquityResearchAnswer } from '../brook/equity-research.ts';
import { askLanguageModel } from '../brook/language-model.ts';
import { succinctConversationTitle } from '../brook/titles.ts';
import { putConversation, type SentConversation } from '../brook/conversations.ts';
import { answerPatienceMs } from '../protocol/settings.ts';
import type { Conversation } from './store.svelte.ts';
import { messagesIn, toSent } from './wire.ts';
import { branchesOf, pathTo, type Message } from './message-tree.ts';

const session = vi.hoisted(() => ({ userId: 'user', signedIn: true, problem: '' }));
const endSession = vi.hoisted(() => vi.fn(() => Promise.resolve()));
vi.mock('../session/session.svelte.ts', () => ({
	freshAccessToken: () => Promise.resolve('token'),
	refresh: vi.fn(),
	requireAccessToken: async (signal: AbortSignal) => {
		await Promise.resolve();
		signal.throwIfAborted();
		return 'token';
	},
	session,
	signOut: endSession
}));
const titling = vi.hoisted(() => ({ fails: false }));
vi.mock('../brook/language-model.ts', () => ({
	askLanguageModel: vi.fn((turns: Turn[]) => [
		{ kind: 'text', text: `answer to ${turns.at(-1)?.content}` }
	])
}));
vi.mock('../brook/equity-research.ts', async (original) => ({
	...(await original<typeof import('../brook/equity-research.ts')>()),
	askEquityResearchAgent: vi.fn((prompt: string) => [
		{ kind: 'text', text: `answer to ${prompt}` }
	]),
	stopEquityResearchAnswer: vi.fn(() => Promise.resolve())
}));
vi.mock('../brook/titles.ts', () => ({
	succinctConversationTitle: vi.fn((question: string) =>
		titling.fails
			? Promise.reject(new Error('no title'))
			: Promise.resolve(question.split(' ').slice(0, 3).join(' '))
	)
}));

const brook = vi.hoisted(() => ({
	kept: new Map<string, unknown>(),
	failWith: null as string | null
}));
const kept = brook.kept as Map<string, SentConversation>;
const [friendsCopy] = conversationsApi.components.schemas.Conversation.examples.slice(
	1
) as SentConversation[];
const copiedByBrook = (copy = friendsCopy) => {
	kept.set(copy.id, structuredClone(copy));
	return structuredClone(copy);
};
vi.mock('../brook/conversations.ts', async (original) => {
	const { expectToFit } = await import('../testing/api-contract.ts');
	// Imported at each failure, so that the error is of the client in use after vi.resetModules.
	const fail = async (code: string) => {
		const { BrookError } = await import('../brook/client.ts');
		throw new BrookError({ code, message: code });
	};
	const saved = brook.kept as Map<string, SentConversation>;
	const reach = <T>(reply: () => T | Promise<T>) =>
		brook.failWith ? fail(brook.failWith) : Promise.resolve(reply());
	return {
		...(await original<typeof import('../brook/conversations.ts')>()),
		listConversations: vi.fn(() => reach(() => structuredClone([...saved.values()]))),
		getConversation: vi.fn((id: string) =>
			reach(() =>
				saved.has(id) ? structuredClone(saved.get(id)!) : fail('conversation_not_found')
			)
		),
		putConversation: vi.fn((sent: SentConversation) =>
			reach(() => {
				expectToFit('#/components/schemas/Conversation', sent);
				const version = saved.get(sent.id)?.version;
				if (version === undefined && sent.version > 0) return fail('conversation_not_found');
				if ((version ?? 0) !== sent.version) return fail('conversation_outdated');
				saved.set(sent.id, structuredClone({ ...sent, version: sent.version + 1 }));
				return sent.version + 1;
			})
		),
		deleteConversation: vi.fn((id: string) => reach(() => void saved.delete(id)))
	};
});

/** A browser with its own storage. Calling open again is a reload. */
function browser(stored = new Map<string, string>()) {
	const use = () =>
		vi.stubGlobal('localStorage', {
			getItem: (key: string) => stored.get(key) ?? null,
			setItem: (key: string, value: string) => void stored.set(key, value),
			removeItem: (key: string) => void stored.delete(key)
		});
	return {
		stored,
		open: async () => {
			use();
			vi.resetModules();
			const { conversations } = await import('./store.svelte.ts');
			conversations.newMode = 'language-model';
			return {
				conversations,
				/** Syncs, and so also waits for the saves before it. */
				sync: async () => {
					use();
					await conversations.sync();
				}
			};
		}
	};
}

const shown = (conversation: Conversation | SentConversation | null | undefined) =>
	conversation
		? pathTo(conversation.messages as Message[], conversation.shownMessageId).map((m) => m.text)
		: null;

function withTimesAsBridgeWritesThem(example: SentConversation): SentConversation {
	const sameTime = (time: string) => new Date(time).toISOString();
	return {
		...example,
		updatedAt: sameTime(example.updatedAt),
		messages: example.messages.map(({ answeredAt, ...message }) => ({
			...message,
			...(answeredAt ? { answeredAt: sameTime(answeredAt) } : {})
		}))
	};
}

beforeEach(() => {
	kept.clear();
	brook.failWith = null;
	titling.fails = false;
	vi.mocked(succinctConversationTitle).mockClear();
	session.userId = 'user';
	session.signedIn = true;
	session.problem = '';
});

describe('asking', () => {
	it('asks only a signed-in user, and tells the others to sign in', async () => {
		const { conversations } = await browser().open();
		session.signedIn = false;

		expect(conversations.ask('one')).toBe(false);
		expect(session.problem).toBe('Sign in to ask');
		expect(conversations.all).toEqual([]);

		session.signedIn = true;
		expect(conversations.ask('one')).toBe(true);
		await vi.waitFor(() => expect(shown(conversations.active)).toEqual(['one', 'answer to one']));
	});

	it('asks an edited question again with only the turns before it', async () => {
		const { conversations } = await browser().open();
		await conversations.send('one');
		await conversations.send('two');
		const question = conversations.active!.messages[2];

		await conversations.edit(question, 'two again');

		expect(vi.mocked(askLanguageModel).mock.lastCall?.[0]).toEqual([
			{ role: 'user', content: 'one' },
			{ role: 'assistant', content: 'answer to one' },
			{ role: 'user', content: 'two again' }
		]);
		expect(shown(conversations.active)).toEqual([
			'one',
			'answer to one',
			'two again',
			'answer to two again'
		]);

		await conversations.retry(conversations.active!.messages.at(-1)!);
		expect(branchesOf(conversations.active!.messages, question).map((m) => m.text)).toEqual([
			'two',
			'two again',
			'two again'
		]);

		conversations.showBranch(question, 0);
		expect(shown(conversations.active)?.at(-1)).toBe('answer to two');
		conversations.showBranch(question, 5);
		expect(shown(conversations.active)?.at(-1)).toBe('answer to two');
	});

	it('gives only a new conversation an address', async () => {
		const { conversations } = await browser().open();
		const goTo = vi.fn();
		conversations.addressNewConversationsWith(goTo);

		await conversations.send('one');
		await conversations.send('two');

		expect(goTo.mock.calls).toEqual([[conversations.activeId]]);
	});

	it('asks the equity research agent with the turns before the question', async () => {
		const { conversations } = await browser().open();
		conversations.newMode = 'equity-research';
		await conversations.send('How did Apple do in November?');
		await conversations.send('And in October?');

		expect(
			vi.mocked(askEquityResearchAgent).mock.calls.map(([prompt, turns]) => [prompt, turns])
		).toEqual([
			['How did Apple do in November?', []],
			[
				'And in October?',
				[
					{ role: 'user', content: 'How did Apple do in November?' },
					{ role: 'assistant', content: 'answer to How did Apple do in November?' }
				]
			]
		]);
	});

	it('asks in the mode chosen for each conversation, and starts the next in the last choice', async () => {
		const { conversations, sync } = await browser().open();
		conversations.newMode = 'equity-research';
		const modesAsked = () => vi.mocked(askEquityResearchAgent).mock.calls.map((call) => call[3]);
		vi.mocked(askEquityResearchAgent).mockClear();

		expect(conversations.equityResearchGuidance).toBe('guided');
		await conversations.send('How did Apple do in November?');
		const first = conversations.active!;
		conversations.chooseEquityResearchGuidance('exploratory');
		await conversations.send('And in October?');
		conversations.open(null);
		expect(conversations.equityResearchGuidance).toBe('exploratory');
		await conversations.send('How did Microsoft do?');
		conversations.open(first.id);
		conversations.chooseEquityResearchGuidance('guided');
		conversations.open(null);
		await sync();

		expect(modesAsked()).toEqual(['guided', 'exploratory', 'exploratory']);
		expect(conversations.equityResearchGuidance).toBe('guided');
		expect([...kept.values()].map((saved) => [saved.title, saved.equityResearchGuidance])).toEqual(
			expect.arrayContaining([
				['How did Apple do in November?', 'guided'],
				['How did Microsoft do?', 'exploratory']
			])
		);
	});

	it('keeps with the answer the mode that Tug answered in', async () => {
		const { conversations, sync } = await browser().open();
		conversations.newMode = 'equity-research';
		vi.mocked(askEquityResearchAgent).mockImplementationOnce(async function* () {
			await Promise.resolve();
			yield { kind: 'guidance', guidance: 'exploratory' };
			yield { kind: 'text', text: 'Up 4%' };
		});

		await conversations.send('How did Apple do in November?');
		await sync();

		const [, answer] = conversations.active!.messages;
		expect(answer.guidance).toBe('exploratory');
		expect(kept.get(conversations.activeId!)?.messages[1].guidance).toBe('exploratory');
	});

	it('opens only conversations that exist', async () => {
		const { conversations } = await browser().open();
		await conversations.send('one');
		const id = conversations.activeId;

		conversations.open('no-such-conversation');
		expect(conversations.active).toBeNull();
		conversations.open(id);
		expect(conversations.active?.id).toBe(id);
	});
});

/** Adds an answer as Brook does, and returns the conversation's new version. */
function brookAnswers({ conversationId, questionId, answerId }: AnswerIds): number {
	const saved = kept.get(conversationId)!;
	saved.messages.push({
		id: answerId,
		parentId: questionId,
		role: 'assistant',
		text: 'answer by Brook'
	});
	if (saved.shownMessageId === questionId) saved.shownMessageId = answerId;
	return ++saved.version;
}

function heldAnswer(mode: Conversation['mode'] = 'language-model') {
	let answerIds: AnswerIds | undefined;
	let go: (then: 'finish' | 'lose connection') => void;
	const decided = new Promise<'finish' | 'lose connection'>((resolve) => (go = resolve));
	async function* answer(to: AnswerIds): AsyncGenerator<ReplyUpdate> {
		answerIds = to;
		yield { kind: 'text', text: 'answer' };
		if ((await decided) === 'lose connection') throw new TypeError('network error');
		yield { kind: 'text', text: ' by Brook' };
		yield { kind: 'saved', conversationVersion: brookAnswers(to) };
	}
	if (mode === 'language-model') {
		vi.mocked(askLanguageModel).mockImplementationOnce((_turns, to) => answer(to));
	} else {
		vi.mocked(askEquityResearchAgent).mockImplementationOnce(
			(_prompt, _turns, _model, _guidance, to) => answer(to)
		);
	}
	return {
		asked: () => vi.waitFor(() => expect(kept.get(answerIds!.conversationId)?.version).toBe(1)),
		answerIds: () => answerIds!,
		go: (then: 'finish' | 'lose connection') => go(then)
	};
}

describe('answers that Brook saves', () => {
	afterEach(() => void vi.useRealTimers());

	it('saves the question while the answer is on its way, and the answer only once', async () => {
		const { conversations, sync } = await browser().open();
		const held = heldAnswer();
		const sending = conversations.send('one');
		await held.asked();
		expect(shown(kept.get(held.answerIds().conversationId))).toEqual(['one']);
		vi.mocked(putConversation).mockClear();

		held.go('finish');
		await sending;
		await sync();

		expect(shown(conversations.active)).toEqual(['one', 'answer by Brook']);
		expect(conversations.active).toMatchObject({ version: 2, needsSaving: false });
		expect(putConversation).not.toHaveBeenCalled();
	});

	it('shows an answer that Brook finished after the page was reloaded', async () => {
		const a = browser();
		const first = await a.open();
		const held = heldAnswer();
		void first.conversations.send('one');
		await held.asked();

		const again = await a.open();
		await again.sync();
		vi.useFakeTimers();
		again.conversations.open(held.answerIds().conversationId);
		await vi.advanceTimersByTimeAsync(1000);
		expect(again.conversations.waiting).toBe(true);
		expect(again.conversations.busy).toBe(true);
		expect(shown(again.conversations.active)).toEqual(['one']);

		brookAnswers(held.answerIds());
		await vi.advanceTimersByTimeAsync(5000);
		expect(again.conversations.waiting).toBe(false);
		expect(shown(again.conversations.active)).toEqual(['one', 'answer by Brook']);
	});

	it('waits for the answer when the connection breaks in the middle of it', async () => {
		const { conversations } = await browser().open();
		const held = heldAnswer();
		const sending = conversations.send('one');
		await held.asked();
		await vi.waitFor(() => expect(conversations.active?.version).toBe(1));
		brookAnswers(held.answerIds());

		held.go('lose connection');
		await sending;

		await vi.waitFor(() => expect(shown(conversations.active)).toEqual(['one', 'answer by Brook']));
		expect(conversations.active?.messages[1].failure).toBeNull();
	});

	it('does not give up on an answer while Brook cannot be reached', async () => {
		const a = browser();
		const first = await a.open();
		const held = heldAnswer();
		void first.conversations.send('one');
		await held.asked();
		const again = await a.open();
		await again.sync();
		brookAnswers(held.answerIds());
		brook.failWith = 'network';
		vi.useFakeTimers({ now: Date.now() + 2 * answerPatienceMs });
		again.conversations.open(held.answerIds().conversationId);
		await vi.advanceTimersByTimeAsync(1000);
		expect(shown(again.conversations.active)).toEqual(['one']);

		brook.failWith = null;
		await vi.advanceTimersByTimeAsync(5000);
		expect(shown(again.conversations.active)).toEqual(['one', 'answer by Brook']);
	});

	it('stops waiting when the user says so, or when the answer is too late', async () => {
		for (const [endWaiting, code] of [
			['stop', 'stopped'],
			['too late', 'no_answer']
		]) {
			kept.clear();
			const a = browser();
			const first = await a.open();
			const held = heldAnswer();
			void first.conversations.send('one');
			await held.asked();
			const id = held.answerIds().conversationId;
			if (endWaiting === 'too late') {
				kept.get(id)!.updatedAt = new Date(Date.now() - answerPatienceMs - 1000).toISOString();
			}

			const again = await browser().open();
			await again.sync();
			again.conversations.open(id);
			if (endWaiting === 'stop') {
				await vi.waitFor(() => expect(again.conversations.waiting).toBe(true));
				await vi.waitFor(() => expect(again.conversations.active?.messages).toHaveLength(1));
				again.conversations.stop();
			}

			await vi.waitFor(() => expect(kept.get(id)?.messages.at(-1)?.failure?.code).toBe(code));
			expect(again.conversations.busy).toBe(false);
		}
		expect(stopEquityResearchAnswer).not.toHaveBeenCalled();
	});

	it('has Tug stop working on the answer that the user stops, also one that Brook was to save', async () => {
		for (const whileWaiting of [false, true]) {
			vi.mocked(stopEquityResearchAnswer).mockClear();
			const a = browser();
			const first = await a.open();
			first.conversations.newMode = 'equity-research';
			const held = heldAnswer('equity-research');
			void first.conversations.send('How did Apple do in November?');
			await held.asked();

			if (whileWaiting) {
				const again = await a.open();
				await again.sync();
				again.conversations.open(held.answerIds().conversationId);
				await vi.waitFor(() => expect(again.conversations.waiting).toBe(true));
				again.conversations.stop();
			} else {
				first.conversations.stop();
			}

			await vi.waitFor(() =>
				expect(vi.mocked(stopEquityResearchAnswer).mock.calls.map(([id]) => id)).toEqual([
					held.answerIds().questionId
				])
			);
		}
	});
});

describe('syncing', () => {
	it('sends and reads the examples of the protocol unchanged', () => {
		const examples = conversationsApi.components.schemas.Conversation
			.examples as SentConversation[];
		for (const example of examples) {
			const { updatedAt, listPosition, ...rest } = example;

			const sent = toSent({
				...rest,
				messages: messagesIn(example),
				updatedAt: Date.parse(updatedAt),
				listPosition: listPosition!,
				needsLoading: false,
				needsSaving: false
			});

			expect(sent).toEqual(withTimesAsBridgeWritesThem(example));
		}
	});

	it('shows a conversation in another browser, and loads it when opened', async () => {
		const first = await browser().open();
		await first.conversations.send('one');
		await first.sync();

		const second = await browser().open();
		await second.sync();
		const [listed] = second.conversations.all;
		expect(listed).toMatchObject({ title: 'one', messages: [], needsLoading: true });

		second.conversations.open(listed.id);
		await vi.waitFor(() => expect(shown(listed)).toEqual(['one', 'answer to one']));
	});

	it('keeps what both browsers added to the same conversation', async () => {
		const [a, b] = [browser(), browser()];
		const first = await a.open();
		await first.conversations.send('one');
		await first.sync();
		const id = first.conversations.activeId!;
		const second = await b.open();
		await second.sync();
		second.conversations.open(id);
		await vi.waitFor(() => expect(second.conversations.active?.messages).toHaveLength(2));
		await second.conversations.send('from the second');
		await second.sync();

		const firstAgain = await a.open();
		firstAgain.conversations.open(id);
		await firstAgain.conversations.send('from the first');
		await firstAgain.sync();

		const saved = kept.get(id)!;
		expect(saved.messages.map(({ text }) => text)).toEqual([
			'one',
			'answer to one',
			'from the second',
			'answer to from the second',
			'from the first',
			'answer to from the first'
		]);
		expect(shown(saved)?.at(-1)).toBe('answer to from the first');
		expect(firstAgain.conversations.syncProblem).toBe('');
	});

	it('deletes everywhere, also when Brook could not be reached at first', async () => {
		const a = browser();
		const first = await a.open();
		await first.conversations.send('one');
		await first.sync();
		const other = browser(new Map(a.stored));
		brook.failWith = 'network';
		first.conversations.remove(first.conversations.activeId!);
		await first.sync();
		expect(kept.size).toBe(1);
		expect(first.conversations.syncProblem).not.toBe('');

		brook.failWith = null;
		const again = await a.open();
		await again.sync();
		expect(again.conversations.all).toEqual([]);
		expect(kept.size).toBe(0);

		const second = await other.open();
		expect(second.conversations.all).toHaveLength(1);
		await second.sync();
		expect(second.conversations.all).toEqual([]);
	});

	it('keeps an unsaved answer, and saves it later', async () => {
		const a = browser();
		const first = await a.open();
		brook.failWith = 'busy';
		await first.conversations.send('one');
		await first.sync();
		expect(kept.size).toBe(0);

		brook.failWith = null;
		const again = await a.open();
		await again.sync();

		expect(shown([...kept.values()][0])).toEqual(['one', 'answer to one']);
	});

	it('keeps a conversation that was deleted elsewhere but continued here', async () => {
		const { conversations, sync } = await browser().open();
		await conversations.send('one');
		await sync();
		kept.clear();

		await conversations.send('two');
		await sync();

		expect(shown([...kept.values()][0])).toHaveLength(4);
	});

	it("never mixes one user's conversations with another's", async () => {
		const a = browser();
		const first = await a.open();
		brook.failWith = 'busy';
		await first.conversations.send('private');
		await first.sync();

		brook.failWith = null;
		session.userId = 'another user';
		const next = await a.open();
		await next.sync();

		expect(next.conversations.all).toEqual([]);
		expect(kept.size).toBe(0);
	});

	it('tells whether a missing conversation was deleted here, is not in Brook, or is not known yet', async () => {
		const { conversations, sync } = await browser().open();
		expect(conversations.whyMissing('elsewhere')).toBe('not known yet');

		brook.failWith = 'unreachable';
		await sync();
		expect(conversations.firstSyncDone).toBe(true);
		expect(conversations.whyMissing('elsewhere')).toBe('not known yet');

		brook.failWith = null;
		await sync();
		expect(conversations.whyMissing('elsewhere')).toBe('not in Brook');

		await conversations.send('one');
		const [{ id }] = conversations.all;
		conversations.remove(id);
		expect(conversations.whyMissing(id)).toBe('deleted here');
	});

	it('leaves nothing behind when signing out during a sync', async () => {
		const a = browser();
		const { conversations } = await a.open();
		await conversations.send('one');
		const syncing = conversations.sync();

		conversations.signOut();
		await syncing;

		expect(conversations.all).toEqual([]);
		expect([...a.stored.keys()]).toEqual([]);
		expect(endSession).toHaveBeenCalledOnce();
	});

	it('says which conversation is too long to save, while it stays unsaved', async () => {
		const { conversations, sync } = await browser().open();
		brook.failWith = 'conversation_too_long';
		await conversations.send('one');
		await vi.waitFor(() => expect(conversations.syncProblem).toContain('“one” is too long'));
		brook.failWith = null;

		conversations.open(null);
		await conversations.send('two');
		await sync();

		expect(conversations.syncProblem).toContain('“one” is too long');
		expect([...kept.values()].map(({ title }) => title)).toEqual(['two']);
	});
});

describe('answers that others share', () => {
	it('takes the copy Brook saved as it is, marked with who shared it, until the user asks in it', async () => {
		const { conversations, sync } = await browser().open();

		conversations.addSaved(copiedByBrook());
		conversations.addSaved(copiedByBrook());
		await sync();

		expect(conversations.sharedWithYou.map(({ id }) => id)).toEqual([friendsCopy.id]);
		expect(conversations.all).toHaveLength(1);
		expect(kept.get(friendsCopy.id)).toEqual(friendsCopy);

		conversations.open(friendsCopy.id);
		await conversations.send('And in December?');
		await sync();

		const [, turns] = vi.mocked(askEquityResearchAgent).mock.calls.at(-1)!;
		expect(turns.map(({ content }) => content)).toEqual(shown(friendsCopy));
		expect(conversations.active?.sharedBy).toBeUndefined();
		expect(kept.get(friendsCopy.id)?.sharedBy).toBeUndefined();
		expect(shown(kept.get(friendsCopy.id))?.slice(2)).toEqual([
			'And in December?',
			'answer to And in December?'
		]);
	});

	it('drops a model that Bridge does not offer', async () => {
		const { conversations } = await browser().open();

		conversations.addSaved(copiedByBrook({ ...friendsCopy, equityResearchModel: 'opus' }));

		expect(conversations.all[0].equityResearchModel).toBeUndefined();
	});

	it('keeps a copy again that the user deleted before Brook heard of it', async () => {
		const { conversations, sync } = await browser().open();
		conversations.addSaved(copiedByBrook());
		brook.failWith = 'brook_unavailable';
		conversations.remove(friendsCopy.id);
		await vi.waitFor(() => expect(conversations.syncProblem).not.toBe(''));
		brook.failWith = null;

		conversations.addSaved(copiedByBrook());
		await sync();

		expect(conversations.all.map(({ id }) => id)).toEqual([friendsCopy.id]);
		expect(kept.has(friendsCopy.id)).toBe(true);
	});

	it('shows the mark in other browsers, and takes it away there once the user asks', async () => {
		const [a, b] = [browser(), browser()];
		const first = await a.open();
		first.conversations.addSaved(copiedByBrook());
		await first.sync();

		const second = await b.open();
		await second.sync();
		expect(second.conversations.all[0].sharedBy).toBe(friendsCopy.sharedBy);

		first.conversations.open(friendsCopy.id);
		await first.conversations.retry(first.conversations.active!.messages[1]);
		await first.sync();
		await second.sync();

		expect(second.conversations.all[0].sharedBy).toBeUndefined();
	});
});

describe('ordering the list', () => {
	const titles = (listed: Conversation[]) => listed.map(({ title }) => title);
	const idOf = (conversations: { all: Conversation[] }, title: string) =>
		conversations.all.find((conversation) => conversation.title === title)!.id;

	async function withThree(place = browser()) {
		const opened = await place.open();
		for (const prompt of ['one', 'two', 'three']) {
			opened.conversations.open(null);
			await opened.conversations.send(prompt);
		}
		return opened;
	}

	it('starts new conversations at the top, and keeps the order dragged in every browser', async () => {
		const first = await withThree();
		const { conversations } = first;
		expect(titles(conversations.yours)).toEqual(['three', 'two', 'one']);

		await conversations.move(idOf(conversations, 'one'), idOf(conversations, 'three'), 'above');
		await first.sync();
		expect(titles(conversations.yours)).toEqual(['one', 'three', 'two']);

		const second = await browser().open();
		await second.sync();
		expect(titles(second.conversations.yours)).toEqual(['one', 'three', 'two']);
	});

	it('keeps each kind in an order of its own, and never moves a conversation among the other kind', async () => {
		const { conversations } = await withThree();
		conversations.open(null);
		conversations.newMode = 'equity-research';
		await conversations.send('research');
		const research = idOf(conversations, 'research');

		await conversations.move(research, idOf(conversations, 'one'), 'below');
		await conversations.move(idOf(conversations, 'one'), research, 'above');
		expect(titles(conversations.yours)).toEqual(['research', 'three', 'two', 'one']);

		await conversations.move(idOf(conversations, 'one'), idOf(conversations, 'three'), 'above');
		expect(titles(conversations.yoursIn('language-model'))).toEqual(['one', 'three', 'two']);
		expect(titles(conversations.yoursIn('equity-research'))).toEqual(['research']);
	});

	it('keeps a conversation in its place when the user asks more in it', async () => {
		const { conversations } = await withThree();

		conversations.open(idOf(conversations, 'one'));
		await conversations.send('more');

		expect(titles(conversations.yours)).toEqual(['three', 'two', 'one']);
	});

	it('loads a conversation that this browser lacks before it saves its new place', async () => {
		const first = await withThree();
		await first.sync();
		const second = await browser().open();
		await second.sync();
		const { conversations } = second;

		await conversations.move(idOf(conversations, 'one'), idOf(conversations, 'three'), 'above');
		await second.sync();
		await first.sync();

		const moved = conversations.all.find(({ title }) => title === 'one');
		expect(shown(moved)).toEqual(['one', 'answer to one']);
		expect(titles(conversations.yours)).toEqual(['one', 'three', 'two']);
		expect(titles(first.conversations.yours)).toEqual(['one', 'three', 'two']);
	});

	it('never moves a shared conversation, and lists it at the top once the user asks in it', async () => {
		const { conversations } = await withThree();
		conversations.addSaved(copiedByBrook());
		const own = idOf(conversations, 'two');

		await conversations.move(friendsCopy.id, own, 'above');
		await conversations.move(own, friendsCopy.id, 'above');
		expect(titles(conversations.yours)).toEqual(['three', 'two', 'one']);
		expect(conversations.sharedWithYou.map(({ id }) => id)).toEqual([friendsCopy.id]);

		conversations.open(friendsCopy.id);
		await conversations.send('And in December?');
		expect(conversations.yours[0].id).toBe(friendsCopy.id);
		expect(conversations.sharedWithYou).toEqual([]);
	});

	it('lists conversations stored before list positions newest first', async () => {
		const place = browser();
		const { conversations, sync } = await place.open();
		for (const prompt of ['one', 'two']) {
			conversations.open(null);
			await conversations.send(prompt);
		}
		await sync();
		const key = 'bridge.conversations.v3';
		const stored = JSON.parse(place.stored.get(key)!) as Record<string, unknown>[];
		for (const conversation of stored) {
			delete conversation.listPosition;
			conversation.updatedAt = conversation.title === 'one' ? 2000 : 1000;
		}
		place.stored.set(key, JSON.stringify(stored));

		const reopened = await place.open();

		expect(titles(reopened.conversations.yours)).toEqual(['one', 'two']);
	});
});

describe('titles', () => {
	const question = 'Which three companies pulled the index down the most in regular hours?';

	it('gives a new conversation the title from Brook, in every browser', async () => {
		const first = await browser().open();
		await first.conversations.send(question);
		await vi.waitFor(() => expect(first.conversations.active?.title).toBe('Which three companies'));
		await first.sync();

		const second = await browser().open();
		await second.sync();

		expect(vi.mocked(succinctConversationTitle).mock.calls.map(([asked]) => asked)).toEqual([
			question
		]);
		expect(second.conversations.all[0].title).toBe('Which three companies');
	});

	it('keeps a short question as its title, without asking Brook', async () => {
		const { conversations } = await browser().open();
		await conversations.send('What is a stock index?');

		expect(conversations.active?.title).toBe('What is a stock index?');
		expect(succinctConversationTitle).not.toHaveBeenCalled();
	});

	it('keeps the question, cut to fit, when Brook gives no title', async () => {
		titling.fails = true;
		const { conversations } = await browser().open();
		await conversations.send(question);

		expect(conversations.active?.title).toMatch(/^Which three companies pulled .*…$/);
	});
});
