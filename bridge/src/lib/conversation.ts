import conversation from '../../../protocol/json-schema/conversation.json';

export const maxPromptChars = conversation.maxPromptChars;
/** The history Brook takes with each chat question. Bridge leaves out the oldest turns to fit. */
export const chatLimits = conversation.chat;
export const streamKeepaliveMs = conversation.streamKeepaliveSeconds * 1000;
/** The model and its version, such as ergo-1.0 or claude-sonnet-5-5, as Tug names it. */
export function modelName(modelId: string): string {
	return (
		/^(?:(?:global|us|us-gov|eu|apac|jp|au|ca)\.)?[a-z0-9]+\.(.+)$/.exec(modelId)?.[1] ?? modelId
	);
}

export const tugModels = {
	default: conversation.tugModels.default,
	inUse: Object.entries(conversation.tugModels.models)
		.filter(([, model]) => model.status === 'inUse')
		.map(([alias, model]) => ({ alias, name: modelName(model.modelId) }))
};
