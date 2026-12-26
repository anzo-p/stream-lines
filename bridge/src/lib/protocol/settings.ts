import conversation from '../../../../protocol/conversations/settings.json';

export const answerPatienceMs = patienceSeconds('brookLambda') * 1000;

export const languageModelLimits = conversation.languageModelLimits;
export const equityResearchLimits = conversation.equityResearchLimits;
export const languageModel = conversation.languageModel;
export const titles = conversation.titles;
export const maxPromptChars = conversation.maxPromptChars;
export const streamKeepaliveMs = conversation.streamKeepaliveSeconds * 1000;
export const failureCodes = conversation.failureCodes.codes;

export const equityResearchModels = {
	default: conversation.equityResearchModels.default,
	inUse: Object.entries(conversation.equityResearchModels.models)
		.filter(([, model]) => model.status === 'inUse')
		.map(([alias, model]) => ({ alias, name: modelName(model.modelId) }))
};

export function isSuggestActionablePhrase(draft: string): boolean {
	const words = draft.split(/\s+/).filter(Boolean);
	return words.length >= conversation.questionHelper.minDraftWords;
}

function patienceSeconds(name: string): number {
	const patiences: Record<string, { seconds?: number; after?: string; plusSeconds?: number }> =
		conversation.patience;
	const { seconds, after, plusSeconds = 0 } = patiences[name];
	return seconds ?? (after ? patienceSeconds(after) : 0) + plusSeconds;
}

export function modelName(modelId: string): string {
	return (
		/^(?:(?:global|us|us-gov|eu|apac|jp|au|ca)\.)?[a-z0-9]+\.(.+)$/.exec(modelId)?.[1] ?? modelId
	);
}
