import type { components } from '../protocol/conversations-api.ts';
import { request } from './client.ts';

type Shapes = components['schemas'];

export type SharedAnswer = Shapes['SharedAnswer'];

const path = '/v1/shared-answers';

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
	const response = await request('GET', `${path}/${id}`, token, signal);
	return (await response.json()) as SharedAnswer;
}

export async function stopSharingAnswer(id: string, token: string, signal: AbortSignal) {
	await request('DELETE', `${path}/${id}`, token, signal);
}
