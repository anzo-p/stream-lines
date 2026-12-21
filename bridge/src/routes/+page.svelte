<script lang="ts">
	import ModeComposer from '#lib/components/ModeComposer.svelte';
	import { ask } from '#lib/ask.ts';
	import { conversations } from '#lib/conversations.svelte.ts';
	import { modeDetails } from '#lib/modes.ts';
	import { session, signIn } from '#lib/session.svelte.ts';
	import { pickOneStarterPerLevel, pickOneStarterPerSection } from '#lib/starters.ts';

	const pickStarters = (shown: string[] = []) =>
		session.signedIn ? pickOneStarterPerLevel(shown) : pickOneStarterPerSection(shown);
	let starters = $derived(pickStarters());
	const starterChip =
		'rounded-full border border-zinc-200 px-4 py-1.5 text-sm text-zinc-600 dark:border-zinc-700 dark:text-zinc-300';
</script>

<div class="flex flex-1 flex-col items-center gap-6 overflow-y-auto px-4 pt-[22vh] pb-8">
	<h1 class="text-center text-3xl font-semibold tracking-tight">
		{conversations.mode === 'language-model'
			? 'What is on your mind?'
			: 'What would you like to know?'}
	</h1>
	{#if session.signedIn}
		<div class="w-full max-w-3xl">
			<ModeComposer />
		</div>
	{:else}
		<div class="flex w-full max-w-3xl flex-col items-center gap-3">
			<p class="text-center whitespace-pre-line text-zinc-500">
				{modeDetails(conversations.mode).note}
			</p>
			<button
				type="button"
				onclick={() => void signIn()}
				class="w-full rounded-3xl bg-amber-100 px-4 py-4 font-medium text-amber-900 hover:bg-amber-200 dark:bg-amber-900 dark:text-amber-100 dark:hover:bg-amber-800"
			>
				Sign in to ask
			</button>
			{#if session.problem}
				<p class="text-center text-sm text-amber-700 dark:text-amber-300" role="status">
					{session.problem}
				</p>
			{/if}
			<p class="text-center text-xs text-zinc-500">Access is by invitation.</p>
		</div>
	{/if}
	{#if conversations.mode === 'equity-research' && starters.length > 0}
		<div class="flex max-w-3xl flex-col items-center gap-2">
			<div class="flex items-center gap-1">
				{#if !session.signedIn}
					<h2 class="text-sm text-zinc-500">Questions you could ask</h2>
				{/if}
				<button
					type="button"
					onclick={() => (starters = pickStarters(starters))}
					aria-label="Other starters"
					title="Other starters"
					class="rounded-full p-2 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
				>
					<svg
						viewBox="0 0 24 24"
						class="size-4"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
					>
						<path
							d="M20 12a8 8 0 1 1-2.34-5.66M20 4v4h-4"
							stroke-linecap="round"
							stroke-linejoin="round"
						/>
					</svg>
				</button>
			</div>
			<ul class="flex flex-wrap justify-center gap-2">
				{#each starters as starter (starter)}
					<li>
						{#if session.signedIn}
							<button
								type="button"
								onclick={() => ask(starter)}
								class="{starterChip} hover:bg-zinc-50 dark:hover:bg-zinc-800"
							>
								{starter}
							</button>
						{:else}
							<span class="block {starterChip}">{starter}</span>
						{/if}
					</li>
				{/each}
			</ul>
		</div>
	{/if}
</div>
