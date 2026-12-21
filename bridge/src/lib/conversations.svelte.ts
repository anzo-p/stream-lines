import {
	askLanguageModel,
	askEquityResearchAgent,
	BrookError,
	type BrookFailure,
	type Turn
} from './brook/client.ts';
import {
	deleteConversation,
	getConversation,
	listConversations,
	messagesIn,
	putConversation,
	toSent,
	withoutPending,
	type ConversationSummary,
	type SentConversation
} from './brook/conversations.ts';
import { answerPatienceMs, languageModelLimits } from './conversation.ts';
import {
	branchesOf,
	endAnswer,
	mergeMessages,
	newestEndAfter,
	newMessage,
	pathTo,
	stoppedByUser,
	unansweredQuestion,
	type Message
} from './message-tree.ts';
import { freshAccessToken, refresh, session } from './session.svelte.ts';

export type Mode = 'language-model' | 'equity-research';

export type Conversation = {
	id: string;
	title: string;
	mode: Mode;
	equityResearchModel?: string;
	messages: Message[];
	shownMessageId: string;
	updatedAt: number;
	/** The version that Brook gave this copy. 0 until Brook has it. */
	version: number;
	needsLoading: boolean;
	needsSaving: boolean;
};

const storageKey = 'bridge.conversations.v3';
const deletedKey = 'bridge.deletedConversations';
const ownerKey = 'bridge.conversationsOwner';
const titleLength = 60;
const saveAttempts = 3;
const checkForAnswerEveryMs = 5000;

class Conversations {
	all = $state<Conversation[]>(load());
	activeId = $state<string | null>(null);
	#isAnswering = $state(false);
	#waitingForId = $state<string | null>(null);
	/** For the next new conversation. */
	newMode = $state<Mode>('equity-research');
	newEquityResearchModel = $state<string | undefined>(undefined);
	firstSyncDone = $state(false);
	syncProblem = $state('');
	#answering: AbortController | null = null;
	#waiting: AbortController | null = null;
	#syncing = new AbortController();
	#writes = Promise.resolve();
	#loading = new Set<string>();
	#tooLong = new Set<string>();

	get active(): Conversation | null {
		return this.all.find((conversation) => conversation.id === this.activeId) ?? null;
	}

	/** Whether the open conversation waits for an answer that Brook will save. */
	get waiting(): boolean {
		return this.#waitingForId !== null && this.#waitingForId === this.activeId;
	}

	get busy(): boolean {
		return this.#isAnswering || this.waiting;
	}

	get mode(): Mode {
		return this.active ? this.active.mode : this.newMode;
	}

	get equityResearchModel(): string | undefined {
		return this.active ? this.active.equityResearchModel : this.newEquityResearchModel;
	}

	chooseEquityResearchModel(equityResearchModel: string | undefined) {
		if (this.active) {
			this.active.equityResearchModel = equityResearchModel;
			this.#changed(this.active);
		} else {
			this.newEquityResearchModel = equityResearchModel;
		}
	}

	open(id: string | null) {
		this.activeId = this.all.some((conversation) => conversation.id === id) ? id : null;
		void this.#loadActive().then(() => this.#waitForAnswer());
	}

