import { goto } from '$app/navigation';
import { resolve } from '$app/paths';

/** What the front page tells after an address led nowhere. It lasts until the user leaves the front page. */
export const notice = $state({ text: '' });

/** Leaves an address that leads nowhere for the front page, which tells why. Back skips the address. */
export function leaveForFrontPage(why: string): Promise<void> {
	notice.text = why;
	return goto(resolve('/'), { replace: true });
}
