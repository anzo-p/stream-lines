import { withId } from '../helpers.ts';
import type { Conversation } from './store.svelte.ts';

export type Side = 'above' | 'below';

const roomAtTheEnds = 60_000;

export const inListOrder = (conversations: Conversation[]): Conversation[] =>
	conversations.toSorted((a, b) => b.listPosition - a.listPosition || a.id.localeCompare(b.id));

export const topPosition = (conversations: Conversation[], now = Date.now()): number =>
	Math.max(now, ...conversations.map(({ listPosition }) => listPosition + roomAtTheEnds));

export function positionNextTo(
	listed: Conversation[],
	movedId: string,
	targetId: string,
	side: Side
): number | null {
	const moved = listed.findIndex(withId(movedId));
	const others = listed.filter(({ id }) => id !== movedId);
	const target = others.findIndex(withId(targetId));
	if (moved === -1 || target === -1) return null;
	const belowIndex = side === 'above' ? target : target + 1;
	const above: Conversation | undefined = others[belowIndex - 1];
	const below: Conversation | undefined = others[belowIndex];
	if (above === listed[moved - 1] && below === listed[moved + 1]) return null;
	if (above && below) return (above.listPosition + below.listPosition) / 2;
	if (below) return below.listPosition + roomAtTheEnds;
	return above ? above.listPosition - roomAtTheEnds : null;
}
