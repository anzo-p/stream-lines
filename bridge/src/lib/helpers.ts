const minuteMs = 60_000;
const hourMs = 60 * minuteMs;
const dayMs = 24 * hourMs;
const relative = new Intl.RelativeTimeFormat('en', { numeric: 'always' });
const invisibleOrReorderingCharacters =
	// u200D, the zero-width joiner for emojis allowed
	/[\u00AD\u200B\u200C\u200E\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFEFF\u{E0000}-\u{E007F}]/gu;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function ago(count: number, unit: Intl.RelativeTimeFormatUnit): string {
	return relative.format(-Math.floor(count), unit);
}

export const codePointCount = (text: string): number => [...text].length;

export async function copied(text: string): Promise<boolean> {
	try {
		await navigator.clipboard.writeText(text);
		return true;
	} catch {
		return false;
	}
}

export const dateAndTime = (date: Date): string =>
	date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });

export const isUuid = (text: string): boolean => uuid.test(text);

export const sleep = (ms: number): Promise<void> =>
	new Promise((resolve) => setTimeout(resolve, ms));

export function timeAgo(then: number, now: number): string {
	const elapsedMs = now - then;
	if (elapsedMs < minuteMs) return 'just now';
	if (elapsedMs < hourMs) return ago(elapsedMs / minuteMs, 'minute');
	if (elapsedMs < dayMs) return ago(elapsedMs / hourMs, 'hour');
	const days = elapsedMs / dayMs;
	if (days < 7) return ago(days, 'day');
	if (days < 30) return ago(days / 7, 'week');
	if (days < 365) return ago(days / 30, 'month');
	return ago(days / 365, 'year');
}

export const withId =
	(id: string | null) =>
	(item: { id: string }): boolean =>
		item.id === id;

export const withoutInvisibleCharacters = (text: string): string =>
	text.replace(invisibleOrReorderingCharacters, '');

export const wordCount = (text: string): number => text.split(/\s+/).filter(Boolean).length;
