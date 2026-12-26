import type { Conversation } from './store.svelte.ts';
import { withoutPending } from './message-tree.ts';

const conversationsKey = 'bridge.conversations.v3';
const deletedKey = 'bridge.deletedConversations';
const ownerKey = 'bridge.conversationsOwner';
const quotaErrors = ['QuotaExceededError', 'NS_ERROR_DOM_QUOTA_REACHED'];

/** As stored by a Bridge from before list positions, too. */
type StoredConversation = Omit<Conversation, 'listPosition'> & { listPosition?: number };

export function loadConversations(): Conversation[] {
	if (typeof localStorage === 'undefined') return [];
	const stored = storedList<StoredConversation>(conversationsKey) ?? [];
	return stored
		.map((conversation) => ({
			...conversation,
			...withoutPending(conversation),
			listPosition: conversation.listPosition ?? conversation.updatedAt
		}))
		.filter(({ messages, needsLoading }) => messages.length > 0 || needsLoading);
}

export function storeConversations(conversations: Conversation[], openId: string | null) {
	storeFitting(conversations, openId, (json) => localStorage.setItem(conversationsKey, json));
}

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

export function deletedIds(): string[] {
	return storedList<string>(deletedKey) ?? [];
}

export function storeDeletedIds(ids: string[]) {
	localStorage.setItem(deletedKey, JSON.stringify(ids));
}

export function storedForAnotherUser(userId: string): boolean {
	const owner = localStorage.getItem(ownerKey);
	return !!owner && owner !== userId;
}

export function storeOwner(userId: string) {
	localStorage.setItem(ownerKey, userId);
}

export function forgetStored() {
	for (const key of [conversationsKey, deletedKey, ownerKey]) {
		localStorage.removeItem(key);
	}
}

function oldestOf(conversations: Conversation[]): Conversation | undefined {
	return conversations.toSorted((a, b) => a.updatedAt - b.updatedAt)[0];
}

function storedList<T>(key: string): T[] | null {
	try {
		const stored: unknown = JSON.parse(localStorage.getItem(key) ?? 'null');
		return Array.isArray(stored) ? (stored as T[]) : null;
	} catch {
		return null;
	}
}
