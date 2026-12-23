import {
	askLanguageModel,
	askEquityResearchAgent,
	asFailure,
	BrookError,
	stopEquityResearchAnswer,
	type BrookFailure
} from '../brook/client.ts';
import type { SentConversation } from '../brook/conversations.ts';
import type { SharedAnswer } from '../brook/shared-answers.ts';
import {
	answerPatienceMs,
	equityResearchLimits,
	equityResearchModels,
	failureCodes,
	languageModelLimits
} from '../protocol/settings.ts';
import {
	deletedIds,
	forgetStored,
	loadConversations,
	storeConversations,
	storeDeletedIds
} from './storage.ts';
import { ConversationSync } from './sync.svelte.ts';
import { completedTurns, recentTurns } from './turns.ts';
import { messageIn } from './wire.ts';
import {
	branchesOf,
	endAnswer,
	newestEndAfter,
	newMessage,
	pathTo,
	unansweredQuestion,
	withoutPending,
	type Message
} from './message-tree.ts';
import { freshAccessToken, refresh, session } from '../session/session.svelte.ts';

export type Mode = SentConversation['mode'];

export type Conversation = {
	id: string;
	title: string;
	mode: Mode;
	equityResearchModel?: string;
	sharedBy?: string;
	messages: Message[];
	shownMessageId: string;
	updatedAt: number;
	version: number;
	needsLoading: boolean;
	needsSaving: boolean;
};

const titleLength = 60;
const checkForAnswerEveryMs = 5000;

class Conversations {
	all = $state<Conversation[]>(loadConversations());
	activeId = $state<string | null>(null);
	#isAnswering = $state(false);
	#waitingForId = $state<string | null>(null);
	/** For the next new conversation. */
	newMode = $state<Mode>('equity-research');
	newEquityResearchModel = $state<string | undefined>(undefined);
	#answering: AbortController | null = null;
	#idOfQuestionTugAnswers: string | null = null;
	#waiting: AbortController | null = null;
	#sync = new ConversationSync({
		all: () => this.all,
		replaceAll: (conversations) => {
			this.all = conversations;
			if (!this.active) this.activeId = null;
			this.#store();
		},
		clear: () => this.#clear(),
		store: () => this.#store()
	});

	get firstSyncDone(): boolean {
		return this.#sync.firstDone;
	}

	get syncProblem(): string {
		return this.#sync.problem;
	}

	get active(): Conversation | null {
		return this.all.find((conversation) => conversation.id === this.activeId) ?? null;
	}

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
		this.#sync.delete();
	}

	stop() {
		const waitedIn = this.waiting ? this.active : null;
		const tugQuestionId =
			this.#idOfQuestionTugAnswers ??
			(waitedIn?.mode === 'equity-research' ? unansweredIn(waitedIn)?.id : undefined);
		if (tugQuestionId) void this.#stopTug(tugQuestionId);
		this.#answering?.abort();
		if (waitedIn) {
			this.#stopWaiting();
			this.#endWithFailure(waitedIn, { code: failureCodes.stopped, message: 'Stopped' });
		}
	}

	async #stopTug(questionId: string) {
		try {
			await stopEquityResearchAnswer(questionId, await freshAccessToken(), this.#sync.signal);
		} catch {
			// Stopped here all the same, and Brook adds no answer to a stopped question.
		}
	}

	forgetAll() {
		this.#answering?.abort();
		this.#stopWaiting();
		this.#sync.forget();
		this.#clear();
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

	/** Keeps a copy of an answer that someone shared, as this user's own conversation. */
	receive(shared: SharedAnswer) {
		if (this.all.some(({ id }) => id === shared.id)) return;
		const [question, answer] = [shared.question, shared.answer].map(messageIn);
		this.all.unshift(
			newConversation({
				id: shared.id,
				title: titleOf(question.text),
				mode: shared.mode,
				equityResearchModel: inUse(shared.equityResearchModel),
				sharedBy: shared.sharedBy,
				messages: [question, answer],
				shownMessageId: answer.id
			})
		);
		this.#changed(this.all[0]);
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

	sync(): Promise<void> {
		return this.#sync.sync(() => void this.#loadActive().then(() => this.#waitForAnswer()));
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
		this.#idOfQuestionTugAnswers = conversation.mode === 'equity-research' ? asked.id : null;
		this.#isAnswering = true;
		conversation.updatedAt = Date.now();
		conversation.sharedBy = undefined;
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
							[
								...recentTurns(history, prompt, languageModelLimits),
								{ role: 'user', content: prompt }
							],
							answerIds,
							token,
							controller.signal
						)
					: askEquityResearchAgent(
							prompt,
							recentTurns(history, prompt, equityResearchLimits),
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
				? { code: failureCodes.stopped, message: 'Stopped' }
				: asFailure(error);
		} finally {
			this.#isAnswering = false;
			this.#answering = null;
			this.#idOfQuestionTugAnswers = null;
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
		if (reply.failure?.code === failureCodes.unauthorized) await refresh();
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
		this.#sync.save();
	}

	#loadActive(): Promise<void> {
		return this.#sync.load(this.active);
	}

	#clear() {
		this.all = [];
		this.activeId = null;
		forgetStored();
	}

	#store() {
		storeConversations($state.snapshot(this.all), this.activeId);
	}

	#create(prompt: string): Conversation {
		this.all.unshift(
			newConversation({
				id: crypto.randomUUID(),
				title: titleOf(prompt),
				mode: this.newMode,
				equityResearchModel: this.newEquityResearchModel,
				messages: [],
				shownMessageId: ''
			})
		);
		this.activeId = this.all[0].id;
		return this.all[0];
	}
}

export const conversations = new Conversations();

const noAnswer: BrookFailure = { code: 'no_answer', message: 'The answer never came' };

const titleOf = (prompt: string) =>
	prompt.length > titleLength ? prompt.slice(0, titleLength - 1) + '…' : prompt;

const inUse = (equityResearchModel: string | undefined) =>
	equityResearchModels.inUse.some(({ alias }) => alias === equityResearchModel)
		? equityResearchModel
		: undefined;

const unansweredIn = ({ messages, shownMessageId }: Conversation) =>
	unansweredQuestion(messages, shownMessageId);

const newConversation = (
	started: Omit<Conversation, 'updatedAt' | 'version' | 'needsLoading' | 'needsSaving'>
): Conversation => ({
	...started,
	updatedAt: Date.now(),
	version: 0,
	needsLoading: false,
	needsSaving: true
});
