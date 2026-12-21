import type { components } from '../protocol/conversations-api.ts';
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
