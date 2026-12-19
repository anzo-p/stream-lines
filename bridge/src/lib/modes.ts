import { chatModel } from './conversation.ts';
import type { Mode } from './conversations.svelte.ts';

export const modes: { value: Mode; label: string; placeholder: string; note: string }[] = [
	{
		value: 'market-data',
		label: 'Market research',
		placeholder: 'Ask about the market',
		note: 'Research on prices and fundamentals of top 200 companies of the S&P 500. AI can make mistakes, data can have errors.'
	},
	{
		value: 'chat',
		label: 'Bedrock chat',
		placeholder: 'Message',
		note: `Chats with ${chatModel.name} on AWS Bedrock. No market data. AI can make mistakes.`
	}
];

export function modeDetails(mode: Mode) {
	return modes.find((option) => option.value === mode) ?? modes[0];
}
