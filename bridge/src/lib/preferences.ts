import { deletePreferences } from './brook/equity-research.ts';
import { requireAccessToken } from './session/session.svelte.ts';

export async function forgetPreferences(signal: AbortSignal) {
	await deletePreferences(await requireAccessToken(signal), signal);
}
