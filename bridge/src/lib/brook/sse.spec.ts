import { describe, expect, it } from 'vitest';
import { readServerEvents } from './sse.ts';
import { streamOf } from './stream-of.ts';

async function eventsOf(...chunks: string[]) {
	const events = [];
	for await (const event of readServerEvents(streamOf(...chunks))) events.push(event);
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

	it('drops an event that never finished', async () => {
		expect(await eventsOf('event: answer\ndata: {"answer"')).toEqual([]);
	});
});
