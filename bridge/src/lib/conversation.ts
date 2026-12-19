import conversation from '../../../protocol/json-schema/conversation.json';

// The history Brook takes with each chat question. Bridge leaves out the oldest turns to fit
export const chatLimits = conversation.chat;
export const chatModel = conversation.chatModel;
export const maxPromptChars = conversation.maxPromptChars;
export const streamKeepaliveMs = conversation.streamKeepaliveSeconds * 1000;

export const tugModels = {
	default: conversation.tugModels.default,
	inUse: Object.entries(conversation.tugModels.models)
		.filter(([, model]) => model.status === 'inUse')
		.map(([alias, model]) => ({ alias, name: modelName(model.modelId) }))
};

export function modelName(modelId: string): string {
	return (
		/^(?:(?:global|us|us-gov|eu|apac|jp|au|ca)\.)?[a-z0-9]+\.(.+)$/.exec(modelId)?.[1] ?? modelId
	);
}
