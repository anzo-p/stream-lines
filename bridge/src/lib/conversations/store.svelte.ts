import type { SentConversation } from '../brook/conversations.ts';
import type { SharedAnswer } from '../brook/shared-answers.ts';
import { equityResearchModels } from '../protocol/settings.ts';
import { Answers } from './answers.svelte.ts';
import {
	deletedIds,
	forgetStored,
	loadConversations,
	storeConversations,
	storeDeletedIds
} from './storage.ts';
import { inListOrder, positionNextTo, topPosition, type Side } from './list-order.ts';
import { ConversationSync } from './sync.svelte.ts';
import { needsShorterTitle, shorterTitle, titleOf } from './titles.ts';
import { sharedMessagesIn } from './wire.ts';
import { branchesOf, newestEndAfter, type Message } from './message-tree.ts';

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
	listPosition: number;
	version: number;
	needsLoading: boolean;
	needsSaving: boolean;
};

class Conversations {
	all = $state<Conversation[]>(loadConversations());
	activeId = $state<string | null>(null);
	/** For the next new conversation. */
	newMode = $state<Mode>('equity-research');
	newEquityResearchModel = $state<string | undefined>(undefined);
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
	#answers = new Answers({
		all: () => this.all,
		active: () => this.active,
		changed: (conversation) => this.#changed(conversation),
		store: () => this.#store(),
		load: (conversation) => this.#sync.load(conversation),
		signal: () => this.#sync.signal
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

	/** The user's own conversations, in the order of their list. */
	get yours(): Conversation[] {
		return inListOrder(this.all.filter(({ sharedBy }) => !sharedBy));
	}

	get sharedWithYou(): Conversation[] {
		return this.all
			.filter(({ sharedBy }) => sharedBy)
			.toSorted((a, b) => b.updatedAt - a.updatedAt);
	}

	get waiting(): boolean {
		return this.#answers.waiting;
	}

	get busy(): boolean {
		return this.#answers.busy;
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
		void this.#loadActive().then(() => this.#answers.waitForAnswer());
	}

	/** Puts one of the user's own conversations above or below another, in every browser. */
	async move(id: string, targetId: string, side: Side) {
		const conversation = this.yours.find((own) => own.id === id);
		const listPosition = positionNextTo(this.yours, id, targetId, side);
		if (!conversation || listPosition === null) return;
		const before = conversation.listPosition;
		conversation.listPosition = listPosition;
		if (conversation.needsLoading) {
			// Brook saves whole conversations, so this one needs its messages first.
			this.#store();
			await this.#sync.load(conversation);
			if (conversation.needsLoading) {
				conversation.listPosition = before;
				this.#store();
				return;
			}
			conversation.listPosition = listPosition;
		}
		this.#changed(conversation);
	}

	remove(id: string) {
		if (this.#answers.isAnswering && this.activeId === id) return;
		this.all = this.all.filter((conversation) => conversation.id !== id);
		if (this.activeId === id) this.activeId = null;
		storeDeletedIds([...deletedIds(), id]);
		this.#store();
		this.#sync.delete();
	}

	stop() {
		this.#answers.stop();
	}

	forgetAll() {
		this.#answers.forget();
		this.#sync.forget();
		this.#clear();
	}

	/** Reports its failures in the reply, and never rejects. The same goes for edit and retry. */
	async send(prompt: string) {
		if (this.busy) return;
		const isNew = !this.active;
		const conversation = this.active ?? this.#create(prompt);
		if (isNew && needsShorterTitle(conversation.title)) void this.#retitle(conversation, prompt);
		this.#answers.endUnanswered(conversation);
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
		const messages = sharedMessagesIn(shared);
		this.all.unshift(
			newConversation({
				id: shared.id,
				title: titleOf(messages[0].text),
				mode: shared.mode,
				equityResearchModel: inUse(shared.equityResearchModel),
				sharedBy: shared.sharedBy,
				listPosition: topPosition(this.all),
				messages,
				shownMessageId: shared.answer.id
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
		void this.#answers.waitForAnswer();
	}

	sync(): Promise<void> {
		return this.#sync.sync(() => void this.#loadActive().then(() => this.#answers.waitForAnswer()));
	}

	/** Asking in a copy of a shared answer makes it the user's own, at the top of their list. */
	async #ask(conversation: Conversation, parentId: string | null, prompt: string) {
		if (conversation.sharedBy) conversation.listPosition = topPosition(this.all);
		conversation.sharedBy = undefined;
		await this.#answers.ask(conversation, parentId, prompt);
	}

	/** Keeps the question, cut to fit, when no title comes. */
	async #retitle(conversation: Conversation, question: string) {
		const title = await shorterTitle(question, this.#sync.signal);
		if (title === null || !this.all.includes(conversation)) return;
		conversation.title = title;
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
				listPosition: topPosition(this.all),
				messages: [],
				shownMessageId: ''
			})
		);
		this.activeId = this.all[0].id;
		return this.all[0];
	}
}

export const conversations = new Conversations();

const inUse = (equityResearchModel: string | undefined) =>
	equityResearchModels.inUse.some(({ alias }) => alias === equityResearchModel)
		? equityResearchModel
		: undefined;

const newConversation = (
	started: Omit<Conversation, 'updatedAt' | 'version' | 'needsLoading' | 'needsSaving'>
): Conversation => ({
	...started,
	updatedAt: Date.now(),
	version: 0,
	needsLoading: false,
	needsSaving: true
});
