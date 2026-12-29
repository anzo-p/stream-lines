import { suggestQuestions, type QuestionSuggestions } from '../brook/equity-research.ts';
import { requireAccessToken } from '../session/session.svelte.ts';

export async function suggest(draft: string, signal: AbortSignal): Promise<QuestionSuggestions> {
	return suggestQuestions(draft, await requireAccessToken(signal), signal);
}