	remove(id: string) {
		if (this.#isAnswering && this.activeId === id) return;
		this.all = this.all.filter((conversation) => conversation.id !== id);
		if (this.activeId === id) this.activeId = null;
		storeDeletedIds([...deletedIds(), id]);
		this.#store();
		void this.#write((signal) => this.#deleteFromBrook(signal));
	}

	stop() {
		this.#answering?.abort();
		if (this.waiting && this.active) {
			this.#stopWaiting();
			this.#endWithFailure(this.active, { code: stoppedByUser, message: 'Stopped' });
		}
	}

	forgetAll() {
		this.#answering?.abort();
		this.#stopWaiting();
		this.#syncing.abort();
		this.#syncing = new AbortController();
		this.#writes = Promise.resolve();
		this.#clear();
		this.firstSyncDone = false;
		this.syncProblem = '';
	}

	/** Reports its failures in the reply, and never rejects. The same goes for edit and retry. */
	async send(prompt: string) {
		if (this.busy) return;
		const conversation = this.active ?? this.#create(prompt);
		this.#endWithFailure(conversation, noAnswer);
		await this.#ask(conversation, conversation.shownMessageId || null, prompt);
	}

	async edit(question: Message, prompt: string) {
		if (this.busy || !this.active) return;
		await this.#ask(this.active, question.parentId, prompt);
	}

	async retry(answer: Message) {
		const question = this.active?.messages.find(({ id }) => id === answer.parentId);
		if (question) await this.edit(question, question.text);
	}

	showBranch(question: Message, branchIndex: number) {
		const conversation = this.active;
		if (this.busy || !conversation) return;
		const branch = branchesOf(conversation.messages, question)[branchIndex];
		if (!branch) return;
		conversation.shownMessageId = newestEndAfter(conversation.messages, branch).id;
		this.#changed(conversation);
		void this.#waitForAnswer();
	}

	/** Brings this browser and Brook up to date with each other. */
	sync(): Promise<void> {
		return this.#write(async (signal) => {
			try {
				this.#keepOnlyThisUsers();
				await this.#deleteFromBrook(signal);
				this.#compareWith(await listConversations(await accessToken(signal), signal));
			} finally {
				if (!signal.aborted) this.firstSyncDone = true;
			}
			void this.#loadActive().then(() => this.#waitForAnswer());
			await this.#saveToBrook(signal);
		});
	}

	async #ask(conversation: Conversation, parentId: string | null, prompt: string) {
		const asked = newMessage('user', prompt, parentId);
		const history = completedTurns(pathTo(conversation.messages, parentId));
		conversation.messages.push(asked, newMessage('assistant', '', asked.id, true));
		// The copy that $state watches, so that changes show on screen.
		const reply = conversation.messages[conversation.messages.length - 1];
		conversation.shownMessageId = reply.id;
		const controller = new AbortController();
		this.#answering = controller;
		this.#isAnswering = true;
		conversation.updatedAt = Date.now();
		this.#changed(conversation);
		const answerIds = {
			conversationId: conversation.id,
			questionId: asked.id,
			answerId: reply.id
		};
		let savedVersion: number | null = null;
		let replyBegan = false;
		let lostMidReply = false;
		try {
			const token = await freshAccessToken();
			const updates =
				conversation.mode === 'language-model'
					? askLanguageModel(
							[...recentTurns(history, prompt), { role: 'user', content: prompt }],
							answerIds,
							token,
							controller.signal
						)
					: askEquityResearchAgent(
							prompt,
							conversation.equityResearchModel,
							answerIds,
							token,
							controller.signal
						);
			for await (const update of updates) {
				replyBegan = true;
				if (update.kind === 'progress') reply.progress.push(update.message);
				else if (update.kind === 'text') reply.text += update.text;
				else savedVersion = update.conversationVersion;
			}
		} catch (error) {
			lostMidReply =
				!controller.signal.aborted &&
				(error instanceof BrookError
					? ['incomplete', 'silent'].includes(error.failure.code)
					: replyBegan);
			reply.failure = controller.signal.aborted
				? { code: stoppedByUser, message: 'Stopped' }
				: error instanceof BrookError
					? error.failure
					: { code: 'network', message: 'Could not reach Brook' };
		} finally {
			this.#isAnswering = false;
			this.#answering = null;
			const signedOutMeanwhile = !this.all.includes(conversation);
			const questionIsSaved = conversation.version > 0 && !conversation.needsSaving;
			const nothingElseSaved = savedVersion === conversation.version + 1;
			if (signedOutMeanwhile) {
				endAnswer(reply);
			} else if (lostMidReply && questionIsSaved) {
				Object.assign(conversation, withoutPending(conversation));
				this.#store();
				void this.#waitForAnswer();
			} else {
				endAnswer(reply);
				conversation.updatedAt = Date.now();
				if (savedVersion !== null && questionIsSaved && nothingElseSaved) {
					conversation.version = savedVersion;
					this.#store();
				} else {
					this.#changed(conversation);
				}
			}
		}
		if (reply.failure?.code === 'unauthorized') await refresh();
	}

	async #waitForAnswer() {
		const conversation = this.active;
		if (!conversation || !session.signedIn || this.#isAnswering || this.waiting) return;
		if (!unansweredIn(conversation)) return;
		this.#waiting?.abort();
		const waiting = new AbortController();
		this.#waiting = waiting;
		this.#waitingForId = conversation.id;
		const stillWaits = () => !waiting.signal.aborted && this.active === conversation;
		while (stillWaits()) {
			conversation.needsLoading = true;
			await this.#loadActive();
			if (!stillWaits() || !unansweredIn(conversation)) break;
			const brookReplied = !conversation.needsLoading;
			if (brookReplied && Date.now() > conversation.updatedAt + answerPatienceMs) {
				this.#endWithFailure(conversation, noAnswer);
				break;
			}
			await new Promise((resolve) => setTimeout(resolve, checkForAnswerEveryMs));
		}
		if (this.#waiting === waiting) this.#waitingForId = null;
	}

	#stopWaiting() {
		this.#waiting?.abort();
		this.#waitingForId = null;
	}

	#endWithFailure(conversation: Conversation, failure: BrookFailure) {
		const question = unansweredIn(conversation);
		if (!question) return;
		const answer = { ...newMessage('assistant', '', question.id), failure };
		conversation.messages.push(answer);
		conversation.shownMessageId = answer.id;
		this.#changed(conversation);
	}

	#changed(conversation: Conversation) {
		conversation.needsSaving = true;
		this.#store();
		void this.#write((signal) => this.#saveToBrook(signal));
	}

	/** One at a time, so that a save and a delete reach Brook in the order they were made. */
	#write(write: (signal: AbortSignal) => Promise<void>): Promise<void> {
		const { signal } = this.#syncing;
		this.#writes = this.#writes.then(async () => {
			if (signal.aborted) return;
			try {
				this.syncProblem = '';
				await write(signal);
			} catch (error) {
				this.#report(error, signal);
			}
		});
		return this.#writes;
	}

	async #deleteFromBrook(signal: AbortSignal) {
		for (const id of deletedIds()) {
			await deleteConversation(id, await accessToken(signal), signal);
			storeDeletedIds(deletedIds().filter((other) => other !== id));
		}
	}

	async #saveToBrook(signal: AbortSignal) {
		for (const conversation of this.all.filter(readyToSave)) {
			if (this.#tooLong.has(conversation.id)) continue;
			try {
				await this.#saveOne(conversation, signal);
			} catch (error) {
				conversation.needsSaving = true;
				this.#report(error, signal, conversation);
			}
		}
		if (!signal.aborted) this.#store();
	}

	async #saveOne(conversation: Conversation, signal: AbortSignal) {
		for (let attempt = 1; ; attempt++) {
			const token = await accessToken(signal);
			if (!readyToSave(conversation) || !this.all.includes(conversation)) return;
			const sent = toSent(conversation);
			conversation.needsSaving = false;
			try {
				conversation.version = await putConversation(sent, token, signal);
				return;
			} catch (error) {
				conversation.needsSaving = true;
				if (attempt === saveAttempts) throw error;
				if (isFailure(error, 'conversation_outdated')) {
					await this.#takeNewer(conversation, signal);
				} else if (isFailure(error, 'conversation_not_found')) {
					// Deleted elsewhere, but continued here: keep it, as a new one.
					conversation.version = 0;
				} else {
					throw error;
				}
			}
		}
	}

	async #takeNewer(conversation: Conversation, signal: AbortSignal) {
		const newer = await getConversation(conversation.id, await accessToken(signal), signal);
		takeFromBrook(conversation, newer);
	}

	async #loadActive() {
		const conversation = this.active;
		if (!conversation?.needsLoading || this.#loading.has(conversation.id)) return;
		const { signal } = this.#syncing;
		this.#loading.add(conversation.id);
		try {
			const newer = await getConversation(conversation.id, await accessToken(signal), signal);
			const savedMeanwhile = newer.version < conversation.version;
			if (!savedMeanwhile) takeFromBrook(conversation, newer);
			this.#store();
		} catch (error) {
			this.#report(error, signal);
		} finally {
			this.#loading.delete(conversation.id);
		}
	}

	#compareWith(summaries: ConversationSummary[]) {
		const deleted = deletedIds();
		const atBrook = summaries.filter(({ id }) => !deleted.includes(id));
		const summaryOf = (id: string) => atBrook.find((summary) => summary.id === id);
		const kept = this.all.filter(
			(conversation) =>
				summaryOf(conversation.id) ||
				conversation.version === 0 ||
				conversation.needsSaving ||
				isPending(conversation)
		);
		for (const conversation of kept) {
			const summary = summaryOf(conversation.id);
			if (!summary || summary.version <= conversation.version) continue;
			conversation.needsLoading = true;
			conversation.title = summary.title;
			conversation.updatedAt = Date.parse(summary.updatedAt);
		}
		const newHere = atBrook.filter(
			({ id }) => !kept.some((conversation) => conversation.id === id)
		);
		this.all = [...kept, ...newHere.map(notLoaded)];
		if (!this.active) this.activeId = null;
		this.#store();
	}

	#keepOnlyThisUsers() {
		const owner = localStorage.getItem(ownerKey);
		if (owner && owner !== session.userId) this.#clear();
		localStorage.setItem(ownerKey, session.userId);
	}

	#clear() {
		this.all = [];
		this.activeId = null;
		for (const key of [storageKey, deletedKey, ownerKey]) {
			localStorage.removeItem(key);
		}
	}

	#report(error: unknown, signal: AbortSignal, conversation?: Conversation) {
		if (signal.aborted) return;
		if (conversation && isFailure(error, 'conversation_too_long')) {
			this.#tooLong.add(conversation.id);
			this.syncProblem = `“${conversation.title}” is too long to save. Start a new conversation`;
		} else {
			this.syncProblem = 'Could not sync your conversations. They are still in this browser';
		}
	}

	#store() {
		storeFitting($state.snapshot(this.all), this.activeId, (json) =>
			localStorage.setItem(storageKey, json)
		);
	}

	#create(prompt: string): Conversation {
		const title = prompt.length > titleLength ? prompt.slice(0, titleLength - 1) + '…' : prompt;
		this.all.unshift({
			id: crypto.randomUUID(),
			title,
			mode: this.newMode,
			equityResearchModel: this.newEquityResearchModel,
			messages: [],
			shownMessageId: '',
			updatedAt: Date.now(),
			version: 0,
			needsLoading: false,
			needsSaving: true
		});
		this.activeId = this.all[0].id;
		return this.all[0];
	}
}

