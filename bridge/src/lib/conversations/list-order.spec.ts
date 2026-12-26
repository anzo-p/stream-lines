import { describe, expect, it } from 'vitest';
import { inListOrder, positionNextTo, topPosition, type Side } from './list-order.ts';
import type { Conversation } from './store.svelte.ts';

/** Conversations a, b, c… listed in that order. */
const listOf = (count: number): Conversation[] =>
	Array.from(
		{ length: count },
		(_, index) =>
			({
				id: String.fromCharCode(97 + index),
				listPosition: (count - index) * 1000
			}) as Conversation
	);

const idsOf = (conversations: Conversation[]) => conversations.map(({ id }) => id).join('');

/** The listed order after the move, or null when nothing moves. */
function afterMoving(listed: Conversation[], movedId: string, targetId: string, side: Side) {
	const listPosition = positionNextTo(listed, movedId, targetId, side);
	if (listPosition === null) return null;
	const moved = listed.map((conversation) =>
		conversation.id === movedId ? { ...conversation, listPosition } : conversation
	);
	return idsOf(inListOrder(moved));
}

describe('positionNextTo', () => {
	it('puts a conversation above, between or below the others', () => {
		const abcd = listOf(4);
		expect(afterMoving(abcd, 'd', 'a', 'above')).toBe('dabc');
		expect(afterMoving(abcd, 'a', 'c', 'above')).toBe('bacd');
		expect(afterMoving(abcd, 'a', 'c', 'below')).toBe('bcad');
		expect(afterMoving(abcd, 'd', 'b', 'below')).toBe('abdc');
		expect(afterMoving(abcd, 'a', 'd', 'below')).toBe('bcda');
	});

	it('leaves a conversation that is there already', () => {
		const abc = listOf(3);
		expect(afterMoving(abc, 'b', 'a', 'below')).toBeNull();
		expect(afterMoving(abc, 'b', 'c', 'above')).toBeNull();
		expect(afterMoving(abc, 'b', 'b', 'above')).toBeNull();
	});

	it('moves only a listed conversation, and only next to another listed one', () => {
		const abc = listOf(3);
		expect(afterMoving(abc, 'x', 'a', 'above')).toBeNull();
		expect(afterMoving(abc, 'a', 'x', 'below')).toBeNull();
	});
});

describe('topPosition', () => {
	it('is above every conversation, and no lower than the current time', () => {
		expect(topPosition([], 5)).toBe(5);
		expect(topPosition(listOf(2), 5)).toBeGreaterThan(2000);
		expect(topPosition(listOf(2), 10 ** 13)).toBe(10 ** 13);
	});
});

describe('inListOrder', () => {
	it('lists equal positions in the same order, whatever order they came in', () => {
		const [a, b] = listOf(2).map((conversation) => ({ ...conversation, listPosition: 1 }));
		expect(idsOf(inListOrder([b, a]))).toBe('ab');
		expect(idsOf(inListOrder([a, b]))).toBe('ab');
	});
});
