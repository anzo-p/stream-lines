import { describe, expect, it } from 'vitest';
import { readServerEvents, StreamSilent } from './sse.ts';
import { streamOf } from '../testing/stream-of.ts';

async function eventsOf(...chunks: string[]) {
	const events = [];
	for await (const event of readServerEvents(streamOf(...chunks), 1000)) events.push(event);
	return events;
}

describe('readServerEvents', () => {
	it('joins events split across chunks and skips keepalives', async () => {
		expect(
			await eventsOf(
				'event: progress\nda',
				'ta: {"message":"Running"}\n\n:keepalive\n\n',
				'data: x\n\n'
			)
		).toEqual([
			{ event: 'progress', data: '{"message":"Running"}' },
			{ event: 'message', data: 'x' }
		]);
	});

	it('joins the lines of one data field', async () => {
		expect(await eventsOf('event: delta\ndata: a\ndata: b\n\n')).toEqual([
			{ event: 'delta', data: 'a\nb' }
		]);
	});

	it('gives up on a stream that falls silent', async () => {
		const events = readServerEvents(new ReadableStream<Uint8Array>(), 10);
		await expect(events.next()).rejects.toBeInstanceOf(StreamSilent);
	});

	it('drops an event that never finished', async () => {
		expect(await eventsOf('event: answer\ndata: {"answer"')).toEqual([]);
	});
});
