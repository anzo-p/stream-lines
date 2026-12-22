export type SignInConfig = { signInUrl: string; clientId: string; scopes: string };

export type Tokens = {
	accessToken: string;
	idToken: string;
	refreshToken: string;
	expiresInSeconds: number;
};

export type PendingSignIn = { verifier: string; state: string; startedFrom: string };

export function authorizeUrl(
	{ signInUrl, clientId, scopes }: SignInConfig,
	redirectTo: string,
	state: string,
	challenge: string
): string {
	const query = new URLSearchParams({
		response_type: 'code',
		client_id: clientId,
		redirect_uri: redirectTo,
		scope: scopes,
		state,
		code_challenge: challenge,
		code_challenge_method: 'S256'
	});
	return `${signInUrl}/oauth2/authorize?${query.toString()}`;
}

export function logoutUrl({ signInUrl, clientId }: SignInConfig, returnTo: string): string {
	const query = new URLSearchParams({ client_id: clientId, logout_uri: returnTo });
	return `${signInUrl}/logout?${query.toString()}`;
}

export async function pkceChallengeOf(verifier: string): Promise<string> {
	const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier));
	return base64url(new Uint8Array(digest));
}

export function randomText(): string {
	return base64url(crypto.getRandomValues(new Uint8Array(32)));
}

export function uncheckedClaimsOf(token: string): Record<string, unknown> | null {
	const parts = token.split('.');
	if (parts.length !== 3) return null;
	try {
		const claims: unknown = JSON.parse(atob(parts[1].replace(/-/g, '+').replace(/_/g, '/')));
		return asRecord(claims);
	} catch {
		return null;
	}
}

export function configIn(json: unknown): SignInConfig | null {
	const { signInUrl, clientId, scopes } = asRecord(json) ?? {};
	if (typeof signInUrl !== 'string' || !signInUrl.startsWith('https://')) return null;
	if (typeof clientId !== 'string' || typeof scopes !== 'string') return null;
	return { signInUrl, clientId, scopes };
}

export function tokensIn(json: unknown): Tokens | null {
	const { access_token, id_token, refresh_token, expires_in } = asRecord(json) ?? {};
	if (typeof access_token !== 'string' || typeof expires_in !== 'number') return null;
	return {
		accessToken: access_token,
		idToken: typeof id_token === 'string' ? id_token : '',
		refreshToken: typeof refresh_token === 'string' ? refresh_token : '',
		expiresInSeconds: expires_in
	};
}

export function pendingIn(stored: string | null): PendingSignIn | null {
	try {
		const { verifier, state, startedFrom } = asRecord(JSON.parse(stored ?? 'null')) ?? {};
		if (typeof verifier !== 'string' || typeof state !== 'string') return null;
		return { verifier, state, startedFrom: isPathHere(startedFrom) ? startedFrom : '/' };
	} catch {
		return null;
	}
}

/** True for a path on this site, and false for one like //elsewhere.test that leads away. */
function isPathHere(path: unknown): path is string {
	return typeof path === 'string' && /^\/(?![/\\])/.test(path);
}

function asRecord(value: unknown): Record<string, unknown> | null {
	return value !== null && typeof value === 'object' ? (value as Record<string, unknown>) : null;
}

function base64url(bytes: Uint8Array): string {
	return btoa(String.fromCharCode(...bytes))
		.replace(/\+/g, '-')
		.replace(/\//g, '_')
		.replace(/=+$/, '');
}
