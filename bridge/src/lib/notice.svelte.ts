import { goto } from '$app/navigation';
import { resolve } from '$app/paths';

export const notice = $state({ text: '' });

export function leaveForFrontPage(why: string): Promise<void> {
	notice.text = why;
	return goto(resolve('/'), { replace: true });
}
