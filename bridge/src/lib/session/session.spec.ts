import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const config = {
	signInUrl: 'https://sign-in.test',
	clientId: 'bridge-test',
	scopes: 'openid email brook/conversations'
};
const tokenWith = (claims: object) =>
	`e30.${btoa(JSON.stringify(claims)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')}.sig`;

describe('refreshing', () => {
	const stored = new Map<string, string>();
	const memory = {
		getItem: (key: string) => stored.get(key) ?? null,
		setItem: (key: string, value: string) => void stored.set(key, value),
		removeItem: (key: string) => void stored.delete(key)
	};
	const tokenResponses: Response[] = [];
	const fetch = vi.fn((path: string, init?: RequestInit) => {
		void init;
		return Promise.resolve(
			path === '/config.json'
				? Response.json(config)
				: (tokenResponses.shift() ?? new Response(null, { status: 500 }))
		);
	});

	beforeEach(() => {
		vi.resetModules();
		stored.clear();
		tokenResponses.length = 0;
		fetch.mockClear();
		vi.stubGlobal('localStorage', memory);
		vi.stubGlobal('fetch', fetch);
	});
	afterEach(() => vi.unstubAllGlobals());

	const freshModule = () => import('./session.svelte.ts');
	const tokenRequests = () => fetch.mock.calls.filter(([path]) => path === '/oauth2/token');

	it('keeps the new refresh token, and shares one request between callers', async () => {
		stored.set('bridge.refreshToken', 'old-refresh');
		tokenResponses.push(
			Response.json({
				access_token: 'new-access',
				id_token: tokenWith({ email: 'you@example.com' }),
				refresh_token: 'new-refresh',
				expires_in: 900
			})
		);
		const { freshAccessToken, session } = await freshModule();

		const tokens = await Promise.all([freshAccessToken(), freshAccessToken()]);

		expect(tokens).toEqual(['new-access', 'new-access']);
		expect(tokenRequests()).toHaveLength(1);
		expect(tokenRequests()[0][1]?.body).toContain('refresh_token=old-refresh');
		expect(stored.get('bridge.refreshToken')).toBe('new-refresh');
		expect(session).toMatchObject({ signedIn: true, email: 'you@example.com' });
		expect(await freshAccessToken()).toBe('new-access');
		expect(tokenRequests()).toHaveLength(1);
	});

	it('signs you out when Cognito refuses the refresh token, but not when it is down', async () => {
		stored.set('bridge.refreshToken', 'old-refresh');
		tokenResponses.push(
			new Response(null, { status: 503 }),
			Response.json({ error: 'invalid_grant' }, { status: 400 })
		);
		const { freshAccessToken, session } = await freshModule();

		expect(await freshAccessToken()).toBe('');
		expect(stored.get('bridge.refreshToken')).toBe('old-refresh');

		expect(await freshAccessToken()).toBe('');
		expect(stored.has('bridge.refreshToken')).toBe(false);
		expect(session).toMatchObject({ signedIn: false, problem: 'Please sign in again' });
	});

	it('shows neither signed in nor signed out until the stored session is resumed', async () => {
		stored.set('bridge.refreshToken', 'old-refresh');
		tokenResponses.push(
			Response.json({
				access_token: 'new-access',
				id_token: tokenWith({ email: 'you@example.com' }),
				refresh_token: 'new-refresh',
				expires_in: 900
			})
		);
		const { resumeSession, session } = await freshModule();
		expect(session).toMatchObject({ signedIn: false, resuming: true });

		await resumeSession(new URLSearchParams());

		expect(session).toMatchObject({ signedIn: true, resuming: false });
	});

	it('goes back to the page that signing in started from, before it shows anything', async () => {
		const pending = new Map<string, string>();
		vi.stubGlobal('location', { origin: 'https://bridge.test' });
		vi.stubGlobal('sessionStorage', {
			getItem: (key: string) => pending.get(key) ?? null,
			setItem: (key: string, value: string) => void pending.set(key, value),
			removeItem: (key: string) => void pending.delete(key)
		});
		const startedFrom = '/shared/5e8f3ca2-7b4d-8c16-9d39-e2f0a7b61e55';
		pending.set(
			'bridge.pendingSignIn',
			JSON.stringify({ verifier: 'the-verifier', state: 'the-state', startedFrom })
		);
		tokenResponses.push(
			Response.json({
				access_token: 'new-access',
				id_token: tokenWith({ email: 'you@example.com' }),
				refresh_token: 'new-refresh',
				expires_in: 900
			})
		);
		const { resumeSession, session } = await freshModule();
		const wentBack: { path: string; resuming: boolean }[] = [];

		await resumeSession(new URLSearchParams({ code: 'the-code', state: 'the-state' }), (path) => {
			wentBack.push({ path, resuming: session.resuming });
			return Promise.resolve();
		});

		expect(wentBack).toEqual([{ path: startedFrom, resuming: true }]);
		expect(session).toMatchObject({ signedIn: true, resuming: false });
		expect(tokenRequests()[0][1]?.body).toContain('code_verifier=the-verifier');
	});

	it('asks nothing without a refresh token', async () => {
		const { freshAccessToken } = await freshModule();

		expect(await freshAccessToken()).toBe('');
		expect(fetch).not.toHaveBeenCalled();
	});

	it('fails a call that needs a token when signed out, or when the call was stopped', async () => {
		const { requireAccessToken } = await freshModule();
		const stopped = new AbortController();
		stopped.abort();

		await expect(requireAccessToken(new AbortController().signal)).rejects.toThrow('Sign in again');
		await expect(requireAccessToken(stopped.signal)).rejects.toThrow(stopped.signal.reason);
	});
});
