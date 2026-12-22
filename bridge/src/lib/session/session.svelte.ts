import {
	authorizeUrl,
	configIn,
	logoutUrl,
	pendingIn,
	pkceChallengeOf,
	randomText,
	tokensIn,
	uncheckedClaimsOf,
	type PendingSignIn,
	type SignInConfig
} from './sign-in.ts';

const refreshTokenKey = 'bridge.refreshToken';
const pendingSignInKey = 'bridge.pendingSignIn';
const refreshBeforeExpiryMs = 60_000;

export const session = $state({
	signedIn: false,
	userId: '',
	email: '',
	problem: '',
	resuming: true
});

let accessToken = '';
let accessTokenExpiresAt = 0;
let config: Promise<SignInConfig> | null = null;
let sharedRefresh: Promise<boolean> | null = null;

export async function signIn() {
	const signInConfig = await loadConfig();
	const verifier = randomText();
	const state = randomText();
	const pending: PendingSignIn = { verifier, state, startedFrom: location.pathname };
	sessionStorage.setItem(pendingSignInKey, JSON.stringify(pending));
	location.assign(
		authorizeUrl(signInConfig, redirectUri(), state, await pkceChallengeOf(verifier))
	);
}

export function isReplyFromSignIn(query: URLSearchParams): boolean {
	return query.has('code') || query.has('error');
}

/**
 * Resumes the session from the reply of signing in, or from the stored refresh token. After signing
 * in, it goes back to the page that signing in started from, before it shows anything.
 */
export async function resumeSession(
	replyFromSignIn: URLSearchParams,
	goBack: (path: string) => Promise<void> = () => Promise.resolve()
) {
	try {
		if (isReplyFromSignIn(replyFromSignIn)) {
			const startedFrom = await finishSignIn(replyFromSignIn);
			if (startedFrom && startedFrom !== '/') await goBack(startedFrom);
		} else if (localStorage.getItem(refreshTokenKey)) {
			await refresh();
		}
	} finally {
		session.resuming = false;
	}
}

export async function freshAccessToken(): Promise<string> {
	if (accessToken && Date.now() < accessTokenExpiresAt - refreshBeforeExpiryMs) return accessToken;
	return (await refresh()) ? accessToken : '';
}

export async function requireAccessToken(signal: AbortSignal): Promise<string> {
	const token = await freshAccessToken();
	signal.throwIfAborted();
	if (!token) throw new Error('Sign in again');
	return token;
}

export function refresh(): Promise<boolean> {
	sharedRefresh ??= (async () => {
		const refreshToken = localStorage.getItem(refreshTokenKey);
		if (!refreshToken) {
			forget();
			return false;
		}
		const { clientId } = await loadConfig();
		return requestTokens({
			grant_type: 'refresh_token',
			client_id: clientId,
			refresh_token: refreshToken
		});
	})().finally(() => (sharedRefresh = null));
	return sharedRefresh;
}

export async function signOut() {
	const refreshToken = localStorage.getItem(refreshTokenKey);
	forget();
	const signInConfig = await loadConfig();
	if (refreshToken) {
		const revoke = { token: refreshToken, client_id: signInConfig.clientId };
		await postForm('/oauth2/revoke', revoke).catch(() => undefined);
	}
	location.assign(logoutUrl(signInConfig, redirectUri()));
}

async function finishSignIn(replyFromSignIn: URLSearchParams): Promise<string | null> {
	const pending = pendingIn(sessionStorage.getItem(pendingSignInKey));
	sessionStorage.removeItem(pendingSignInKey);
	const code = replyFromSignIn.get('code');
	if (!code || !pending || replyFromSignIn.get('state') !== pending.state) {
		session.problem = 'Sign-in did not finish. Try again';
		return null;
	}
	const { clientId } = await loadConfig();
	const signedIn = await requestTokens({
		grant_type: 'authorization_code',
		client_id: clientId,
		code,
		redirect_uri: redirectUri(),
		code_verifier: pending.verifier
	});
	return signedIn ? pending.startedFrom : null;
}

async function requestTokens(form: Record<string, string>): Promise<boolean> {
	let response: Response;
	try {
		response = await postForm('/oauth2/token', form);
	} catch {
		session.problem = 'Could not reach the sign-in service';
		return false;
	}
	const tokenOrCodeRejected = response.status === 400 || response.status === 401;
	if (tokenOrCodeRejected) {
		forget();
		session.problem = 'Please sign in again';
		return false;
	}
	const tokens = response.ok ? tokensIn(await response.json().catch(() => null)) : null;
	if (!tokens) {
		session.problem = 'The sign-in service did not answer. Try again';
		return false;
	}
	accessToken = tokens.accessToken;
	accessTokenExpiresAt = Date.now() + tokens.expiresInSeconds * 1000;
	if (tokens.refreshToken) localStorage.setItem(refreshTokenKey, tokens.refreshToken);
	const claims = uncheckedClaimsOf(tokens.idToken);
	session.email = typeof claims?.email === 'string' ? claims.email : '';
	session.userId = typeof claims?.sub === 'string' ? claims.sub : '';
	session.signedIn = true;
	session.problem = '';
	return true;
}

function forget() {
	accessToken = '';
	accessTokenExpiresAt = 0;
	localStorage.removeItem(refreshTokenKey);
	session.signedIn = false;
	session.userId = '';
	session.email = '';
}

function postForm(path: string, form: Record<string, string>) {
	return fetch(path, {
		method: 'POST',
		headers: { 'content-type': 'application/x-www-form-urlencoded' },
		body: new URLSearchParams(form).toString(),
		cache: 'no-store',
		credentials: 'omit',
		referrerPolicy: 'no-referrer'
	});
}

function loadConfig(): Promise<SignInConfig> {
	config ??= fetch('/config.json', { cache: 'no-store' })
		.then((response) => (response.ok ? response.json() : null))
		.then((json: unknown) => {
			const loaded = configIn(json);
			if (!loaded) throw new Error('config.json does not say where to sign in');
			return loaded;
		})
		.catch((error: unknown) => {
			config = null;
			throw error;
		});
	return config;
}

function redirectUri() {
	return `${location.origin}/`;
}
