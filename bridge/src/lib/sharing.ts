import { resolve } from '$app/paths';
import {
	getSharedAnswer,
	shareAnswer,
	stopSharingAnswer,
	type SharedAnswer
} from './brook/shared-answers.ts';
import { requireAccessToken } from './session/session.svelte.ts';

export type { SharedAnswer };

export async function share(
	conversationId: string,
	answerId: string,
	signal: AbortSignal
): Promise<SharedAnswer> {
	const token = await requireAccessToken(signal);
	return shareAnswer({ conversationId, answerId }, token, signal);
}

export async function openShared(id: string, signal: AbortSignal): Promise<SharedAnswer> {
	return getSharedAnswer(id, await requireAccessToken(signal), signal);
}

export async function stopSharing(id: string, signal: AbortSignal) {
	await stopSharingAnswer(id, await requireAccessToken(signal), signal);
}

export function linkTo(id: string): string {
	return new URL(resolve('/shared/[sharedAnswerId]', { sharedAnswerId: id }), location.origin).href;
}

/** Copies the text, and says whether the browser let it. */
export async function copied(text: string): Promise<boolean> {
	try {
		await navigator.clipboard.writeText(text);
		return true;
	} catch {
		return false;
	}
}
