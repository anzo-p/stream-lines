import { describe, expect, it } from 'vitest';
import { branchesOf, mergeMessages, newestEndAfter, newMessage, pathTo } from './message-tree.ts';
import type { Message } from './message-tree.ts';

const ask = (text: string, after: Message | null = null): [Message, Message] => {
	const question = newMessage('user', text, after?.id ?? null);
	return [question, newMessage('assistant', `answer ${text}`, question.id)];
};
const texts = (messages: Message[]) => messages.map((message) => message.text);

const one = ask('one');
const two = ask('two', one[1]);
const three = ask('three', two[1]);
const twoAgain = ask('two again', one[1]);
const messages = [...one, ...two, ...three, ...twoAgain];

describe('a conversation with an edited question', () => {
	it('shows one branch, from the first question on', () => {
		expect(texts(pathTo(messages, twoAgain[1].id))).toEqual([
			'one',
			'answer one',
			'two again',
			'answer two again'
		]);
		expect(pathTo(messages, null)).toEqual([]);
	});

	it('finds the branches of a question, oldest first', () => {
		expect(texts(branchesOf(messages, twoAgain[0]))).toEqual(['two', 'two again']);
		expect(texts(branchesOf(messages, one[0]))).toEqual(['one']);
	});

	it('continues a branch to its newest end', () => {
		expect(newestEndAfter(messages, two[0])).toBe(three[1]);
		expect(newestEndAfter(messages, one[0])).toBe(twoAgain[1]);
	});
});

describe('mergeMessages', () => {
	it('keeps what each side added, with parents first and our own copies', () => {
		const theirs = structuredClone([...one, ...two]);
		const ours = [...one, ...twoAgain];

		const merged = mergeMessages(theirs, ours);

		expect(texts(merged)).toEqual(texts([...one, ...two, ...twoAgain]));
		expect(merged[0]).toBe(one[0]);
	});
});
