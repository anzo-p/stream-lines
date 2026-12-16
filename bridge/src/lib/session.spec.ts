import { describe, expect, it } from 'vitest';
import { expiryOf } from './session.svelte.ts';

const tokenWith = (claims: object) =>
	`e30.${btoa(JSON.stringify(claims)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')}.sig`;

describe('expiryOf', () => {
	it('reads the expiry of an access token', () => {
		expect(expiryOf(tokenWith({ exp: 1_800_000_000 }))).toBe(1_800_000_000_000);
	});

	it('refuses what is not a token', () => {
		expect(expiryOf('hello')).toBeNull();
		expect(expiryOf(tokenWith({ sub: 'x' }))).toBeNull();
	});
});
