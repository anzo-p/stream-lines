import { conversations } from './conversations.svelte.ts';
import { session } from './session.svelte.ts';

/** Returns false to keep the prompt in the box, unsent. */
export function ask(prompt: string): boolean {
	if (!session.signedIn) {
		session.problem = 'Sign in to ask';
		return false;
	}
	void conversations.send(prompt);
	return true;
}
