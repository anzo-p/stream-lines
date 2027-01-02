import type { components } from '../protocol/conversations-api.ts';
import type { Guidance } from '../protocol/guidance.ts';
import { reply, request, type AnswerIds, type ReplyUpdate, type Turn } from './client.ts';

type Shapes = components['schemas'];

export type QuestionSuggestions = Shapes['QuestionSuggestions'];

const path = '/v1/equity-research';

export function askEquityResearchAgent(
	prompt: string,
	turns: Turn[],
	model: string | undefined,
	guidance: Guidance,
	answerIds: AnswerIds,
	token: string,
	signal: AbortSignal
): AsyncGenerator<ReplyUpdate> {
	const question: Shapes['EquityResearchQuestion'] = {
		prompt,
		answerIds,
		...(model ? { model } : {}),
		guidance,
		...(turns.length ? { turns } : {})
	};
	return reply(path, question, token, signal);
}

export async function suggestQuestions(
	draft: string,
	token: string,
	signal: AbortSignal
): Promise<QuestionSuggestions> {
	const body: Shapes['QuestionDraft'] = { draft };
	const response = await request('POST', `${path}/suggestions`, token, signal, body);
	return (await response.json()) as QuestionSuggestions;
}

export async function stopEquityResearchAnswer(
	questionId: string,
	token: string,
	signal: AbortSignal
) {
	const body: Shapes['AnswerStop'] = { questionId };
	await request('POST', `${path}/stop`, token, signal, body);
}

export async function deletePreferences(token: string, signal: AbortSignal) {
	await request('DELETE', `${path}/preferences`, token, signal);
}
