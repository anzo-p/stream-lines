import type { Conversation } from '../conversations.svelte.ts';
import type { Message } from '../message-tree.ts';
import { request, type BrookFailure } from './client.ts';

export type SentConversation = ConversationSummary & {
	tugModel?: string;
	shownMessageId: string;
	messages: SentMessage[];
};

export type ConversationSummary = Pick<Conversation, 'id' | 'version' | 'title' | 'mode'> & {
	updatedAt: string;
};

type SentMessage = Pick<Message, 'id' | 'parentId' | 'role' | 'text'> & {
	progress?: string[];
	failure?: BrookFailure;
};

const path = '/v1/conversations';

export async function listConversations(
	token: string,
	signal: AbortSignal
): Promise<ConversationSummary[]> {
	const response = await request('GET', path, token, signal);
	return ((await response.json()) as { conversations: ConversationSummary[] }).conversations;
}

export async function getConversation(
	id: string,
	token: string,
	signal: AbortSignal
): Promise<SentConversation> {
	const response = await request('GET', `${path}/${id}`, token, signal);
	return (await response.json()) as SentConversation;
}

/** Returns the new version. */
export async function putConversation(
	conversation: SentConversation,
	token: string,
	signal: AbortSignal
): Promise<number> {
	const response = await request('PUT', `${path}/${conversation.id}`, token, signal, conversation);
	return ((await response.json()) as { version: number }).version;
}

export async function deleteConversation(id: string, token: string, signal: AbortSignal) {
	await request('DELETE', `${path}/${id}`, token, signal);
}

export function toSent(conversation: Conversation): SentConversation {
	const { id, version, title, mode, tugModel } = conversation;
	const { messages, shownMessageId } = withoutPending(conversation);
	return {
		id,
		version,
		title,
		mode,
		...(tugModel ? { tugModel } : {}),
		updatedAt: new Date(conversation.updatedAt).toISOString(),
		shownMessageId,
		messages: messages.map(({ id, parentId, role, text, progress, failure }) => ({
			id,
			parentId,
			role,
			text,
			...(progress.length > 0 ? { progress } : {}),
			...(failure ? { failure } : {})
		}))
	};
}

export function withoutPending({
	messages,
	shownMessageId
}: Pick<Conversation, 'messages' | 'shownMessageId'>) {
	const pending = messages.find((message) => message.pending);
	return {
		messages: messages.filter((message) => !message.pending),
		shownMessageId:
			pending?.id === shownMessageId ? (pending.parentId ?? shownMessageId) : shownMessageId
	};
}

export function messagesIn(sent: SentConversation): Message[] {
	return sent.messages.map((message) => ({
		...message,
		progress: message.progress ?? [],
		failure: message.failure ?? null,
		pending: false
	}));
}
