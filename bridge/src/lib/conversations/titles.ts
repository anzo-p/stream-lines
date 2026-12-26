import { succinctConversationTitle } from '../brook/client.ts';
import { wordCount } from '../helpers.ts';
import { titles } from '../protocol/settings.ts';
import { freshAccessToken } from '../session/session.svelte.ts';

const titleLength = 60;

export const titleOf = (question: string) =>
	question.length > titleLength ? question.slice(0, titleLength - 1) + '…' : question;

export const needsShorterTitle = (title: string) => wordCount(title) > titles.maxWords;

export async function shorterTitle(question: string, signal: AbortSignal): Promise<string | null> {
	try {
		return await succinctConversationTitle(question, await freshAccessToken(), signal);
	} catch {
		return null;
	}
}
