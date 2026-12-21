<script lang="ts">
	import { ask } from '#lib/ask.ts';
	import { conversations } from '#lib/conversations.svelte.ts';
	import { modeDetails } from '#lib/modes.ts';
	import Composer from './Composer.svelte';
	import ModelPicker from './ModelPicker.svelte';

	const details = $derived(modeDetails(conversations.mode));
</script>

<Composer
	busy={conversations.busy}
	placeholder={details.placeholder}
	onsend={ask}
	onstop={() => conversations.stop()}
	beforeSend={conversations.mode === 'equity-research' ? modelPicker : undefined}
/>
<p class="mt-2 text-center text-xs text-zinc-500">{details.note}</p>

{#snippet modelPicker()}
	<ModelPicker
		equityResearchModel={conversations.equityResearchModel}
		onchoose={(equityResearchModel: string | undefined) =>
			conversations.chooseEquityResearchModel(equityResearchModel)}
	/>
{/snippet}
