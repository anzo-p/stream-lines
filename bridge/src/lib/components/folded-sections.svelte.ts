import { SvelteSet } from 'svelte/reactivity';

const foldedSectionsKey = 'bridge.foldedSections';

export const foldedSections = new SvelteSet<string>(storedFoldedSections());

export function toggleFolded(section: string) {
	if (!foldedSections.delete(section)) foldedSections.add(section);
	localStorage.setItem(foldedSectionsKey, JSON.stringify([...foldedSections]));
}

function storedFoldedSections(): string[] {
	if (typeof localStorage === 'undefined') return [];
	try {
		const stored: unknown = JSON.parse(localStorage.getItem(foldedSectionsKey) ?? '[]');
		return Array.isArray(stored) ? stored.filter((section) => typeof section === 'string') : [];
	} catch {
		return [];
	}
}
