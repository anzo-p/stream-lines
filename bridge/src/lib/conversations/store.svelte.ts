import {
	askLanguageModel,
	askEquityResearchAgent,
	asFailure,
	BrookError,
	isFailure,
	stopEquityResearchAnswer,
	type BrookFailure
} from '../brook/client.ts';
import {
	deleteConversation,
	getConversation,
	listConversations,
	putConversation,
	type ConversationSummary,
	type SentConversation
} from '../brook/conversations.ts';
import type { SharedAnswer } from '../brook/shared-answers.ts';
import {
	answerPatienceMs,
	equityResearchLimits,
	equityResearchModels,
	languageModelLimits
} from '../protocol/settings.ts';
import {
	deletedIds,
	forgetStored,
	loadConversations,
	storeConversations,
	storeDeletedIds,
	storedForAnotherUser,
	storeOwner
} from './storage.ts';
import { completedTurns, recentTurns } from './turns.ts';
import { messageIn, messagesIn, notLoaded, toSent } from './wire.ts';
import {
	branchesOf,
	endAnswer,
	mergeMessages,
	newestEndAfter,
	newMessage,
	pathTo,
	stoppedByUser,
	unansweredQuestion,
	withoutPending,
	type Message
} from './message-tree.ts';
import {
	freshAccessToken,
	refresh,
	requireAccessToken,
	session
} from '../session/session.svelte.ts';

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
	/** The version that Brook gave this copy. 0 until Brook has it. */
	version: number;
	needsLoading: boolean;
	needsSaving: boolean;
};

const titleLength = 60;
const saveAttempts = 3;
const checkForAnswerEveryMs = 5000;

class Conversations {
	all = $state<Conversation[]>(loadConversations());
	activeId = $state<string | null>(null);
	#isAnswering = $state(false);
	#waitingForId = $state<string | null>(null);
	/** For the next new conversation. */
	newMode = $state<Mode>('equity-research');
	newEquityResearchModel = $state<string | undefined>(undefined);
	firstSyncDone = $state(false);
	syncProblem = $state('');
	#answering: AbortController | null = null;
	#idOfQuestionTugAnswers: string | null = null;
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
		const waitedIn = this.waiting ? this.active : null;
		const tugQuestionId =
			this.#idOfQuestionTugAnswers ??
			(waitedIn?.mode === 'equity-research' ? unansweredIn(waitedIn)?.id : undefined);
		if (tugQuestionId) void this.#stopTug(tugQuestionId);
		this.#answering?.abort();
		if (waitedIn) {
			this.#stopWaiting();
			this.#endWithFailure(waitedIn, { code: stoppedByUser, message: 'Stopped' });
		}
	}

	async #stopTug(questionId: string) {
		try {
			await stopEquityResearchAnswer(questionId, await freshAccessToken(), this.#syncing.signal);
		} catch {
			// Stopped here all the same, and Brook adds no answer to a stopped question.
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

	/** Keeps a copy of an answer that someone shared, as this user's own conversation. */
	receive(shared: SharedAnswer) {
		if (this.all.some(({ id }) => id === shared.id)) return;
		const [question, answer] = [shared.question, shared.answer].map(messageIn);
		this.all.unshift({
			id: shared.id,
			title: titleOf(question.text),
			mode: shared.mode,
			equityResearchModel: inUse(shared.equityResearchModel),
			sharedBy: shared.sharedBy,
			messages: [question, answer],
			shownMessageId: answer.id,
			updatedAt: Date.now(),
			version: 0,
			needsLoading: false,
			needsSaving: true
		});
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

	/** Brings this browser and Brook up to date with each other. */
	sync(): Promise<void> {
		return this.#write(async (signal) => {
			try {
				this.#keepOnlyThisUsers();
				await this.#deleteFromBrook(signal);
				this.#compareWith(await listConversations(await requireAccessToken(signal), signal));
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
				? { code: stoppedByUser, message: 'Stopped' }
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
			await deleteConversation(id, await requireAccessToken(signal), signal);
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
			const token = await requireAccessToken(signal);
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
		const newer = await getConversation(conversation.id, await requireAccessToken(signal), signal);
		takeFromBrook(conversation, newer);
	}

	async #loadActive() {
		const conversation = this.active;
		if (!conversation?.needsLoading || this.#loading.has(conversation.id)) return;
		const { signal } = this.#syncing;
		this.#loading.add(conversation.id);
		try {
			const newer = await getConversation(
				conversation.id,
				await requireAccessToken(signal),
				signal
			);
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
			if (!summary.sharedBy) conversation.sharedBy = undefined;
		}
		const newHere = atBrook.filter(
			({ id }) => !kept.some((conversation) => conversation.id === id)
		);
		this.all = [...kept, ...newHere.map(notLoaded)];
		if (!this.active) this.activeId = null;
		this.#store();
	}

	#keepOnlyThisUsers() {
		if (storedForAnotherUser(session.userId)) this.#clear();
		storeOwner(session.userId);
	}

	#clear() {
		this.all = [];
		this.activeId = null;
		forgetStored();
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
		storeConversations($state.snapshot(this.all), this.activeId);
	}

	#create(prompt: string): Conversation {
		this.all.unshift({
			id: crypto.randomUUID(),
			title: titleOf(prompt),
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

const noAnswer: BrookFailure = { code: 'no_answer', message: 'The answer never came' };

const titleOf = (prompt: string) =>
	prompt.length > titleLength ? prompt.slice(0, titleLength - 1) + '…' : prompt;

const inUse = (equityResearchModel: string | undefined) =>
	equityResearchModels.inUse.some(({ alias }) => alias === equityResearchModel)
		? equityResearchModel
		: undefined;

const unansweredIn = ({ messages, shownMessageId }: Conversation) =>
	unansweredQuestion(messages, shownMessageId);

const isPending = (conversation: Conversation) =>
	conversation.messages.some((message) => message.pending);

const readyToSave = (conversation: Conversation) =>
	conversation.needsSaving && withoutPending(conversation).messages.length > 0;

export function takeFromBrook(conversation: Conversation, newer: SentConversation) {
	const changedHere = conversation.needsSaving || isPending(conversation);
	if (changedHere) {
		conversation.messages = mergeMessages(messagesIn(newer), conversation.messages);
		const answered = unansweredIn(conversation);
		if (answered) {
			conversation.shownMessageId = newestEndAfter(conversation.messages, answered).id;
		}
		if (!newer.sharedBy) conversation.sharedBy = undefined;
	} else {
		conversation.messages = messagesIn(newer);
		conversation.shownMessageId = newer.shownMessageId;
		conversation.equityResearchModel = newer.equityResearchModel;
		conversation.sharedBy = newer.sharedBy;
		conversation.updatedAt = Date.parse(newer.updatedAt);
	}
	conversation.version = newer.version;
	conversation.needsLoading = false;
}
