import pool from '../../../protocol/conversations/starters.json';

type Level = { wanted: number; starters: string[] };
type Section = { simple: Level; deep: Level };
export type Sections = Record<'market' | 'financials' | 'joined', Section>;

export function pickOneStarterPerLevel(
	shown: string[] = [],
	random = Math.random,
	sections: Sections = pool.sections
): string[] {
	const lists = Object.values(sections).flatMap(({ simple, deep }) => [
		simple.starters,
		deep.starters
	]);
	return pickOneFromEach(lists, shown, random);
}

export function pickOneStarterPerSection(
	shown: string[] = [],
	random = Math.random,
	sections: Sections = pool.sections
): string[] {
	const lists = Object.values(sections).map(({ simple, deep }) => [
		...simple.starters,
		...deep.starters
	]);
	return pickOneFromEach(lists, shown, random);
}

function pickOneFromEach(lists: string[][], shown: string[], random: () => number): string[] {
	const picked: string[] = [];
	for (const candidates of lists) {
		const unpicked = candidates.filter((text) => !picked.includes(text));
		const unseen = unpicked.filter((text) => !shown.includes(text));
		const from = unseen.length > 0 ? unseen : unpicked;
		if (from.length > 0) picked.push(from[Math.floor(random() * from.length)]);
	}
	return picked;
}