export const conversations = new Conversations();

async function accessToken(signal: AbortSignal): Promise<string> {
	const token = await freshAccessToken();
	signal.throwIfAborted();
	if (!token) throw new BrookError({ code: 'unauthorized', message: 'Sign in again' });
	return token;
}

function isFailure(error: unknown, code: string): boolean {
	return error instanceof BrookError && error.failure.code === code;
}

const noAnswer: BrookFailure = { code: 'no_answer', message: 'The answer never came' };

const unansweredIn = ({ messages, shownMessageId }: Conversation) =>
	unansweredQuestion(messages, shownMessageId);

const isPending = (conversation: Conversation) =>
	conversation.messages.some((message) => message.pending);

const readyToSave = (conversation: Conversation) =>
	conversation.needsSaving && withoutPending(conversation).messages.length > 0;

function notLoaded({ id, title, mode, updatedAt }: ConversationSummary): Conversation {
	return {
		id,
		title,
		mode,
		messages: [],
		shownMessageId: '',
		updatedAt: Date.parse(updatedAt),
		version: 0,
		needsLoading: true,
		needsSaving: false
	};
}

export function takeFromBrook(conversation: Conversation, newer: SentConversation) {
	const changedHere = conversation.needsSaving || isPending(conversation);
	if (changedHere) {
		conversation.messages = mergeMessages(messagesIn(newer), conversation.messages);
		const answered = unansweredIn(conversation);
		if (answered) {
			conversation.shownMessageId = newestEndAfter(conversation.messages, answered).id;
		}
	} else {
		conversation.messages = messagesIn(newer);
		conversation.shownMessageId = newer.shownMessageId;
		conversation.equityResearchModel = newer.equityResearchModel;
		conversation.updatedAt = Date.parse(newer.updatedAt);
	}
	conversation.version = newer.version;
	conversation.needsLoading = false;
}

