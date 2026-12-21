import conversation from '../../../protocol/conversations/settings.json';

export const answerPatienceMs = patienceSeconds('brookLambda') * 1000;

// FIXME this one might be poorly named if it means conversation history
// limits would be correct word for config values that contain limits
export const languageModelLimits = conversation.languageModelLimits;

export const languageModel = conversation.languageModel;
export const maxPromptChars = conversation.maxPromptChars;
export const streamKeepaliveMs = conversation.streamKeepaliveSeconds * 1000;

export const equityResearchModels = {
	default: conversation.equityResearchModels.default,
	inUse: Object.entries(conversation.equityResearchModels.models)
		.filter(([, model]) => model.status === 'inUse')
		.map(([alias, model]) => ({ alias, name: modelName(model.modelId) }))
};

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
