import type { ConversationSummary, SentConversation } from '../brook/conversations.ts';
import type { SharedAnswer } from '../brook/shared-answers.ts';
import type { Conversation } from './store.svelte.ts';
import { withoutPending, type Message } from './message-tree.ts';

export function toSent(conversation: Conversation): SentConversation {
	const { id, version, title, mode, equityResearchModel, equityResearchGuidance, sharedBy } =
		conversation;
	const { messages, shownMessageId } = withoutPending(conversation);
	return {
		id,
		version,
		title,
		mode,
		...(equityResearchModel ? { equityResearchModel } : {}),
		...(equityResearchGuidance ? { equityResearchGuidance } : {}),
		...(sharedBy ? { sharedBy } : {}),
		updatedAt: new Date(conversation.updatedAt).toISOString(),
		listPosition: conversation.listPosition,
		shownMessageId,
		messages: messages.map(
			({ id, parentId, role, text, progress, failure, answeredAt, guidance }) => ({
				id,
				parentId,
				role,
				text,
				...(progress.length > 0 ? { progress } : {}),
				...(failure ? { failure } : {}),
				...(answeredAt !== null ? { answeredAt: new Date(answeredAt).toISOString() } : {}),
				...(guidance ? { guidance } : {})
			})
		)
	};
}

export function messagesIn(sent: SentConversation): Message[] {
	return sent.messages.map(messageIn);
}

export function sharedMessagesIn(shared: SharedAnswer): Message[] {
	return [...(shared.earlierMessages ?? []), shared.question, shared.answer].map(messageIn);
}

export function messageIn(message: SentConversation['messages'][number]): Message {
	return {
		...message,
		progress: message.progress ?? [],
		failure: message.failure ?? null,
		pending: false,
		answeredAt: readableTime(message.answeredAt)
	};
}

function readableTime(text: string | undefined): number | null {
	const time = text ? Date.parse(text) : NaN;
	return Number.isNaN(time) ? null : time;
}

export function savedConversationIn(sent: SentConversation): Conversation {
	const { id, version, title, mode, equityResearchModel, equityResearchGuidance, sharedBy } = sent;
	const { updatedAt, listPosition } = sent;
	return {
		id,
		title,
		mode,
		equityResearchModel,
		equityResearchGuidance,
		sharedBy,
		messages: messagesIn(sent),
		shownMessageId: sent.shownMessageId,
		updatedAt: Date.parse(updatedAt),
		listPosition: listPosition ?? Date.parse(updatedAt),
		version,
		needsLoading: false,
		needsSaving: false
	};
}

export function notLoaded({
	id,
	title,
	mode,
	sharedBy,
	updatedAt,
	listPosition
}: ConversationSummary): Conversation {
	return {
		id,
		title,
		mode,
		sharedBy,
		messages: [],
		shownMessageId: '',
		updatedAt: Date.parse(updatedAt),
		listPosition: listPosition ?? Date.parse(updatedAt),
		version: 0,
		needsLoading: true,
		needsSaving: false
	};
}
