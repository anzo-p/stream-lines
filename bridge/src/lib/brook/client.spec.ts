import { createHash } from 'node:crypto';
import { afterEach, describe, expect, it, vi } from 'vitest';
import replyStream from '../../../../protocol/conversations/reply-stream.v1.schema.json';
import conversationsApi from '../../../../protocol/conversations/conversations-api.v1.json';
import { streamKeepaliveMs } from '../protocol/settings.ts';
import { BrookError } from './client.ts';
import { askEquityResearchAgent } from './equity-research.ts';
import { askLanguageModel } from './language-model.ts';
import { streamOf } from '../testing/stream-of.ts';

type ReplyStreamEvent = { event: string; data: Record<string, unknown> };

/** The protocol's example of this event with exactly these fields. */
function example(event: string, ...fields: string[]): ReplyStreamEvent {
	const found = (replyStream.examples as ReplyStreamEvent[]).find(
		(candidate) =>
			candidate.event === event &&
			Object.keys(candidate.data).sort().join() === [...fields].sort().join()
	);
	if (!found) throw new Error(`The schema has no ${event} example with ${fields.join(', ')}`);
	return found;
}

const serverSent = (...events: ReplyStreamEvent[]) =>
	events.map(({ event, data }) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('');

function brookReplies(status: number, ...chunks: string[]) {
	const fetch = vi.fn(() => Promise.resolve(new Response(streamOf(...chunks), { status })));
	vi.stubGlobal('fetch', fetch);
	return fetch;
}

async function collect<T>(updates: AsyncGenerator<T>) {
	const all: T[] = [];
	for await (const update of updates) all.push(update);
	return all;
}

async function failureOf(updates: AsyncGenerator<unknown>) {
	const error = await collect(updates).catch((error: unknown) => error);
	expect(error).toBeInstanceOf(BrookError);
	return (error as BrookError).failure;
}

const signal = new AbortController().signal;
const [answerIds] = conversationsApi.components.schemas.AnswerIds.examples;

afterEach(() => {
	vi.unstubAllGlobals();
	vi.useRealTimers();
});

describe('askLanguageModel', () => {
	it('streams the text and sends the whole conversation with the token', async () => {
		const fetch = brookReplies(
			200,
			'event: delta\ndata: {"text":"Hel"}\n\n',
			'event: delta\ndata: {"text":"lo"}\n\n' + serverSent(example('done'))
		);
		const turns = [{ role: 'user' as const, content: 'Hyvää päivää 🙂' }];
		expect(await collect(askLanguageModel(turns, answerIds, 'token', signal))).toEqual([
			{ kind: 'text', text: 'Hel' },
			{ kind: 'text', text: 'lo' }
		]);
		const [path, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
		const headers = new Headers(init.headers);
		expect(path).toBe('/v1/language-model');
		expect(headers.get('authorization')).toBe('Bearer token');
		expect(JSON.parse(init.body as string)).toEqual({ messages: turns, answerIds });
		expect(headers.get('x-amz-content-sha256')).toBe(
			createHash('sha256')
				.update(init.body as string, 'utf8')
				.digest('hex')
		);
	});

	it('gives up when Brook falls silent past its keepalives', async () => {
		vi.useFakeTimers();
		const fetch = vi.fn(() => Promise.resolve(new Response(new ReadableStream<Uint8Array>())));
		vi.stubGlobal('fetch', fetch);
		const failure = failureOf(
			askLanguageModel([{ role: 'user', content: 'Hi' }], answerIds, 'token', signal)
		);
		await vi.waitFor(() => expect(fetch).toHaveBeenCalled());
		await vi.advanceTimersByTimeAsync(3 * streamKeepaliveMs);

		expect(await failure).toEqual({
			code: 'silent',
			message: 'Brook stopped responding. Try again'
		});
	});

	it('fails when the stream ends without done', async () => {
		brookReplies(200, 'event: delta\ndata: {"text":"Hel"}\n\n');
		expect((await failureOf(askLanguageModel([], answerIds, 't', signal))).code).toBe('incomplete');
	});
});

describe('askEquityResearchAgent', () => {
	it('reads the examples of the protocol, and skips an event it does not know', async () => {
		const guidance = example('guidance', 'guidance');
		const progress = example('progress', 'message');
		const delta = example('delta', 'text');
		const chart = { event: 'chart', data: { rows: [[1, 2]] } };
		brookReplies(200, serverSent(guidance, progress, chart, delta, example('done')));
		expect(
			await collect(askEquityResearchAgent('Why?', [], undefined, 'guided', answerIds, 't', signal))
		).toEqual([
			{ kind: 'guidance', guidance: guidance.data.guidance },
			{ kind: 'progress', message: progress.data.message },
			{ kind: 'text', text: delta.data.text }
		]);
	});

	it('skips a mode that Bridge does not know', async () => {
		const unknownMode = { event: 'guidance', data: { guidance: 'wild' } };
		brookReplies(200, serverSent(unknownMode, example('done')));
		expect(
			await collect(askEquityResearchAgent('Why?', [], undefined, 'guided', answerIds, 't', signal))
		).toEqual([]);
	});

	it('passes on the version of the conversation that Brook saved the answer to', async () => {
		const done = example('done', 'conversationVersion');
		brookReplies(200, serverSent(done));
		expect(
			await collect(askEquityResearchAgent('Why?', [], undefined, 'guided', answerIds, 't', signal))
		).toEqual([{ kind: 'saved', conversationVersion: done.data.conversationVersion }]);
	});

	it('passes on a failure in the stream', async () => {
		const failure = example('error', 'code', 'message');
		brookReplies(200, serverSent(example('progress', 'message'), failure));
		expect(
			await failureOf(
				askEquityResearchAgent('Why?', [], undefined, 'guided', answerIds, 't', signal)
			)
		).toEqual(failure.data);
	});

	it("passes on Brook's failures", async () => {
		brookReplies(
			503,
			'{"code":"equity_research_offline","message":"The equity research agent is not running. Try again later"}'
		);
		expect(
			await failureOf(askEquityResearchAgent('Why?', [], 'nova', 'guided', answerIds, 't', signal))
		).toEqual({
			code: 'equity_research_offline',
			message: 'The equity research agent is not running. Try again later'
		});
	});

	it('names the failure when the firewall replies without JSON', async () => {
		brookReplies(403, '<html>Forbidden</html>');
		expect(
			(
				await failureOf(
					askEquityResearchAgent('Why?', [], undefined, 'guided', answerIds, 't', signal)
				)
			).code
		).toBe('forbidden');
	});

	it('refuses replies it cannot read', async () => {
		brookReplies(200, 'event: delta\ndata: {"text":42}\n\n');
		expect(
			(
				await failureOf(
					askEquityResearchAgent('Why?', [], undefined, 'guided', answerIds, 't', signal)
				)
			).code
		).toBe('invalid_reply');
	});
});
