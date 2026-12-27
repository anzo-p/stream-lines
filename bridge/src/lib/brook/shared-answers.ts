import type { components } from '../protocol/conversations-api.ts';
import { request } from './client.ts';

type Shapes = components['schemas'];

export type SharedAnswer = Shapes['SharedAnswer'];

const path = '/v1/shared-answers';
const pathOf = (id: string) => `${path}/${encodeURIComponent(id)}`;

export async function shareAnswer(
	answer: Shapes['AnswerToShare'],
	token: string,
	signal: AbortSignal
): Promise<SharedAnswer> {
	const response = await request('POST', path, token, signal, answer);
	return (await response.json()) as SharedAnswer;
}

export async function getSharedAnswer(
	id: string,
	token: string,
	signal: AbortSignal
): Promise<SharedAnswer> {
	const response = await request('GET', pathOf(id), token, signal);
	return (await response.json()) as SharedAnswer;
}

export async function stopSharingAnswer(id: string, token: string, signal: AbortSignal) {
	await request('DELETE', pathOf(id), token, signal);
}
