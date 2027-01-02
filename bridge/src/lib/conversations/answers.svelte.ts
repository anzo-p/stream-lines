import { asFailure, BrookError, type BrookFailure } from '../brook/client.ts';
import { askEquityResearchAgent, stopEquityResearchAnswer } from '../brook/equity-research.ts';
import { askLanguageModel } from '../brook/language-model.ts';
import { sleep } from '../helpers.ts';
import { firstGuidance } from '../protocol/guidance.ts';
import {
	answerPatienceMs,
	equityResearchLimits,
	failureCodes,
	languageModelLimits
} from '../protocol/settings.ts';
import { freshAccessToken, refresh, session } from '../session/session.svelte.ts';
import {
	endAnswer,
	newMessage,
	pathTo,
	unansweredQuestion,
	withoutPending
} from './message-tree.ts';
import type { Conversation } from './store.svelte.ts';
import { completedTurns, recentTurns } from './turns.ts';

const checkForAnswerEveryMs = 5000;
const noAnswer: BrookFailure = { code: 'no_answer', message: 'The answer never came' };

export type AnsweredConversations = {
	all(): Conversation[];
	active(): Conversation | null;
	changed(conversation: Conversation): void;
	store(): void;
	load(conversation: Conversation): Promise<void>;
	untilSignOut(): AbortSignal;
};

type AnswerInProgress = {
	controller: AbortController;
	tugQuestionId: string | null;
};

export class Answers {
	#answerInProgress = $state.raw<AnswerInProgress | null>(null);
	#waitingForId = $state<string | null>(null);
	#conversations: AnsweredConversations;
	#waiting: AbortController | null = null;

	constructor(conversations: AnsweredConversations) {
		this.#conversations = conversations;
	}

	get isAnswering(): boolean {
		return this.#answerInProgress !== null;
	}

	get waiting(): boolean {
		return this.#waitingForId !== null && this.#waitingForId === this.#conversations.active()?.id;
	}

	get busy(): boolean {
		return this.isAnswering || this.waiting;
	}

	async ask(conversation: Conversation, parentId: string | null, prompt: string) {
		const asked = newMessage('user', prompt, parentId);
		const history = completedTurns(pathTo(conversation.messages, parentId));
		conversation.messages.push(asked, newMessage('assistant', '', asked.id, true));
		// The copy that $state watches, so that changes show on screen.
		const reply = conversation.messages[conversation.messages.length - 1];
		conversation.shownMessageId = reply.id;
		const controller = new AbortController();
		this.#answerInProgress = {
			controller,
			tugQuestionId: conversation.mode === 'equity-research' ? asked.id : null
		};
		conversation.updatedAt = Date.now();
		this.#conversations.changed(conversation);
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
							conversation.equityResearchGuidance ?? firstGuidance,
							answerIds,
							token,
							controller.signal
						);
			for await (const update of updates) {
				replyBegan = true;
				if (update.kind === 'guidance') reply.guidance = update.guidance;
				else if (update.kind === 'progress') reply.progress.push(update.message);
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
			this.#answerInProgress = null;
			const signedOutMeanwhile = !this.#conversations.all().includes(conversation);
			const questionIsSaved = conversation.version > 0 && !conversation.needsSaving;
			const nothingElseSaved = savedVersion === conversation.version + 1;
			if (signedOutMeanwhile) {
				endAnswer(reply);
			} else if (lostMidReply && questionIsSaved) {
				Object.assign(conversation, withoutPending(conversation));
				this.#conversations.store();
				void this.waitForAnswer();
			} else {
				endAnswer(reply);
				conversation.updatedAt = Date.now();
				if (savedVersion !== null && questionIsSaved && nothingElseSaved) {
					conversation.version = savedVersion;
					this.#conversations.store();
				} else {
					this.#conversations.changed(conversation);
				}
			}
		}
		if (reply.failure?.code === failureCodes.unauthorized) await refresh();
	}

	async waitForAnswer() {
		const conversation = this.#conversations.active();
		if (!conversation || !session.signedIn || this.isAnswering || this.waiting) return;
		if (!unansweredIn(conversation)) return;
		this.#waiting?.abort();
		const waiting = new AbortController();
		this.#waiting = waiting;
		this.#waitingForId = conversation.id;
		const stillWaits = () =>
			!waiting.signal.aborted && this.#conversations.active() === conversation;
		while (stillWaits()) {
			conversation.needsLoading = true;
			await this.#conversations.load(conversation);
			if (!stillWaits() || !unansweredIn(conversation)) break;
			const brookReplied = !conversation.needsLoading;
			if (brookReplied && Date.now() > conversation.updatedAt + answerPatienceMs) {
				this.#endWithFailure(conversation, noAnswer);
				break;
			}
			await sleep(checkForAnswerEveryMs);
		}
		if (this.#waiting === waiting) this.#waitingForId = null;
	}

	stop() {
		const waitedIn = this.waiting ? this.#conversations.active() : null;
		const tugQuestionId =
			this.#answerInProgress?.tugQuestionId ??
			(waitedIn?.mode === 'equity-research' ? unansweredIn(waitedIn)?.id : undefined);
		if (tugQuestionId) void this.#stopTug(tugQuestionId);
		this.#answerInProgress?.controller.abort();
		if (waitedIn) {
			this.#stopWaiting();
			this.#endWithFailure(waitedIn, { code: failureCodes.stopped, message: 'Stopped' });
		}
	}

	endUnanswered(conversation: Conversation) {
		this.#endWithFailure(conversation, noAnswer);
	}

	forget() {
		this.#answerInProgress?.controller.abort();
		this.#stopWaiting();
	}

	async #stopTug(questionId: string) {
		try {
			await stopEquityResearchAnswer(
				questionId,
				await freshAccessToken(),
				this.#conversations.untilSignOut()
			);
		} catch {
			// Stopped here all the same, and Brook adds no answer to a stopped question.
		}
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
		this.#conversations.changed(conversation);
	}
}

const unansweredIn = ({ messages, shownMessageId }: Conversation) =>
	unansweredQuestion(messages, shownMessageId);
