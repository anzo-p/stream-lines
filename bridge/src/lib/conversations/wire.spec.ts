import { describe, expect, it } from 'vitest';
import { messageIn } from './wire.ts';

describe('messageIn', () => {
	it('counts an answer time that JavaScript cannot read as missing', () => {
		const answer = (answeredAt: string) =>
			messageIn({ id: 'b', parentId: 'a', role: 'assistant', text: 'x', answeredAt });

		expect(answer('2026-12-31T23:59:59Z').answeredAt).toBe(Date.parse('2026-12-31T23:59:59Z'));
		expect(answer('2026-12-31T23:59:60Z').answeredAt).toBeNull();
	});
});