export function completedTurns(messages: Message[]): Turn[] {
	const turns: Turn[] = [];
	for (let i = 0; i + 1 < messages.length; i += 2) {
		const [question, answer] = [messages[i], messages[i + 1]];
		if (answer.failure || answer.pending || !answer.text) continue;
		turns.push(
			{ role: 'user', content: question.text },
			{ role: 'assistant', content: answer.text }
		);
	}
	return turns;
}

/** The newest turns that fit Brook's limits for the language model, together with the next question. */
export function recentTurns(turns: Turn[], question: string): Turn[] {
	// Brook counts characters as code points.
	const length = (text: string) => [...text].length;
	let chars = length(question);
	let start = turns.length;
	while (start >= 2) {
		const pairChars = length(turns[start - 2].content) + length(turns[start - 1].content);
		const messages = turns.length - start + 3;
		if (
			messages > languageModelLimits.maxMessages ||
			chars + pairChars > languageModelLimits.maxChars
		)
			break;
		chars += pairChars;
		start -= 2;
	}
	return turns.slice(start);
}

const quotaErrors = ['QuotaExceededError', 'NS_ERROR_DOM_QUOTA_REACHED'];

/**
 * Stores the conversations. When the browser's storage is full, it leaves out the messages of the
 * oldest ones that Brook has, and then the oldest altogether, but never the open one.
 */
