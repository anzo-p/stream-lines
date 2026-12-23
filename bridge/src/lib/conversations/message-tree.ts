import type { components } from '../protocol/conversations-api.ts';
import { failureCodes } from '../protocol/settings.ts';

type Shapes = components['schemas'];

export type Message = Pick<Shapes['Message'], 'id' | 'parentId' | 'role' | 'text'> & {
	progress: string[];
	failure: Shapes['Failure'] | null;
	pending: boolean;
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
				our?.failure && our.failure.code !== failureCodes.stopped && !message.failure;
			return our && !finishedByBrook ? our : message;
		}),
		...ours.filter((message) => !theirIds.has(message.id))
	];
}

export function withoutPending({
	messages,
	shownMessageId
}: {
	messages: Message[];
	shownMessageId: string;
}) {
	const pending = messages.find((message) => message.pending);
	return {
		messages: messages.filter((message) => !message.pending),
		shownMessageId:
			pending?.id === shownMessageId ? (pending.parentId ?? shownMessageId) : shownMessageId
	};
}
