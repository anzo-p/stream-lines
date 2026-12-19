import {
	askBedrockConverseStreamChat,
	askMarketDataAgent,
	BrookError,
	type BrookFailure,
	type ChatTurn
} from './brook/client.ts';
import { chatLimits } from './conversation.ts';
import { freshAccessToken, refresh } from './session.svelte.ts';

export type Mode = 'chat' | 'market-data';

export type Message = {
	id: string;
	role: 'user' | 'assistant';
	text: string;
	progress: string[];
	failure: BrookFailure | null;
	pending: boolean;
};

type PrecedingAnswerId = string;

export type BranchPoint = {
	hiddenBranches: Message[][];
	shownBranchIndex: number;
};

export type Conversation = {
	id: string;
	title: string;
	mode: Mode;
	tugModel?: string;
	shownMessages: Message[];
	branchPoints: Record<PrecedingAnswerId, BranchPoint>;
	updatedAt: number;
};

type SavedInAnyVersion = Omit<Conversation, 'shownMessages' | 'branchPoints'> &
	Partial<Pick<Conversation, 'shownMessages' | 'branchPoints'>> & {
		messages?: Message[];
		model?: string;
	};

const storageKey = 'bridge.conversations.v1';
const titleLength = 60;

class Conversations {
	all = $state<Conversation[]>(load());
	activeId = $state<string | null>(null);
	busy = $state(false);
	/** For the next new conversation. */
	newMode = $state<Mode>('market-data');
	newTugModel = $state<string | undefined>(undefined);
	#controller: AbortController | null = null;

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
			this.#save();
		} else {
			this.newTugModel = tugModel;
		}
	}

	open(id: string | null) {
		this.activeId = this.all.some((conversation) => conversation.id === id) ? id : null;
	}

	remove(id: string) {
		if (this.busy && this.activeId === id) return;
		this.all = this.all.filter((conversation) => conversation.id !== id);
		if (this.activeId === id) this.activeId = null;
		this.#save();
	}

	stop() {
		this.#controller?.abort();
	}

	forgetAll() {
		this.stop();
		this.all = [];
		this.activeId = null;
		localStorage.removeItem(storageKey);
	}

	/** Reports its failures in the reply, and never rejects. The same goes for edit and retry. */
	async send(prompt: string) {
		if (this.busy) return;
		const conversation = this.active ?? this.#create(prompt);
		conversation.shownMessages.push(message('user', prompt), message('assistant', '', true));
		await this.#answer(conversation);
	}

	async edit(questionIndex: number, prompt: string) {
		const conversation = this.active;
		if (this.busy || !conversation) return;
		branchOff(conversation, questionIndex, [
			message('user', prompt),
			message('assistant', '', true)
		]);
		await this.#answer(conversation);
	}

	async retry(answerIndex: number) {
		const question = this.active?.shownMessages[answerIndex - 1];
		if (question) await this.edit(answerIndex - 1, question.text);
	}

	showBranch(questionIndex: number, branchIndex: number) {
		const conversation = this.active;
		if (this.busy || !conversation) return;
		switchBranch(conversation, questionIndex, branchIndex);
		this.#save();
	}

	async #answer(conversation: Conversation) {
		const messages = conversation.shownMessages;
		const prompt = messages[messages.length - 2].text;
		const history = completedTurns(messages.slice(0, -2));
		const reply = messages[messages.length - 1];
		const controller = new AbortController();
		this.#controller = controller;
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
			this.#controller = null;
			this.#save();
		}
		if (reply.failure?.code === 'unauthorized') await refresh();
	}

	#save() {
		const kept = storeFitting($state.snapshot(this.all), this.activeId, (json) =>
			localStorage.setItem(storageKey, json)
		);
		if (kept.length < this.all.length) {
			const ids = new Set(kept.map((conversation) => conversation.id));
			this.all = this.all.filter((conversation) => ids.has(conversation.id));
		}
	}

	#create(prompt: string): Conversation {
		const title = prompt.length > titleLength ? prompt.slice(0, titleLength - 1) + '…' : prompt;
		this.all.unshift({
			id: crypto.randomUUID(),
			title,
			mode: this.newMode,
			tugModel: this.newTugModel,
			shownMessages: [],
			branchPoints: {},
			updatedAt: Date.now()
		});
		this.activeId = this.all[0].id;
		return this.all[0];
	}
}

export const conversations = new Conversations();

type Branched = Pick<Conversation, 'shownMessages' | 'branchPoints'>;

const beforeFirstQuestion = 'beforeFirstQuestion';

export function branchOff(
	conversation: Branched,
	questionIndex: number,
	branchMessages: Message[]
) {
	const point = (conversation.branchPoints[branchPointKey(conversation, questionIndex)] ??= {
		hiddenBranches: [],
		shownBranchIndex: 0
	});
	point.hiddenBranches.splice(
		point.shownBranchIndex,
		0,
		conversation.shownMessages.splice(questionIndex)
	);
	point.shownBranchIndex = point.hiddenBranches.length;
	conversation.shownMessages.push(...branchMessages);
}

export function switchBranch(conversation: Branched, questionIndex: number, branchIndex: number) {
	const point = conversation.branchPoints[branchPointKey(conversation, questionIndex)];
	const exists = branchIndex >= 0 && branchIndex <= (point?.hiddenBranches.length ?? -1);
	if (!point || !exists || branchIndex === point.shownBranchIndex) return;
	point.hiddenBranches.splice(
		point.shownBranchIndex,
		0,
		conversation.shownMessages.splice(questionIndex)
	);
	const [chosen] = point.hiddenBranches.splice(branchIndex, 1);
	point.shownBranchIndex = branchIndex;
	conversation.shownMessages.push(...chosen);
}

export function branchesAt(
	conversation: Branched,
	questionIndex: number
): { shownBranchIndex: number; branchCount: number } | null {
	const point = conversation.branchPoints[branchPointKey(conversation, questionIndex)];
	return point
		? { shownBranchIndex: point.shownBranchIndex, branchCount: point.hiddenBranches.length + 1 }
		: null;
}

function branchPointKey(conversation: Branched, questionIndex: number): PrecedingAnswerId {
	return conversation.shownMessages[questionIndex - 1]?.id ?? beforeFirstQuestion;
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
		const conversations = (stored as SavedInAnyVersion[]).map(withCurrentNames);
		// A reply that was streaming when the page closed will not finish.
		for (const reply of conversations.flatMap((conversation) => conversation.shownMessages)) {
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

export function withCurrentNames({ messages, model, ...saved }: SavedInAnyVersion): Conversation {
	return {
		...saved,
		tugModel: saved.tugModel ?? (model || undefined),
		shownMessages: saved.shownMessages ?? messages ?? [],
		branchPoints: saved.branchPoints ?? {}
	};
}
