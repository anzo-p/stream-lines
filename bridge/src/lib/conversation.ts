import conversation from '../../../protocol/json-schema/conversation.json';

export const maxPromptChars = conversation.maxPromptChars;
/** The history Brook takes with each chat question. Bridge leaves out the oldest turns to fit. */
export const chatLimits = conversation.chat;
export const streamKeepaliveMs = conversation.streamKeepaliveSeconds * 1000;
export const tugModels = {
	default: conversation.tugModels.default,
	aliases: Object.entries(conversation.tugModels.models)
		.filter(([, model]) => model.status === 'inUse')
		.map(([alias]) => alias)
};
