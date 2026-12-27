import { failureCodes, streamKeepaliveMs } from '../protocol/settings.ts';
import type { components } from '../protocol/conversations-api.ts';
import { readServerEvents, StreamSilent } from './sse.ts';

type Shapes = components['schemas'];

const keepAliveDeadlineMs = 3 * streamKeepaliveMs;

export type Turn = Shapes['Turn'];
export type BrookFailure = Shapes['Failure'];
export type ReplyUpdate =
	| { kind: 'progress'; message: string }
	| { kind: 'text'; text: string }
	| { kind: 'saved'; conversationVersion: number };

export type AnswerIds = Shapes['AnswerIds'];
export type QuestionSuggestions = Shapes['QuestionSuggestions'];

export class BrookError extends Error {
	constructor(readonly failure: BrookFailure) {
		super(failure.message);
	}
}

export function isFailure(error: unknown, code: string): boolean {
	return error instanceof BrookError && error.failure.code === code;
}

export function asFailure(error: unknown): BrookFailure {
	return error instanceof BrookError
		? error.failure
		: { code: 'network', message: 'Could not reach Brook' };
}

export function askLanguageModel(
	turns: Turn[],
	answerIds: AnswerIds,
	token: string,
	signal: AbortSignal
): AsyncGenerator<ReplyUpdate> {
	const question: Shapes['LanguageModelQuestion'] = { messages: turns, answerIds };
	return reply('/v1/language-model', question, token, signal);
}

export function askEquityResearchAgent(
	prompt: string,
	turns: Turn[],
	model: string | undefined,
	answerIds: AnswerIds,
	token: string,
	signal: AbortSignal
): AsyncGenerator<ReplyUpdate> {
	const question: Shapes['EquityResearchQuestion'] = {
		prompt,
		answerIds,
		...(model ? { model } : {}),
		...(turns.length ? { turns } : {})
	};
	return reply('/v1/equity-research', question, token, signal);
}

export async function suggestQuestions(
	draft: string,
	token: string,
	signal: AbortSignal
): Promise<QuestionSuggestions> {
	const body: Shapes['QuestionDraft'] = { draft };
	const response = await request('POST', '/v1/equity-research/suggestions', token, signal, body);
	return (await response.json()) as QuestionSuggestions;
}

export async function succinctConversationTitle(
	question: string,
	token: string,
	signal: AbortSignal
): Promise<string> {
	const body: Shapes['QuestionToTitle'] = { question };
	const response = await request('POST', '/v1/titles', token, signal, body);
	return ((await response.json()) as Shapes['Title']).title;
}

export async function stopEquityResearchAnswer(
	questionId: string,
	token: string,
	signal: AbortSignal
) {
	const body: Shapes['AnswerStop'] = { questionId };
	await request('POST', '/v1/equity-research/stop', token, signal, body);
}

async function* reply(
	path: string,
	body: unknown,
	token: string,
	signal: AbortSignal
): AsyncGenerator<ReplyUpdate> {
	for await (const { event, data } of post(path, body, token, signal)) {
		switch (event) {
			case 'progress':
				yield { kind: 'progress', message: text(parse(data), 'message') };
				break;
			case 'delta':
				yield { kind: 'text', text: text(parse(data), 'text') };
				break;
			case 'done': {
				const version = parse(data).conversationVersion;
				if (typeof version === 'number') yield { kind: 'saved', conversationVersion: version };
				return;
			}
			case 'error':
				throw new BrookError(failureIn(parse(data)));
		}
	}
	throw incomplete();
}

async function* post(path: string, body: unknown, token: string, signal: AbortSignal) {
	const response = await request('POST', path, token, signal, body, 'text/event-stream');
	if (!response.body) throw incomplete();
	try {
		yield* readServerEvents(response.body, keepAliveDeadlineMs);
	} catch (error) {
		if (error instanceof StreamSilent) throw silent();
		throw error;
	}
}

export async function request(
	method: 'GET' | 'POST' | 'PUT' | 'DELETE',
	path: string,
	token: string,
	signal: AbortSignal,
	body?: unknown,
	accept = 'application/json'
): Promise<Response> {
	const headers: Record<string, string> = { accept, authorization: `Bearer ${token}` };
	const json = body === undefined ? undefined : JSON.stringify(body);
	if (json !== undefined) headers['content-type'] = 'application/json';
	const cloudFrontSignsTheBody = method === 'POST' || method === 'PUT';
	if (cloudFrontSignsTheBody) headers['x-amz-content-sha256'] = await sha256Hex(json ?? '');
	const response = await fetch(path, {
		method,
		headers,
		body: json,
		cache: 'no-store',
		credentials: 'omit',
		referrerPolicy: 'no-referrer',
		signal
	});
	if (!response.ok) throw new BrookError(await failureOf(response));
	return response;
}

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
			401: {
				code: failureCodes.unauthorized,
				message: 'The access token is missing or has expired'
			},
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
