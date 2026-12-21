import { languageModel } from './protocol/settings.ts';
import type { Mode } from './conversations/store.svelte.ts';

export const modes: { value: Mode; label: string; placeholder: string; note: string }[] = [
	{
		value: 'equity-research',
		label: 'Equity research',
		placeholder: 'Ask about the market',
		note: 'Research on prices and fundamentals of top 200 companies of the S&P 500.\nAI can make mistakes, data can have errors.'
	},
	{
		value: 'language-model',
		label: 'Language model',
		placeholder: 'Message',
		note: `${languageModel.name} on AWS Bedrock. No equity research data.\nAI can make mistakes.`
	}
];

export function modeDetails(mode: Mode) {
	return modes.find((option) => option.value === mode) ?? modes[0];
}
