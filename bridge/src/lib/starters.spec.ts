import { describe, expect, it } from 'vitest';
import { pickStarters, type Sections } from './starters.ts';

const level = (...starters: string[]) => ({ wanted: starters.length, starters });
const sections: Sections = {
	market: { simple: level('m1', 'm2'), deep: level('M1', 'M2') },
	financials: { simple: level('f1', 'f2'), deep: level('F1', 'F2') },
	joined: { simple: level('j1', 'j2'), deep: level('J1', 'J2') }
};
const first = () => 0;

describe('pickStarters', () => {
	it('picks one from each list', () => {
		expect(pickStarters([], first, sections)).toEqual(['m1', 'M1', 'f1', 'F1', 'j1', 'J1']);
	});

	it('leaves out the ones shown before, while others are left', () => {
		expect(pickStarters(['m1', 'M1', 'f1', 'F1', 'j1', 'J1'], first, sections)).toEqual([
			'm2',
			'M2',
			'f2',
			'F2',
			'j2',
			'J2'
		]);
	});

	it('shows a starter again rather than none', () => {
		const one = { ...sections, joined: { simple: level('j1'), deep: level() } };

		expect(pickStarters(['j1'], first, one)).toContain('j1');
	});

	it('skips lists that are empty', () => {
		const empty: Sections = {
			market: { simple: level('m1'), deep: level() },
			financials: { simple: level(), deep: level() },
			joined: { simple: level(), deep: level() }
		};

		expect(pickStarters([], first, empty)).toEqual(['m1']);
	});

	it('picks one from each list in the shared file', () => {
		expect(pickStarters()).toHaveLength(6);
	});
});
