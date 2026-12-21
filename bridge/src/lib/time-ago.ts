const minuteMs = 60_000;
const hourMs = 60 * minuteMs;
const dayMs = 24 * hourMs;
const relative = new Intl.RelativeTimeFormat('en', { numeric: 'always' });

/** Such as "5 minutes ago", in the largest unit that fits: minutes, hours, days, weeks, months or years. */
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

function ago(count: number, unit: Intl.RelativeTimeFormatUnit): string {
	return relative.format(-Math.floor(count), unit);
}
