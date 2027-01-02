import type { components } from './conversations-api.ts';

export type Guidance = NonNullable<components['schemas']['Message']['guidance']>;

export const guidances: readonly Guidance[] = ['guided', 'exploratory'];

export const firstGuidance: Guidance = 'guided';

export function isGuidance(value: unknown): value is Guidance {
	return guidances.includes(value as Guidance);
}
