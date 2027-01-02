<script lang="ts">
	import { guidanceDetails } from '#lib/guidance.ts';
	import type { Guidance } from '#lib/protocol/guidance.ts';
	import Icon from './Icon.svelte';

	type Props = {
		guidance: Guidance;
		onchoose: (guidance: Guidance) => void;
	};

	let { guidance, onchoose }: Props = $props();
	const other = $derived<Guidance>(guidance === 'guided' ? 'exploratory' : 'guided');
	const shown = $derived(guidanceDetails[guidance]);
</script>

<button
	type="button"
	onclick={() => onchoose(other)}
	aria-label="Mode: {shown.label}. Switch to {guidanceDetails[other].label.toLowerCase()}"
	title="{shown.explained}. Click for {guidanceDetails[other].label.toLowerCase()}."
	class="flex h-9 shrink-0 items-center gap-1.5 rounded-full px-3 text-sm text-zinc-500 hover:bg-zinc-100 hover:text-zinc-800 dark:text-zinc-400 dark:hover:bg-zinc-700 dark:hover:text-zinc-100"
>
	<Icon name={shown.icon} />
	<span class="hidden sm:inline">{shown.label}</span>
</button>
