import type { Conversation } from '../conversations.svelte.ts';
import type { Message } from '../message-tree.ts';
import type { components } from './conversations-api.ts';
import { request } from './client.ts';

type Shapes = components['schemas'];

export type SentConversation = Shapes['Conversation'];
export type ConversationSummary = Shapes['ConversationSummary'];

const path = '/v1/conversations';

export async function listConversations(
	token: string,
	signal: AbortSignal
): Promise<ConversationSummary[]> {
	const response = await request('GET', path, token, signal);
	return ((await response.json()) as Shapes['ConversationList']).conversations;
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
	return ((await response.json()) as Shapes['SavedVersion']).version;
}

export async function deleteConversation(id: string, token: string, signal: AbortSignal) {
	await request('DELETE', `${path}/${id}`, token, signal);
}

export function toSent(conversation: Conversation): SentConversation {
	const { id, version, title, mode, equityResearchModel } = conversation;
	const { messages, shownMessageId } = withoutPending(conversation);
	return {
		id,
		version,
		title,
		mode,
		...(equityResearchModel ? { equityResearchModel } : {}),
		updatedAt: new Date(conversation.updatedAt).toISOString(),
		shownMessageId,
		messages: messages.map(({ id, parentId, role, text, progress, failure, answeredAt }) => ({
			id,
			parentId,
			role,
			text,
			...(progress.length > 0 ? { progress } : {}),
			...(failure ? { failure } : {}),
			...(answeredAt !== null ? { answeredAt: new Date(answeredAt).toISOString() } : {})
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
		pending: false,
		answeredAt: message.answeredAt ? Date.parse(message.answeredAt) : null
	}));
}
