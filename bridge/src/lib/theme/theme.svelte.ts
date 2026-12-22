const themes = ['dark', 'light'] as const;
type Theme = (typeof themes)[number];

const themeKey = 'bridge.theme';

export const theme = $state({ current: storedTheme() });

function storedTheme(): Theme {
	const stored = typeof localStorage === 'undefined' ? null : localStorage.getItem(themeKey);
	return themes.find((known) => known === stored) ?? 'dark';
}

/** layout.css colors the page by the theme named on the html element. */
export function showTheme() {
	document.documentElement.dataset.theme = theme.current;
}

export function switchTheme() {
	theme.current = theme.current === 'dark' ? 'light' : 'dark';
	localStorage.setItem(themeKey, theme.current);
	showTheme();
}
