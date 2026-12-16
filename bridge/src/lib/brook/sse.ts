/** One server-sent event. Comments, such as Brook's keepalives, carry no event. */
export type ServerEvent = { event: string; data: string };

/** The stream sent nothing for longer than it should have. */
export class StreamSilent extends Error {}

/** Reads the events of a text/event-stream body as they arrive, for as long as it keeps sending. */
export async function* readServerEvents(
	body: ReadableStream<Uint8Array>,
	longestSilenceMs: number
): AsyncGenerator<ServerEvent> {
	const reader = body.getReader();
	const decoder = new TextDecoder();
	let unread = '';
	try {
		for (;;) {
			const { done, value } = await within(reader.read(), longestSilenceMs);
			if (done) return;
			unread += decoder.decode(value, { stream: true });
			let end: number;
			while ((end = unread.indexOf('\n\n')) !== -1) {
				const event = parseEvent(unread.slice(0, end));
				unread = unread.slice(end + 2);
				if (event) yield event;
			}
		}
	} finally {
		await reader.cancel().catch(() => {});
	}
}

async function within<T>(promise: Promise<T>, ms: number): Promise<T> {
	let timer: ReturnType<typeof setTimeout> | undefined;
	const silence = new Promise<never>((_, reject) => {
		timer = setTimeout(() => reject(new StreamSilent()), ms);
	});
	try {
		return await Promise.race([promise, silence]);
	} finally {
		clearTimeout(timer);
	}
}

function parseEvent(block: string): ServerEvent | null {
	let event = 'message';
	const data: string[] = [];
	for (const line of block.split('\n')) {
		if (line.startsWith(':')) continue;
		const colon = line.indexOf(':');
		const field = colon === -1 ? line : line.slice(0, colon);
		const value = colon === -1 ? '' : line.slice(colon + 1).replace(/^ /, '');
		if (field === 'event') event = value;
		else if (field === 'data') data.push(value);
	}
	return data.length > 0 ? { event, data: data.join('\n') } : null;
}
