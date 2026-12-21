<script lang="ts">
	import ModeComposer from '#lib/components/ModeComposer.svelte';
	import { ask } from '#lib/ask.ts';
	import { conversations } from '#lib/conversations.svelte.ts';
	import { pickStarters } from '#lib/starters.ts';

	let starters = $state(pickStarters());
</script>

<div class="flex flex-1 flex-col items-center gap-6 overflow-y-auto px-4 pt-[22vh] pb-8">
	<h1 class="text-center text-3xl font-semibold tracking-tight">
		{conversations.mode === 'language-model'
			? 'What is on your mind?'
			: 'What would you like to know?'}
	</h1>
	<div class="w-full max-w-3xl">
		<ModeComposer />
	</div>
	{#if conversations.mode === 'equity-research' && starters.length > 0}
		<div class="flex max-w-3xl flex-col items-center gap-2">
			<button
				type="button"
				onclick={() => (starters = pickStarters(starters))}
				aria-label="Other starters"
				title="Other starters"
				class="rounded-full p-2 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
			>
				<svg viewBox="0 0 24 24" class="size-4" fill="none" stroke="currentColor" stroke-width="2">
					<path
						d="M20 12a8 8 0 1 1-2.34-5.66M20 4v4h-4"
						stroke-linecap="round"
						stroke-linejoin="round"
					/>
				</svg>
			</button>
			<ul class="flex flex-wrap justify-center gap-2">
				{#each starters as starter (starter)}
					<li>
						<button
							type="button"
							onclick={() => ask(starter)}
							class="rounded-full border border-zinc-200 px-4 py-1.5 text-sm text-zinc-600 hover:bg-zinc-50 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800"
						>
							{starter}
						</button>
					</li>
				{/each}
			</ul>
		</div>
	{/if}
</div>
