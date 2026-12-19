import { createHash } from 'node:crypto';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { streamKeepaliveMs } from '../conversation.ts';
import { askChat, askMarketData, BrookError } from './client.ts';
import { streamOf } from './stream-of.ts';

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

afterEach(() => {
	vi.unstubAllGlobals();
	vi.useRealTimers();
});

describe('askChat', () => {
	it('streams the text and sends the whole conversation with the token', async () => {
		const fetch = brookReplies(
			200,
			'event: delta\ndata: {"text":"Hel"}\n\n',
			'event: delta\ndata: {"text":"lo"}\n\nevent: done\ndata: {"stop_reason":"end_turn"}\n\n'
		);
		const turns = [{ role: 'user' as const, content: 'Hyvää päivää 🙂' }];
		expect(await collect(askChat(turns, 'token', signal))).toEqual([
			{ kind: 'text', text: 'Hel' },
			{ kind: 'text', text: 'lo' }
		]);
		const [path, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
		const headers = new Headers(init.headers);
		expect(path).toBe('/v1/chat');
		expect(headers.get('authorization')).toBe('Bearer token');
		expect(JSON.parse(init.body as string)).toEqual({ messages: turns, stream: true });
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
		const failure = failureOf(askChat([{ role: 'user', content: 'Hi' }], 'token', signal));
		await vi.waitFor(() => expect(fetch).toHaveBeenCalled());
		await vi.advanceTimersByTimeAsync(3 * streamKeepaliveMs);

		expect(await failure).toEqual({
			code: 'silent',
			message: 'Brook stopped responding. Try again'
		});
	});

	it('fails when the stream ends without done', async () => {
		brookReplies(200, 'event: delta\ndata: {"text":"Hel"}\n\n');
		expect((await failureOf(askChat([], 't', signal))).code).toBe('incomplete');
	});
});

describe('askMarketData', () => {
	it('streams progress, then the answer', async () => {
		brookReplies(
			200,
			'event: progress\ndata: {"message":"Running query 1"}\n\n',
			'event: answer\ndata: {"answer":"**Up** 2%","query_ids":["q1"]}\n\n'
		);
		expect(await collect(askMarketData('Why?', undefined, 't', signal))).toEqual([
			{ kind: 'progress', message: 'Running query 1' },
			{ kind: 'answer', answer: '**Up** 2%', queryIds: ['q1'] }
		]);
	});

	it("passes on Brook's failures", async () => {
		brookReplies(503, '{"code":"tug_offline","message":"Tug is not running. Try again later"}');
		expect(await failureOf(askMarketData('Why?', 'nova', 't', signal))).toEqual({
			code: 'tug_offline',
			message: 'Tug is not running. Try again later'
		});
	});

	it('names the failure when the firewall replies without JSON', async () => {
		brookReplies(403, '<html>Forbidden</html>');
		expect((await failureOf(askMarketData('Why?', undefined, 't', signal))).code).toBe('forbidden');
	});

	it('refuses replies it cannot read', async () => {
		brookReplies(200, 'event: answer\ndata: {"answer":42}\n\n');
		expect((await failureOf(askMarketData('Why?', undefined, 't', signal))).code).toBe(
			'invalid_reply'
		);
	});
});
