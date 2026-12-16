/** One server-sent event. Comments, such as Brook's keepalives, carry no event. */
export type ServerEvent = { event: string; data: string };

/** Reads the events of a text/event-stream body as they arrive. */
export async function* readServerEvents(
	body: ReadableStream<Uint8Array>
): AsyncGenerator<ServerEvent> {
	const reader = body.getReader();
	const decoder = new TextDecoder();
	let unread = '';
	try {
		for (;;) {
			const { done, value } = await reader.read();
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
		// Also closes the connection when the reader stops early.
		await reader.cancel().catch(() => {});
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
