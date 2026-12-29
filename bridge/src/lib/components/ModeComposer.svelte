<script lang="ts">
	import { conversations } from '#lib/conversations/store.svelte.ts';
	import { suggest } from '#lib/conversations/suggestions.ts';
	import { modeDetails } from '#lib/modes.ts';
	import Composer from './Composer.svelte';
	import ModelPicker from './ModelPicker.svelte';

	const details = $derived(modeDetails(conversations.mode));
</script>

<Composer
	busy={conversations.busy}
	placeholder={details.placeholder}
	onsend={(prompt: string) => conversations.ask(prompt)}
	onstop={() => conversations.stop()}
	beforeSend={conversations.mode === 'equity-research' ? modelPicker : undefined}
	onsuggest={conversations.mode === 'equity-research' ? suggest : undefined}
/>
<p class="mt-2 text-center text-xs text-zinc-500">{details.note}</p>

{#snippet modelPicker()}
	<ModelPicker
		equityResearchModel={conversations.equityResearchModel}
		onchoose={(equityResearchModel: string | undefined) =>
			conversations.chooseEquityResearchModel(equityResearchModel)}
	/>
{/snippet}
