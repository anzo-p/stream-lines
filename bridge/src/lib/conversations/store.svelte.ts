import { untrack } from 'svelte';
import type { SentConversation } from '../brook/conversations.ts';
import { withId } from '../helpers.ts';
import { firstGuidance } from '../protocol/guidance.ts';
import { equityResearchModels } from '../protocol/settings.ts';
import { session, signOut as endSession } from '../session/session.svelte.ts';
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
import { savedConversationIn } from './wire.ts';
import { branchesOf, newestEndAfter, type Guidance, type Message } from './message-tree.ts';

export type Mode = SentConversation['mode'];

export type Missing = 'deleted here' | 'not in Brook' | 'not known yet';

export type Conversation = {
	id: string;
	title: string;
	mode: Mode;
	equityResearchModel?: string;
	equityResearchGuidance?: Guidance;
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
	newMode = $state<Mode>('equity-research');
	newEquityResearchModel = $state<string | undefined>(undefined);
	newEquityResearchGuidance = $state<Guidance>(firstGuidance);
	#deletedHere = new Set<string>();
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
		untilSignOut: () => this.#sync.untilSignOut
	});

	#goToNew: (id: string) => void = () => {};

	/** How a new conversation gets its address, so that the address decides what is open. */
	addressNewConversationsWith(goTo: (id: string) => void) {
		this.#goToNew = goTo;
	}

	get firstSyncDone(): boolean {
		return this.#sync.firstDone;
	}

	get syncProblem(): string {
		return this.#sync.problem;
	}

	/** Why a conversation that this browser does not have is missing, as far as this browser can tell. */
	whyMissing(id: string): Missing {
		if (this.#deletedHere.has(id)) return 'deleted here';
		return this.#sync.listed ? 'not in Brook' : 'not known yet';
	}

	get active(): Conversation | null {
		return this.all.find(withId(this.activeId)) ?? null;
	}

	get yours(): Conversation[] {
		return inListOrder(this.all.filter(({ sharedBy }) => !sharedBy));
	}

	/** The user's own conversations of one kind, in the order the user gave them. */
	yoursIn(mode: Mode): Conversation[] {
		return this.yours.filter((conversation) => conversation.mode === mode);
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

	get equityResearchGuidance(): Guidance {
		return this.active
			? (this.active.equityResearchGuidance ?? firstGuidance)
			: this.newEquityResearchGuidance;
	}

	/** Chooses for the open conversation, and for the conversations that the user starts next. */
	chooseEquityResearchGuidance(equityResearchGuidance: Guidance) {
		this.newEquityResearchGuidance = equityResearchGuidance;
		if (this.active) {
			this.active.equityResearchGuidance = equityResearchGuidance;
			this.#changed(this.active);
		}
	}

	open(id: string | null) {
		this.activeId = this.all.some(withId(id)) ? id : null;
		void this.#loadActive().then(() => this.#answers.waitForAnswer());
	}

	async move(id: string, targetId: string, side: Side) {
		const conversation = this.yours.find(withId(id));
		if (!conversation) return;
		// Each kind is listed apart, so a conversation moves only among its own kind.
		const listPosition = positionNextTo(this.yoursIn(conversation.mode), id, targetId, side);
		if (listPosition === null) return;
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
		this.#deletedHere.add(id);
		this.all = this.all.filter((conversation) => conversation.id !== id);
		if (this.activeId === id) this.activeId = null;
		storeDeletedIds([...deletedIds(), id]);
		this.#store();
		this.#sync.delete();
	}

	stop() {
		this.#answers.stop();
	}

	/** Forgets the conversations kept in this browser before the session ends. */
	signOut() {
		this.#answers.forget();
		this.#sync.forget();
		this.#clear();
		void endSession();
	}

	/** Whether the question was sent. Asking needs a signed-in user. */
	ask(prompt: string): boolean {
		if (!session.signedIn) {
			session.problem = 'Sign in to ask';
			return false;
		}
		void this.send(prompt);
		return true;
	}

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
		const question = this.active?.messages.find(withId(answer.parentId));
		if (question) await this.edit(question, question.text);
	}

	addSaved(conversation: SentConversation) {
		if (this.all.some(withId(conversation.id))) return;
		storeDeletedIds(deletedIds().filter((id) => id !== conversation.id));
		const saved = savedConversationIn(conversation);
		this.all.unshift({ ...saved, equityResearchModel: inUse(saved.equityResearchModel) });
		this.#store();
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

	/** For an effect: syncs each time a user signs in. */
	syncWhenSignedIn() {
		if (session.signedIn) untrack(() => void this.sync());
	}

	sync(): Promise<void> {
		return this.#sync.sync(() => void this.#loadActive().then(() => this.#answers.waitForAnswer()));
	}

	async #ask(conversation: Conversation, parentId: string | null, prompt: string) {
		this.#makeOwn(conversation);
		await this.#answers.ask(conversation, parentId, prompt);
	}

	#makeOwn(conversation: Conversation) {
		if (conversation.sharedBy) conversation.listPosition = topPosition(this.all);
		conversation.sharedBy = undefined;
	}

	async #retitle(conversation: Conversation, question: string) {
		const title = await shorterTitle(question, this.#sync.untilSignOut);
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
				equityResearchGuidance: this.newEquityResearchGuidance,
				listPosition: topPosition(this.all),
				messages: [],
				shownMessageId: ''
			})
		);
		this.activeId = this.all[0].id;
		this.#goToNew(this.activeId);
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
