import { suggestQuestions, type QuestionSuggestions } from './brook/client.ts';
import { conversations } from './conversations/store.svelte.ts';
import { requireAccessToken, session } from './session/session.svelte.ts';

export function ask(prompt: string): boolean {
	if (!session.signedIn) {
		session.problem = 'Sign in to ask';
		return false;
	}
	void conversations.send(prompt);
	return true;
}

export async function suggest(draft: string, signal: AbortSignal): Promise<QuestionSuggestions> {
	return suggestQuestions(draft, await requireAccessToken(signal), signal);
}
