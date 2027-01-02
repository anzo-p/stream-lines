import type { Guidance, Message } from './conversations/message-tree.ts';

export const guidanceDetails: Record<
	Guidance,
	{ label: string; icon: 'route' | 'compass'; explained: string }
> = {
	guided: {
		label: 'Guided',
		icon: 'route',
		explained:
			'Guided: context offers proven measures and indicators, which likely steer the model toward them'
	},
	exploratory: {
		label: 'Exploratory',
		icon: 'compass',
		explained:
			'Exploratory: context holds back our measures and indicators, so the model picks its own approach'
	}
};

const exploratoryStep = 'Answering in exploratory mode';

export function guidanceOf(answer: Message): Guidance | null {
	if (!answer.text) return null;
	if (answer.guidance) return answer.guidance;
	return answer.progress.includes(exploratoryStep) ? 'exploratory' : 'guided';
}
