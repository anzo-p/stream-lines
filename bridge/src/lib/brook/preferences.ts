import { request } from './client.ts';

export async function deletePreferences(token: string, signal: AbortSignal) {
	await request('DELETE', '/v1/equity-research/preferences', token, signal);
}
