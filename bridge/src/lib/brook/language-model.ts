import type { components } from '../protocol/conversations-api.ts';
import { reply, type AnswerIds, type ReplyUpdate, type Turn } from './client.ts';

type Shapes = components['schemas'];

export function askLanguageModel(
	turns: Turn[],
	answerIds: AnswerIds,
	token: string,
	signal: AbortSignal
): AsyncGenerator<ReplyUpdate> {
	const question: Shapes['LanguageModelQuestion'] = { messages: turns, answerIds };
	return reply('/v1/language-model', question, token, signal);
}
