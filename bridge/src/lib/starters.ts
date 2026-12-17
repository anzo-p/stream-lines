import pool from '../../../protocol/starters.json';

type Level = { wanted: number; starters: string[] };
type Section = { simple: Level; deep: Level };
export type Sections = Record<'market' | 'financials' | 'joined', Section>;

/** One random starter from each list. Leaves out the ones shown before, while others are left. */
export function pickStarters(
	shown: string[] = [],
	random = Math.random,
	sections: Sections = pool.sections
): string[] {
	const picked: string[] = [];
	for (const candidates of Object.values(sections).flatMap(({ simple, deep }) => [
		simple.starters,
		deep.starters
	])) {
		const unpicked = candidates.filter((text) => !picked.includes(text));
		const unseen = unpicked.filter((text) => !shown.includes(text));
		const from = unseen.length > 0 ? unseen : unpicked;
		if (from.length > 0) picked.push(from[Math.floor(random() * from.length)]);
	}
	return picked;
}
