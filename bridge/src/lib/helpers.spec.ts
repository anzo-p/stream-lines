import { describe, expect, it } from 'vitest';
import { codePointCount, isUuid, timeAgo, withId, wordCount } from './helpers.ts';

const now = Date.parse('2026-12-21T12:00:00Z');
const minute = 60_000;
const hour = 60 * minute;
const day = 24 * hour;

describe('timeAgo', () => {
	it('says just now for the first minute, also when the clock is a little behind', () => {
		expect(timeAgo(now - 59_000, now)).toBe('just now');
		expect(timeAgo(now + 30_000, now)).toBe('just now');
	});

	it('uses the largest unit that fits', () => {
		expect(timeAgo(now - minute, now)).toBe('1 minute ago');
		expect(timeAgo(now - 59 * minute, now)).toBe('59 minutes ago');
		expect(timeAgo(now - 2 * hour, now)).toBe('2 hours ago');
		expect(timeAgo(now - day, now)).toBe('1 day ago');
		expect(timeAgo(now - 13 * day, now)).toBe('1 week ago');
		expect(timeAgo(now - 29 * day, now)).toBe('4 weeks ago');
		expect(timeAgo(now - 45 * day, now)).toBe('1 month ago');
		expect(timeAgo(now - 364 * day, now)).toBe('12 months ago');
		expect(timeAgo(now - 800 * day, now)).toBe('2 years ago');
	});
});

describe('codePointCount', () => {
	it('counts an emoji as one, as Brook does', () => {
		expect(codePointCount('a📈')).toBe(2);
	});
});

describe('isUuid', () => {
	it('accepts only a UUID, so an ID from a link cannot lead to another address', () => {
		expect(isUuid('9F9F9F9F-0000-4000-8000-000000000000')).toBe(true);
		expect(isUuid('../conversations')).toBe(false);
		expect(isUuid('9f9f9f9f-0000-4000-8000-000000000000/x')).toBe(false);
	});
});

describe('withId', () => {
	it('finds the item with the id', () => {
		const items = [{ id: 'a' }, { id: 'b' }];
		expect(items.findIndex(withId('b'))).toBe(1);
		expect(items.some(withId(null))).toBe(false);
	});
});

describe('wordCount', () => {
	it('counts words between any spaces', () => {
		expect(wordCount('  How did\nApple  do? ')).toBe(4);
		expect(wordCount('')).toBe(0);
	});
});
