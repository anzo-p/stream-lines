/** The access token, kept in memory only: a reload or a closed tab forgets it. */
export const session = $state({ token: '', expiresAt: 0 });

/** Takes a pasted token. Returns what is wrong with it, or null. */
export function useToken(pasted: string): string | null {
	const token = pasted.trim();
	const expiresAt = expiryOf(token);
	if (expiresAt === null) return 'This is not an access token';
	if (expiresAt <= Date.now()) return 'This token has expired. Make a new one';
	session.token = token;
	session.expiresAt = expiresAt;
	return null;
}

export function forgetToken() {
	session.token = '';
	session.expiresAt = 0;
}

/** Brook checks the signature. Bridge reads the expiry only to tell you when to renew. */
export function expiryOf(token: string): number | null {
	const parts = token.split('.');
	if (parts.length !== 3) return null;
	try {
		const claims: unknown = JSON.parse(atob(parts[1].replace(/-/g, '+').replace(/_/g, '/')));
		const exp = (claims as { exp?: unknown }).exp;
		return typeof exp === 'number' ? exp * 1000 : null;
	} catch {
		return null;
	}
}
