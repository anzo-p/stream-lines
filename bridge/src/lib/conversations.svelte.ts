import {
	askBedrockConverseStreamChat,
	askMarketDataAgent,
	BrookError,
	type ChatTurn
} from './brook/client.ts';
import {
	deleteConversation,
	getConversation,
	listConversations,
	messagesIn,
	putConversation,
	toSent,
	type ConversationSummary,
	type SentConversation
} from './brook/conversations.ts';
import { chatLimits } from './conversation.ts';
import {
	branchesOf,
	mergeMessages,
	newestEndAfter,
	newMessage,
	pathTo,
	type Message
} from './message-tree.ts';
import { freshAccessToken, refresh, session } from './session.svelte.ts';

export type Mode = 'chat' | 'market-data';

export type Conversation = {
	id: string;
	title: string;
	mode: Mode;
	tugModel?: string;
	messages: Message[];
	shownMessageId: string;
	updatedAt: number;
	/** The version that Brook gave this copy. 0 until Brook has it. */
	version: number;
	needsLoading: boolean;
	needsSaving: boolean;
};

const storageKey = 'bridge.conversations.v2';
const deletedKey = 'bridge.deletedConversations';
const ownerKey = 'bridge.conversationsOwner';
const titleLength = 60;
const saveAttempts = 3;

class Conversations {
	all = $state<Conversation[]>(load());
	activeId = $state<string | null>(null);
	busy = $state(false);
	/** For the next new conversation. */
	newMode = $state<Mode>('market-data');
	newTugModel = $state<string | undefined>(undefined);
	firstSyncDone = $state(false);
	syncProblem = $state('');
	#answering: AbortController | null = null;
	#syncing = new AbortController();
	#writes = Promise.resolve();
	#loading = new Set<string>();
	#tooLong = new Set<string>();

	get active(): Conversation | null {
		return this.all.find((conversation) => conversation.id === this.activeId) ?? null;
	}

	get mode(): Mode {
		return this.active ? this.active.mode : this.newMode;
	}

	get tugModel(): string | undefined {
		return this.active ? this.active.tugModel : this.newTugModel;
	}

	chooseTugModel(tugModel: string | undefined) {
		if (this.active) {
			this.active.tugModel = tugModel;
			this.#changed(this.active);
		} else {
			this.newTugModel = tugModel;
		}
	}

	open(id: string | null) {
		this.activeId = this.all.some((conversation) => conversation.id === id) ? id : null;
		void this.#loadActive();
	}

	remove(id: string) {
		if (this.busy && this.activeId === id) return;
		this.all = this.all.filter((conversation) => conversation.id !== id);
		if (this.activeId === id) this.activeId = null;
		storeDeletedIds([...deletedIds(), id]);
		this.#store();
		void this.#write((signal) => this.#deleteFromBrook(signal));
	}

	stop() {
		this.#answering?.abort();
	}

	forgetAll() {
		this.stop();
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
			void this.#loadActive();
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
		this.busy = true;
		try {
			const token = await freshAccessToken();
			const updates =
				conversation.mode === 'chat'
					? askBedrockConverseStreamChat(
							[...recentTurns(history, prompt), { role: 'user', content: prompt }],
							token,
							controller.signal
						)
					: askMarketDataAgent(prompt, conversation.tugModel, token, controller.signal);
			for await (const update of updates) {
				if (update.kind === 'progress') reply.progress.push(update.message);
				else reply.text += update.text;
			}
		} catch (error) {
			reply.failure = controller.signal.aborted
				? { code: 'stopped', message: 'Stopped' }
				: error instanceof BrookError
					? error.failure
					: { code: 'network', message: 'Could not reach Brook' };
		} finally {
			reply.pending = false;
			conversation.updatedAt = Date.now();
			this.busy = false;
			this.#answering = null;
			const signedOutMeanwhile = !this.all.includes(conversation);
			if (!signedOutMeanwhile) this.#changed(conversation);
		}
		if (reply.failure?.code === 'unauthorized') await refresh();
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
			this.syncProblem = `“${conversation.title}” is too long to save. Start a new chat`;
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
			tugModel: this.newTugModel,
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

const isPending = (conversation: Conversation) =>
	conversation.messages.some((message) => message.pending);

const readyToSave = (conversation: Conversation) =>
	conversation.needsSaving && conversation.messages.length > 0 && !isPending(conversation);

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
	} else {
		conversation.messages = messagesIn(newer);
		conversation.shownMessageId = newer.shownMessageId;
		conversation.tugModel = newer.tugModel;
		conversation.updatedAt = Date.parse(newer.updatedAt);
	}
	conversation.version = newer.version;
	conversation.needsLoading = false;
}

export function completedTurns(messages: Message[]): ChatTurn[] {
	const turns: ChatTurn[] = [];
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

/** The newest turns that fit Brook's limits for a chat, together with the next question. */
export function recentTurns(turns: ChatTurn[], question: string): ChatTurn[] {
	// Brook counts characters as code points.
	const length = (text: string) => [...text].length;
	let chars = length(question);
	let start = turns.length;
	while (start >= 2) {
		const pairChars = length(turns[start - 2].content) + length(turns[start - 1].content);
		const messages = turns.length - start + 3;
		if (messages > chatLimits.maxMessages || chars + pairChars > chatLimits.maxChars) break;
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
	// A reply that was streaming when the page closed will not finish.
	for (const reply of stored.flatMap((conversation) => conversation.messages)) {
		if (reply.pending) {
			reply.pending = false;
			reply.failure ??= { code: 'interrupted', message: 'The page closed before the reply' };
		}
	}
	return stored.filter(({ messages, needsLoading }) => messages.length > 0 || needsLoading);
}
