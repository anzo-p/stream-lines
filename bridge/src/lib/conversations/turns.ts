import type { Turn } from '../brook/client.ts';
import type { languageModelLimits } from '../protocol/settings.ts';
import type { Message } from './message-tree.ts';

/** How many messages, and characters in them, Brook takes with a question in a mode. */
export type TurnLimits = typeof languageModelLimits;

export function completedTurns(messages: Message[]): Turn[] {
	const turns: Turn[] = [];
	for (let i = 0; i + 1 < messages.length; i += 2) {
		const [question, answer] = [messages[i], messages[i + 1]];
		if (answer.failure || answer.pending || !answer.text) continue;
		turns.push(
			{ role: 'user', content: question.text },
			{ role: 'assistant', content: answer.text }
		);
	}
	return turns;
}

/** The newest turns that fit Brook's limits, together with the next question. */
export function recentTurns(turns: Turn[], question: string, limits: TurnLimits): Turn[] {
	// Brook counts characters as code points.
	const length = (text: string) => [...text].length;
	let chars = length(question);
	let start = turns.length;
	while (start >= 2) {
		const pairChars = length(turns[start - 2].content) + length(turns[start - 1].content);
		const messages = turns.length - start + 3;
		if (messages > limits.maxMessages || chars + pairChars > limits.maxChars) break;
		chars += pairChars;
		start -= 2;
	}
	return turns.slice(start);
}
