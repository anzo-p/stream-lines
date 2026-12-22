import { describe, expect, it } from 'vitest';
import {
	authorizeUrl,
	pkceChallengeOf,
	configIn,
	logoutUrl,
	pendingIn,
	tokensIn,
	uncheckedClaimsOf
} from './sign-in.ts';

const config = {
	signInUrl: 'https://sign-in.test',
	clientId: 'bridge-test',
	scopes: 'openid email brook/conversations'
};
const tokenWith = (claims: object) =>
	`e30.${btoa(JSON.stringify(claims)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')}.sig`;

describe('signing in', () => {
	it('hashes the PKCE verifier as RFC 7636 does', async () => {
		expect(await pkceChallengeOf('dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk')).toBe(
			'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM'
		);
	});

	it('asks Cognito for a code, with the challenge and the scopes', () => {
		const url = new URL(authorizeUrl(config, 'https://bridge.test/', 'the-state', 'the-challenge'));
		expect(url.origin + url.pathname).toBe('https://sign-in.test/oauth2/authorize');
		expect(Object.fromEntries(url.searchParams)).toEqual({
			response_type: 'code',
			client_id: 'bridge-test',
			redirect_uri: 'https://bridge.test/',
			scope: 'openid email brook/conversations',
			state: 'the-state',
			code_challenge: 'the-challenge',
			code_challenge_method: 'S256'
		});
	});

	it("comes back after ending Cognito's session", () => {
		const url = new URL(logoutUrl(config, 'https://bridge.test/'));
		expect(url.origin + url.pathname).toBe('https://sign-in.test/logout');
		expect(Object.fromEntries(url.searchParams)).toEqual({
			client_id: 'bridge-test',
			logout_uri: 'https://bridge.test/'
		});
	});

	it('takes only a config that signs in over HTTPS', () => {
		expect(configIn(config)).toEqual(config);
		expect(configIn({ ...config, signInUrl: 'http://sign-in.test' })).toBeNull();
		expect(configIn({ signInUrl: config.signInUrl })).toBeNull();
	});

	it('goes back after signing in only to a page of this site', () => {
		const pending = (startedFrom: unknown) =>
			pendingIn(JSON.stringify({ verifier: 'v', state: 's', startedFrom }))?.startedFrom;

		expect(pending('/shared/5e8f3ca2-7b4d-8c16-9d39-e2f0a7b61e55')).toBe(
			'/shared/5e8f3ca2-7b4d-8c16-9d39-e2f0a7b61e55'
		);
		for (const elsewhere of [
			'//elsewhere.test',
			'/\\elsewhere.test',
			'https://elsewhere.test',
			7
		]) {
			expect(pending(elsewhere)).toBe('/');
		}
		expect(pendingIn(JSON.stringify({ verifier: 'v' }))).toBeNull();
	});

	it('reads the tokens and the claims', () => {
		expect(
			tokensIn({ access_token: 'a', id_token: 'i', refresh_token: 'r', expires_in: 900 })
		).toEqual({
			accessToken: 'a',
			idToken: 'i',
			refreshToken: 'r',
			expiresInSeconds: 900
		});
		expect(tokensIn({ access_token: 'a', expires_in: 900 })?.refreshToken).toBe('');
		expect(tokensIn({ id_token: 'i' })).toBeNull();
		expect(uncheckedClaimsOf(tokenWith({ email: 'you@example.com' }))?.email).toBe(
			'you@example.com'
		);
		expect(uncheckedClaimsOf('hello')).toBeNull();
	});
});
