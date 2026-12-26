import type { Conversation } from './store.svelte.ts';

export type Side = 'above' | 'below';

/** Between a conversation put at either end of the list and the one next to it. */
const roomAtTheEnds = 60_000;

/** Highest position first. Equal positions keep the same order everywhere. */
export const inListOrder = (conversations: Conversation[]): Conversation[] =>
	conversations.toSorted((a, b) => b.listPosition - a.listPosition || a.id.localeCompare(b.id));

/** Above every other conversation, and no lower than the current time in milliseconds. */
export const topPosition = (conversations: Conversation[], now = Date.now()): number =>
	Math.max(now, ...conversations.map(({ listPosition }) => listPosition + roomAtTheEnds));

/**
 * The position that puts the moved conversation above or below the target in the listed order,
 * or null when it is there already.
 */
export function positionNextTo(
	listed: Conversation[],
	movedId: string,
	targetId: string,
	side: Side
): number | null {
	const moved = listed.findIndex(({ id }) => id === movedId);
	const others = listed.filter(({ id }) => id !== movedId);
	const target = others.findIndex(({ id }) => id === targetId);
	if (moved === -1 || target === -1) return null;
	const belowIndex = side === 'above' ? target : target + 1;
	const above: Conversation | undefined = others[belowIndex - 1];
	const below: Conversation | undefined = others[belowIndex];
	if (above === listed[moved - 1] && below === listed[moved + 1]) return null;
	if (above && below) return (above.listPosition + below.listPosition) / 2;
	if (below) return below.listPosition + roomAtTheEnds;
	return above ? above.listPosition - roomAtTheEnds : null;
}
