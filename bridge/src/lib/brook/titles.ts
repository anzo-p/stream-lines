import type { components } from '../protocol/conversations-api.ts';
import { request } from './client.ts';

type Shapes = components['schemas'];

export async function succinctConversationTitle(
	question: string,
	token: string,
	signal: AbortSignal
): Promise<string> {
	const body: Shapes['QuestionToTitle'] = { question };
	const response = await request('POST', '/v1/titles', token, signal, body);
	return ((await response.json()) as Shapes['Title']).title;
}
