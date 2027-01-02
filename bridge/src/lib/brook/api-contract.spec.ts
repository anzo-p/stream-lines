import { afterEach, describe, expect, it, vi } from 'vitest';
import conversationsApi from '../../../../protocol/conversations/conversations-api.v1.json';
import equityResearchAgentApi from '../../../../protocol/conversations/equity-research-agent-api.v1.json';
import replyStream from '../../../../protocol/conversations/reply-stream.v1.schema.json';
import {
	describedCallOf,
	describedCalls,
	expectCallAsDescribed,
	expectToFit
} from '../testing/api-contract.ts';
import type { Guidance } from '../protocol/guidance.ts';
import { BrookError, type Turn } from './client.ts';
import {
	deleteConversation,
	getConversation,
	listConversations,
	putConversation,
	type SentConversation
} from './conversations.ts';
import {
	askEquityResearchAgent,
	deletePreferences,
	stopEquityResearchAnswer,
	suggestQuestions
} from './equity-research.ts';
import { askLanguageModel } from './language-model.ts';
import {
	getSharedAnswer,
	keepSharedAnswer,
	shareAnswer,
	stopSharingAnswer
} from './shared-answers.ts';
import { streamOf } from '../testing/stream-of.ts';
import { succinctConversationTitle } from './titles.ts';

const schemas = conversationsApi.components.schemas;
const conversation = schemas.Conversation.examples[0] as SentConversation;
const [answerIds] = schemas.AnswerIds.examples;
const [sharedAnswer] = schemas.SharedAnswer.examples;
const signal = new AbortController().signal;

const done = replyStream.examples.find(({ event }) => event === 'done')!;
const answered = () => streamOf(`event: done\ndata: ${JSON.stringify(done.data)}\n\n`);

function describedBrook() {
	const replies: Record<string, () => Response> = {
		'GET /v1/conversations': () => Response.json(schemas.ConversationList.examples[0]),
		'GET /v1/conversations/{id}': () => Response.json(conversation),
		'PUT /v1/conversations/{id}': () => Response.json(schemas.SavedVersion.examples[0]),
		'DELETE /v1/conversations/{id}': () => new Response(null, { status: 204 }),
		'POST /v1/equity-research': () => new Response(answered()),
		'POST /v1/equity-research/suggestions': () =>
			Response.json(equityResearchAgentApi.components.schemas.QuestionSuggestions.examples[0]),
		'POST /v1/equity-research/stop': () => new Response(null, { status: 204 }),
		'DELETE /v1/equity-research/preferences': () => new Response(null, { status: 204 }),
		'POST /v1/language-model': () => new Response(answered()),
		'POST /v1/shared-answers': () => Response.json({ ...sharedAnswer, sharedByYou: true }),
		'GET /v1/shared-answers/{id}': () => Response.json(sharedAnswer),
		'DELETE /v1/shared-answers/{id}': () => new Response(null, { status: 204 }),
		'POST /v1/shared-answers/{id}/copy': () => Response.json(conversation),
		'POST /v1/titles': () => Response.json(schemas.Title.examples[0])
	};
	const made: string[] = [];
	vi.stubGlobal(
		'fetch',
		vi.fn((path: string, init: RequestInit) => {
			expectCallAsDescribed(path, init);
			const call = describedCallOf(init.method!, path);
			made.push(call);
			return Promise.resolve(replies[call]());
		})
	);
	return made;
}

async function finish(updates: AsyncGenerator<unknown>) {
	while (!(await updates.next()).done);
}

afterEach(() => vi.unstubAllGlobals());

describe('Brook API', () => {
	it('is called by Bridge for each call it describes, as it describes it', async () => {
		const made = describedBrook();
		const question = [{ role: 'user' as const, content: 'What is a stock index?' }];
		await finish(askLanguageModel(question, answerIds, 'token', signal));
		const [, followUp] = schemas.EquityResearchQuestion.examples;
		await finish(
			askEquityResearchAgent(
				followUp.prompt,
				followUp.turns as Turn[],
				'nova',
				followUp.guidance as Guidance,
				answerIds,
				'token',
				signal
			)
		);
		expect(await suggestQuestions('how is apple doing', 'token', signal)).toEqual(
			equityResearchAgentApi.components.schemas.QuestionSuggestions.examples[0]
		);
		const [{ question: firstQuestion }] = schemas.QuestionToTitle.examples;
		expect(await succinctConversationTitle(firstQuestion, 'token', signal)).toBe(
			schemas.Title.examples[0].title
		);
		await stopEquityResearchAnswer(schemas.AnswerStop.examples[0].questionId, 'token', signal);
		await deletePreferences('token', signal);
		expect(await listConversations('token', signal)).toEqual(
			schemas.ConversationList.examples[0].conversations
		);
		expect(await getConversation(conversation.id, 'token', signal)).toEqual(conversation);
		expect(await putConversation(conversation, 'token', signal)).toBe(
			schemas.SavedVersion.examples[0].version
		);
		await deleteConversation(conversation.id, 'token', signal);
		const [answerToShare] = schemas.AnswerToShare.examples;
		expect(await shareAnswer(answerToShare, 'token', signal)).toMatchObject({ sharedByYou: true });
		expect(await getSharedAnswer(sharedAnswer.id, 'token', signal)).toEqual(sharedAnswer);
		expect(await keepSharedAnswer(sharedAnswer.id, 'token', signal)).toEqual(conversation);
		await stopSharingAnswer(sharedAnswer.id, 'token', signal);

		expect(made.sort()).toEqual([...describedCalls].sort());
	});

	it('gives the reason of a refusal that the API describes', async () => {
		const failure = { code: 'conversation_outdated', message: 'Saved elsewhere since' };
		expectToFit('#/components/schemas/Failure', failure);
		vi.stubGlobal('fetch', () => Promise.resolve(Response.json(failure, { status: 409 })));
		const refusal: unknown = await putConversation(conversation, 'token', signal).catch(
			(error: unknown) => error
		);
		expect(refusal).toBeInstanceOf(BrookError);
		expect((refusal as BrookError).failure).toEqual(failure);
	});
});
