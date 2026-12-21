import { describe, expect, it } from 'vitest';
import conversation from '../../../../protocol/conversations/settings.json';
import {
	answerPatienceMs,
	isSuggestActionablePhrase,
	modelName,
	equityResearchModels
} from './settings.ts';

describe('equityResearchModels', () => {
	it('offers only the models in use, the default among them', () => {
		const models: Record<string, { status: string }> = conversation.equityResearchModels.models;

		const aliases = equityResearchModels.inUse.map(({ alias }) => alias);

		expect(aliases.length).toBeGreaterThan(0);
		expect(aliases.every((alias) => models[alias].status === 'inUse')).toBe(true);
		expect(aliases).toContain(equityResearchModels.default);
	});
});

describe('isSuggestActionablePhrase', () => {
	it('needs the words that the settings ask for', () => {
		const words = Array.from(
			{ length: conversation.questionHelper.minDraftWords },
			(_, i) => `word${i}`
		);
		expect(isSuggestActionablePhrase(words.join(' '))).toBe(true);
		expect(isSuggestActionablePhrase(`  ${words.join(' \n ')}  `)).toBe(true);
		expect(isSuggestActionablePhrase(words.slice(1).join(' '))).toBe(false);
		expect(isSuggestActionablePhrase('   ')).toBe(false);
	});
});

describe('answerPatienceMs', () => {
	it('adds up the chain of patiences, from Tug to the Lambda', () => {
		const { tug, brook, brookLambda } = conversation.patience;

		expect(answerPatienceMs).toBe(
			(tug.seconds + brook.plusSeconds + brookLambda.plusSeconds) * 1000
		);
	});
});

describe('modelName', () => {
	it('names the model and its version, as Tug does', () => {
		expect(modelName('global.amazon.ergo-1.0')).toBe('ergo-1.0');
		expect(modelName('eu.amazon.nova-2-lite-v1:0')).toBe('nova-2-lite-v1:0');
		expect(modelName('openai.gpt-6.2-astra')).toBe('gpt-6.2-astra');
		expect(modelName('fixture')).toBe('fixture');
	});
});