export function storeFitting(
	conversations: Conversation[],
	openId: string | null,
	store: (json: string) => void
) {
	let kept = conversations;
	for (;;) {
		try {
			store(JSON.stringify(kept));
			return;
		} catch (error) {
			if (!(error instanceof DOMException && quotaErrors.includes(error.name))) throw error;
			const others = kept.filter((conversation) => conversation.id !== openId);
			const loadable = others.filter(
				({ messages, needsSaving }) => messages.length > 0 && !needsSaving
			);
			const emptied = oldestOf(loadable);
			const dropped = oldestOf(others);
			if (emptied) {
				kept = kept.map((conversation) =>
					conversation === emptied
						? { ...conversation, messages: [], shownMessageId: '', needsLoading: true }
						: conversation
				);
			} else if (dropped) {
				kept = kept.filter((conversation) => conversation !== dropped);
			} else {
				return;
			}
		}
	}
}

function oldestOf(conversations: Conversation[]): Conversation | undefined {
	return conversations.toSorted((a, b) => a.updatedAt - b.updatedAt)[0];
}

function deletedIds(): string[] {
	return storedList<string>(deletedKey) ?? [];
}

function storeDeletedIds(ids: string[]) {
	localStorage.setItem(deletedKey, JSON.stringify(ids));
}

function storedList<T>(key: string): T[] | null {
	try {
		const stored: unknown = JSON.parse(localStorage.getItem(key) ?? 'null');
		return Array.isArray(stored) ? (stored as T[]) : null;
	} catch {
		return null;
	}
}

function load(): Conversation[] {
	if (typeof localStorage === 'undefined') return [];
	const stored = storedList<Conversation>(storageKey) ?? [];
	return stored
		.map((conversation) => ({ ...conversation, ...withoutPending(conversation) }))
		.filter(({ messages, needsLoading }) => messages.length > 0 || needsLoading);
}
