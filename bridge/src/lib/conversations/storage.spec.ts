import { describe, expect, it } from 'vitest';
import type { Conversation } from './store.svelte.ts';
import { newMessage } from './message-tree.ts';
import { storeFitting } from './storage.ts';

describe('storeFitting', () => {
	const conversation = (id: string, updatedAt: number, needsSaving = false): Conversation => ({
		id,
		title: id,
		mode: 'language-model',
		messages: [newMessage('user', id, null)],
		shownMessageId: id,
		updatedAt,
		listPosition: updatedAt,
		version: 1,
		needsLoading: false,
		needsSaving
	});
	const fitting = (
		conversations: Conversation[],
		openId: string,
		fits: (kept: Conversation[]) => boolean
	) => {
		let stored: Conversation[] = [];
		storeFitting(conversations, openId, (json) => {
			const kept = JSON.parse(json) as Conversation[];
			if (!fits(kept)) throw new DOMException('The storage is full', 'QuotaExceededError');
			stored = kept;
		});
		return stored;
	};
	const withMessages = (kept: Conversation[]) =>
		kept.filter(({ messages }) => messages.length > 0).map(({ id }) => id);

	it('leaves out the messages of the oldest that Brook has, but not of the open or unsaved', () => {
		const all = [conversation('open', 1), conversation('unsaved', 2, true), conversation('c', 3)];

		const stored = fitting(all, 'open', (kept) => withMessages(kept).length <= 2);

		expect(stored.map(({ id }) => id)).toEqual(['open', 'unsaved', 'c']);
		expect(withMessages(stored)).toEqual(['open', 'unsaved']);
		expect(stored[2].needsLoading).toBe(true);
	});

	it('drops the oldest when that is not enough', () => {
		const all = [conversation('a', 1, true), conversation('b', 2, true), conversation('open', 0)];

		expect(fitting(all, 'open', (kept) => kept.length <= 2).map(({ id }) => id)).toEqual([
			'b',
			'open'
		]);
	});

	it('passes on other failures', () => {
		const refuse = () => {
			throw new DOMException('Not allowed', 'SecurityError');
		};

		expect(() => storeFitting([conversation('a', 1)], null, refuse)).toThrow('Not allowed');
	});
});
