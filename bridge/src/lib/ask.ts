import { BrookError, suggestQuestions, type QuestionSuggestions } from './brook/client.ts';
import { conversations } from './conversations.svelte.ts';
import { freshAccessToken, session } from './session.svelte.ts';

export function ask(prompt: string): boolean {
	if (!session.signedIn) {
		session.problem = 'Sign in to ask';
		return false;
	}
	void conversations.send(prompt);
	return true;
}

export async function suggest(draft: string, signal: AbortSignal): Promise<QuestionSuggestions> {
	const token = await freshAccessToken();
	signal.throwIfAborted();
	if (!token) throw new BrookError({ code: 'unauthorized', message: 'Sign in again' });
	return suggestQuestions(draft, token, signal);
}
