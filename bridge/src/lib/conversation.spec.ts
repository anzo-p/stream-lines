import { describe, expect, it } from 'vitest';
import conversation from '../../../protocol/json-schema/conversation.json';
import { tugModels } from './conversation.ts';

describe('tugModels', () => {
	it('offers only the models in use, the default among them', () => {
		const models: Record<string, { status: string }> = conversation.tugModels.models;

		expect(tugModels.aliases.length).toBeGreaterThan(0);
		expect(tugModels.aliases.every((alias) => models[alias].status === 'inUse')).toBe(true);
		expect(tugModels.aliases).toContain(tugModels.default);
	});
});
