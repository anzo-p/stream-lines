import { SvelteSet } from 'svelte/reactivity';
import { isFailure } from '../brook/client.ts';
import {
	deleteConversation,
	getConversation,
	listConversations,
	putConversation,
	type ConversationSummary,
	type SentConversation
} from '../brook/conversations.ts';
import { failureCodes } from '../protocol/settings.ts';
import { requireAccessToken, session } from '../session/session.svelte.ts';
import {
	mergeMessages,
	newestEndAfter,
	unansweredQuestion,
	withoutPending
} from './message-tree.ts';
import { deletedIds, storeDeletedIds, storedForAnotherUser, storeOwner } from './storage.ts';
import type { Conversation } from './store.svelte.ts';
import { messagesIn, notLoaded, toSent } from './wire.ts';

const saveAttempts = 3;

/** What the sync reads and changes of the conversations in this browser. */
export type SyncedConversations = {
	all(): Conversation[];
	replaceAll(conversations: Conversation[]): void;
	clear(): void;
	store(): void;
};

export class ConversationSync {
	firstDone = $state(false);
	problem = $state('');
	#conversations: SyncedConversations;
	#syncing = new AbortController();
	#writes = Promise.resolve();
	#loading = new SvelteSet<string>();
	#tooLong = new SvelteSet<string>();

	constructor(conversations: SyncedConversations) {
		this.#conversations = conversations;
	}

	/** Aborted when the user signs out. */
	get signal(): AbortSignal {
		return this.#syncing.signal;
	}

	sync(compared: () => void): Promise<void> {
		return this.#write(async (signal) => {
			try {
				this.#keepOnlyThisUsers();
				await this.#deleteFromBrook(signal);
				this.#compareWith(await listConversations(await requireAccessToken(signal), signal));
			} finally {
				if (!signal.aborted) this.firstDone = true;
			}
			compared();
			await this.#saveToBrook(signal);
		});
	}

	save() {
		void this.#write((signal) => this.#saveToBrook(signal));
	}

	delete() {
		void this.#write((signal) => this.#deleteFromBrook(signal));
	}

	/** Takes Brook's newer copy of a conversation that needs loading. */
	async load(conversation: Conversation | null) {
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
			this.#conversations.store();
		} catch (error) {
			this.#report(error, signal);
		} finally {
			this.#loading.delete(conversation.id);
		}
	}

	/** Drops the writes that are yet to reach Brook. */
	forget() {
		this.#syncing.abort();
		this.#syncing = new AbortController();
		this.#writes = Promise.resolve();
		this.firstDone = false;
		this.problem = '';
	}

	/** One at a time, so that a save and a delete reach Brook in the order they were made. */
	#write(write: (signal: AbortSignal) => Promise<void>): Promise<void> {
		const { signal } = this.#syncing;
		this.#writes = this.#writes.then(async () => {
			if (signal.aborted) return;
			try {
				this.problem = '';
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
		for (const conversation of this.#conversations.all().filter(readyToSave)) {
			if (this.#tooLong.has(conversation.id)) {
				this.problem = tooLongToSave(conversation);
				continue;
			}
			try {
				await this.#saveOne(conversation, signal);
			} catch (error) {
				conversation.needsSaving = true;
				this.#report(error, signal, conversation);
			}
		}
		if (!signal.aborted) this.#conversations.store();
	}

	async #saveOne(conversation: Conversation, signal: AbortSignal) {
		for (let attempt = 1; ; attempt++) {
			const token = await requireAccessToken(signal);
			if (!readyToSave(conversation) || !this.#conversations.all().includes(conversation)) return;
			const sent = toSent(conversation);
			conversation.needsSaving = false;
			try {
				conversation.version = await putConversation(sent, token, signal);
				return;
			} catch (error) {
				conversation.needsSaving = true;
				if (attempt === saveAttempts) throw error;
				if (isFailure(error, failureCodes.conversationOutdated)) {
					const newer = await getConversation(
						conversation.id,
						await requireAccessToken(signal),
						signal
					);
					takeFromBrook(conversation, newer);
				} else if (isFailure(error, failureCodes.conversationNotFound)) {
					// Deleted elsewhere, but continued here: keep it, as a new one.
					conversation.version = 0;
				} else {
					throw error;
				}
			}
		}
	}

	#compareWith(summaries: ConversationSummary[]) {
		const deleted = deletedIds();
		const atBrook = summaries.filter(({ id }) => !deleted.includes(id));
		const summaryOf = (id: string) => atBrook.find((summary) => summary.id === id);
		const kept = this.#conversations
			.all()
			.filter(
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
			conversation.updatedAt = Date.parse(summary.updatedAt);
			if (!conversation.needsSaving) {
				conversation.title = summary.title;
				conversation.listPosition = summary.listPosition ?? conversation.listPosition;
			}
			if (!summary.sharedBy) conversation.sharedBy = undefined;
		}
		const newHere = atBrook.filter(
			({ id }) => !kept.some((conversation) => conversation.id === id)
		);
		this.#conversations.replaceAll([...kept, ...newHere.map(notLoaded)]);
	}

	#keepOnlyThisUsers() {
		if (storedForAnotherUser(session.userId)) this.#conversations.clear();
		storeOwner(session.userId);
	}

	#report(error: unknown, signal: AbortSignal, conversation?: Conversation) {
		if (signal.aborted) return;
		if (conversation && isFailure(error, failureCodes.conversationTooLong)) {
			this.#tooLong.add(conversation.id);
			this.problem = tooLongToSave(conversation);
		} else {
			this.problem = 'Could not sync your conversations. They are still in this browser';
		}
	}
}

const tooLongToSave = ({ title }: Conversation) =>
	`“${title}” is too long to save. Start a new conversation`;

const isPending = (conversation: Conversation) =>
	conversation.messages.some((message) => message.pending);

const readyToSave = (conversation: Conversation) =>
	conversation.needsSaving && withoutPending(conversation).messages.length > 0;

function takeFromBrook(conversation: Conversation, newer: SentConversation) {
	const changedHere = conversation.needsSaving || isPending(conversation);
	if (changedHere) {
		conversation.messages = mergeMessages(messagesIn(newer), conversation.messages);
		const answered = unansweredQuestion(conversation.messages, conversation.shownMessageId);
		if (answered) {
			conversation.shownMessageId = newestEndAfter(conversation.messages, answered).id;
		}
		if (!newer.sharedBy) conversation.sharedBy = undefined;
	} else {
		conversation.title = newer.title;
		conversation.messages = messagesIn(newer);
		conversation.shownMessageId = newer.shownMessageId;
		conversation.equityResearchModel = newer.equityResearchModel;
		conversation.sharedBy = newer.sharedBy;
		conversation.updatedAt = Date.parse(newer.updatedAt);
		conversation.listPosition = newer.listPosition ?? conversation.listPosition;
	}
	conversation.version = newer.version;
	conversation.needsLoading = false;
}
