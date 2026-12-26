import { titleConversation } from '../brook/client.ts';
import { titles } from '../protocol/settings.ts';
import { freshAccessToken } from '../session/session.svelte.ts';

const titleLength = 60;

/** The question, cut to fit: a conversation's title until Brook gives a shorter one. */
export const titleOf = (question: string) =>
	question.length > titleLength ? question.slice(0, titleLength - 1) + '…' : question;

/** Longer than any title that Brook gives, such as a question cut to fit. */
export const needsShorterTitle = (title: string) =>
	title.split(/\s+/).filter(Boolean).length > titles.maxWords;

/** A few telling words of the question, from Brook. Null when none come. */
export async function shorterTitle(question: string, signal: AbortSignal): Promise<string | null> {
	try {
		return await titleConversation(question, await freshAccessToken(), signal);
	} catch {
		return null;
	}
}
