import { describe, expect, it } from 'vitest';
import equityResearchAgentApi from '../../../protocol/conversations/equity-research-agent-api.v1.json';
import { newMessage } from './conversations/message-tree.ts';
import { guidanceOf } from './guidance.ts';
import { guidances } from './protocol/guidance.ts';

const answer = (text: string, progress: string[] = [], guidance?: 'guided' | 'exploratory') => ({
	...newMessage('assistant', text, null),
	progress,
	...(guidance ? { guidance } : {})
});

describe('guidanceOf', () => {
	it('shows the mode that Brook kept with the answer', () => {
		expect(guidanceOf(answer('Up 4%', ['Answering in guided mode'], 'exploratory'))).toBe(
			'exploratory'
		);
		expect(guidanceOf(answer('Up 4%', [], 'guided'))).toBe('guided');
	});

	it('reads the mode of an older answer from its step, and takes the rest as guided', () => {
		expect(guidanceOf(answer('Up 4%', ['Answering in exploratory mode']))).toBe('exploratory');
		expect(guidanceOf(answer('Up 4%', ['Answering in guided mode']))).toBe('guided');
		expect(guidanceOf(answer('Up 4%', ['Running query 1']))).toBe('guided');
	});

	it('shows no mode for an answer without text', () => {
		expect(guidanceOf(answer('', [], 'exploratory'))).toBeNull();
	});
});

it('knows the modes that the protocol lists', () => {
	const question = equityResearchAgentApi.components.schemas.Question;
	expect(guidances).toEqual(question.properties.guidance.enum);
});
