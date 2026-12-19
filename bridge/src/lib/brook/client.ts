import { streamKeepaliveMs } from '../conversation.ts';
import { readServerEvents, StreamSilent } from './sse.ts';

const keepAliveDeadlineMs = 3 * streamKeepaliveMs;

export type ChatTurn = { role: 'user' | 'assistant'; content: string };
export type BrookFailure = { code: string; message: string };
export type ChatUpdate = { kind: 'text'; text: string };
export type MarketDataUpdate =
	{ kind: 'progress'; message: string } | { kind: 'answer'; answer: string; queryIds: string[] };

export class BrookError extends Error {
	constructor(readonly failure: BrookFailure) {
		super(failure.message);
	}
}

/** A plain chat with Brook's model. Streams the reply text in pieces. */
export async function* askChat(
	turns: ChatTurn[],
	token: string,
	signal: AbortSignal
): AsyncGenerator<ChatUpdate> {
	for await (const { event, data } of post(
		'/v1/chat',
		{ messages: turns, stream: true },
		token,
		signal
	)) {
		const payload = parse(data);
		if (event === 'delta') yield { kind: 'text', text: text(payload, 'text') };
		else if (event === 'done') return;
		else if (event === 'error') throw new BrookError(failureIn(payload));
	}
	throw incomplete();
}

/** A question to Tug about market data. Streams its progress, then the answer. */
export async function* askMarketData(
	prompt: string,
	model: string | undefined,
	token: string,
	signal: AbortSignal
): AsyncGenerator<MarketDataUpdate> {
	const body = { prompt, stream: true, ...(model ? { model } : {}) };
	for await (const { event, data } of post('/v1/market-data/chat', body, token, signal)) {
		const payload = parse(data);
		if (event === 'progress') yield { kind: 'progress', message: text(payload, 'message') };
		else if (event === 'answer') {
			const queryIds = payload.query_ids;
			yield {
				kind: 'answer',
				answer: text(payload, 'answer'),
				queryIds: Array.isArray(queryIds) ? queryIds.filter((id) => typeof id === 'string') : []
			};
			return;
		} else if (event === 'error') throw new BrookError(failureIn(payload));
	}
	throw incomplete();
}

async function* post(path: string, body: unknown, token: string, signal: AbortSignal) {
	const json = JSON.stringify(body);
	const response = await fetch(path, {
		method: 'POST',
		headers: {
			accept: 'text/event-stream',
			authorization: `Bearer ${token}`,
			'content-type': 'application/json',
			'x-amz-content-sha256': await sha256Hex(json)
		},
		body: json,
		cache: 'no-store',
		credentials: 'omit',
		referrerPolicy: 'no-referrer',
		signal
	});
	if (!response.ok || !response.body) throw new BrookError(await failureOf(response));
	try {
		yield* readServerEvents(response.body, keepAliveDeadlineMs);
	} catch (error) {
		if (error instanceof StreamSilent) throw silent();
		throw error;
	}
}

// CloudFront signs each call to Brook, but leaves hashing the body to the caller
async function sha256Hex(text: string): Promise<string> {
	const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
	return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

async function failureOf(response: Response): Promise<BrookFailure> {
	try {
		return failureIn(await response.json());
	} catch {
		// WAF and CloudFront reply without Brook's JSON.
		const byStatus: Record<number, BrookFailure> = {
			401: { code: 'unauthorized', message: 'The access token is missing or has expired' },
			403: { code: 'forbidden', message: 'The request was refused' },
			429: { code: 'busy', message: 'Too many requests. Try again in a moment' }
		};
		return (
			byStatus[response.status] ?? {
				code: 'http_error',
				message: `Brook replied ${response.status}`
			}
		);
	}
}

function parse(data: string): Record<string, unknown> {
	try {
		const payload: unknown = JSON.parse(data);
		if (payload !== null && typeof payload === 'object') return payload as Record<string, unknown>;
	} catch {
		// Falls through to the error below.
	}
	throw invalidReply();
}

function text(payload: Record<string, unknown>, field: string): string {
	const value = payload[field];
	if (typeof value !== 'string') throw invalidReply();
	return value;
}

function failureIn(payload: unknown): BrookFailure {
	const { code, message } = (payload ?? {}) as Record<string, unknown>;
	if (typeof code !== 'string' || typeof message !== 'string') throw invalidReply();
	return { code, message };
}

const invalidReply = () =>
	new BrookError({ code: 'invalid_reply', message: 'Brook sent a reply Bridge cannot read' });
const silent = () =>
	new BrookError({ code: 'silent', message: 'Brook stopped responding. Try again' });
const incomplete = () =>
	new BrookError({ code: 'incomplete', message: 'The reply ended before it was complete' });
