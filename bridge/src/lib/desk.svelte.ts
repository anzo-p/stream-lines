import {
	askChat,
	askMarketData,
	BrookError,
	type BrookFailure,
	type ChatTurn
} from './brook/client.ts';
import { chatLimits } from './conversation.ts';
import { freshAccessToken } from './session.svelte.ts';

export type Mode = 'chat' | 'market-data';

export type Message = {
	id: string;
	role: 'user' | 'assistant';
	text: string;
	/** Tug's steps before its answer. */
	progress: string[];
	failure: BrookFailure | null;
	pending: boolean;
};

export type Conversation = {
	id: string;
	title: string;
	mode: Mode;
	/** Tug's model, or '' for Tug's default. */
	model: string;
	messages: Message[];
	updatedAt: number;
};

const storageKey = 'bridge.conversations.v1';
const titleLength = 60;

/** The conversations, kept in this browser, and the one being written to. */
class Desk {
	conversations = $state<Conversation[]>(load());
	activeId = $state<string | null>(null);
	busy = $state(false);
	/** For the next new conversation. */
	newMode = $state<Mode>('market-data');
	newModel = $state('');
	#controller: AbortController | null = null;

	get active(): Conversation | null {
		return this.conversations.find((conversation) => conversation.id === this.activeId) ?? null;
	}

	/** Tug's model for the next question, or '' for Tug's default. */
	get model(): string {
		return this.active ? this.active.model : this.newModel;
	}

	chooseModel(model: string) {
		if (this.active) {
			this.active.model = model;
			this.#save();
		} else {
			this.newModel = model;
		}
	}

	startNew() {
		this.activeId = null;
	}

	open(id: string) {
		this.activeId = id;
	}

	remove(id: string) {
		if (this.busy && this.activeId === id) return;
		this.conversations = this.conversations.filter((conversation) => conversation.id !== id);
		if (this.activeId === id) this.activeId = null;
		this.#save();
	}

	stop() {
		this.#controller?.abort();
	}

	forgetAll() {
		this.stop();
		this.conversations = [];
		this.activeId = null;
		localStorage.removeItem(storageKey);
	}

	async send(prompt: string) {
		if (this.busy) return;
		const conversation = this.active ?? this.#create(prompt);
		const history = completedTurns(conversation.messages);
		conversation.messages.push(message('user', prompt), message('assistant', '', true));
		// The proxy that $state made, so that changes show on screen.
		const reply = conversation.messages[conversation.messages.length - 1];
		const controller = new AbortController();
		this.#controller = controller;
		this.busy = true;
		try {
			const token = await freshAccessToken();
			if (conversation.mode === 'chat') {
				const turns: ChatTurn[] = [
					...recentTurns(history, prompt),
					{ role: 'user', content: prompt }
				];
				for await (const update of askChat(turns, token, controller.signal)) {
					reply.text += update.text;
				}
			} else {
				const model = conversation.model || undefined;
				for await (const update of askMarketData(prompt, model, token, controller.signal)) {
					if (update.kind === 'progress') reply.progress.push(update.message);
					else reply.text = update.answer;
				}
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
			this.#controller = null;
			this.#save();
		}
	}

	#save() {
		const kept = storeFitting($state.snapshot(this.conversations), this.activeId, (json) =>
			localStorage.setItem(storageKey, json)
		);
		if (kept.length < this.conversations.length) {
			const ids = new Set(kept.map((conversation) => conversation.id));
			this.conversations = this.conversations.filter((conversation) => ids.has(conversation.id));
		}
	}

	#create(prompt: string): Conversation {
		const title = prompt.length > titleLength ? prompt.slice(0, titleLength - 1) + '…' : prompt;
		this.conversations.unshift({
			id: crypto.randomUUID(),
			title,
			mode: this.newMode,
			model: this.newModel,
			messages: [],
			updatedAt: Date.now()
		});
		this.activeId = this.conversations[0].id;
		return this.conversations[0];
	}
}

export const desk = new Desk();

/** Question and answer pairs that completed. Bedrock needs the roles to alternate. */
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
 * Stores the conversations. When the browser's storage is full, the oldest go first,
 * but never the open one. Returns the conversations that were stored.
 */
export function storeFitting<C extends Pick<Conversation, 'id' | 'updatedAt'>>(
	conversations: C[],
	openId: string | null,
	store: (json: string) => void
): C[] {
	let kept = conversations;
	for (;;) {
		try {
			store(JSON.stringify(kept));
			return kept;
		} catch (error) {
			if (!(error instanceof DOMException && quotaErrors.includes(error.name))) throw error;
			const droppable = kept.filter((conversation) => conversation.id !== openId);
			if (droppable.length === 0) return kept;
			const oldest = droppable.reduce((a, b) => (b.updatedAt < a.updatedAt ? b : a));
			kept = kept.filter((conversation) => conversation.id !== oldest.id);
		}
	}
}

function message(role: Message['role'], text: string, pending = false): Message {
	return { id: crypto.randomUUID(), role, text, progress: [], failure: null, pending };
}

function load(): Conversation[] {
	if (typeof localStorage === 'undefined') return [];
	try {
		const stored: unknown = JSON.parse(localStorage.getItem(storageKey) ?? '[]');
		if (!Array.isArray(stored)) return [];
		const conversations = stored as Conversation[];
		// A reply that was streaming when the page closed will not finish.
		for (const reply of conversations.flatMap((conversation) => conversation.messages)) {
			if (reply.pending) {
				reply.pending = false;
				reply.failure ??= { code: 'interrupted', message: 'The page closed before the reply' };
			}
		}
		return conversations;
	} catch {
		return [];
	}
}
