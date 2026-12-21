import type { BrookFailure } from './brook/client.ts';

export const stoppedByUser = 'stopped';

export type Message = {
	id: string;
	parentId: string | null;
	role: 'user' | 'assistant';
	text: string;
	progress: string[];
	failure: BrookFailure | null;
	pending: boolean;
	/** Milliseconds since 1970. Null for a question and for an answer still on its way. */
	answeredAt: number | null;
};

export function newMessage(
	role: Message['role'],
	text: string,
	parentId: string | null,
	pending = false
): Message {
	const answeredAt = role === 'assistant' && !pending ? Date.now() : null;
	return {
		id: crypto.randomUUID(),
		parentId,
		role,
		text,
		progress: [],
		failure: null,
		pending,
		answeredAt
	};
}

export function endAnswer(answer: Message) {
	answer.pending = false;
	answer.answeredAt = Date.now();
}

/** The message and everything before it, from the first question on. */
export function pathTo(messages: Message[], lastId: string | null): Message[] {
	const byId = new Map(messages.map((message) => [message.id, message]));
	const path: Message[] = [];
	for (let id = lastId; id !== null;) {
		const message = byId.get(id);
		if (!message) break;
		path.push(message);
		id = message.parentId;
	}
	return path.reverse();
}

export function branchesOf(messages: Message[], question: Message): Message[] {
	return messages.filter(
		(message) => message.role === 'user' && message.parentId === question.parentId
	);
}

/** The last message of the newest conversation that continues from this one. */
export function newestEndAfter(messages: Message[], start: Message): Message {
	let end = start;
	for (;;) {
		const next = messages.findLast((message) => message.parentId === end.id);
		if (!next) return end;
		end = next;
	}
}

/** The question on screen, if it has no answer yet. */
export function unansweredQuestion(messages: Message[], shownId: string): Message | undefined {
	return messages.find(({ id, role }) => id === shownId && role === 'user');
}

/** Every message of both. Only a failed answer changes: Brook can still finish it. */
export function mergeMessages(theirs: Message[], ours: Message[]): Message[] {
	const ourById = new Map(ours.map((message) => [message.id, message]));
	const theirIds = new Set(theirs.map((message) => message.id));
	return [
		...theirs.map((message) => {
			const our = ourById.get(message.id);
			const finishedByBrook =
				our?.failure && our.failure.code !== stoppedByUser && !message.failure;
			return our && !finishedByBrook ? our : message;
		}),
		...ours.filter((message) => !theirIds.has(message.id))
	];
}
