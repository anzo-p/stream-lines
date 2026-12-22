import { deletePreferences } from './brook/preferences.ts';
import { requireAccessToken } from './session/session.svelte.ts';

/** Has Brook delete the preferences noted from the user's equity research questions. */
export async function forgetPreferences(signal: AbortSignal) {
	await deletePreferences(await requireAccessToken(signal), signal);
}
