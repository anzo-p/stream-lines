<script lang="ts">
	import Icon from '#lib/components/Icon.svelte';
	import ModeComposer from '#lib/components/ModeComposer.svelte';
	import NoticeBanner from '#lib/components/NoticeBanner.svelte';
	import SignIn from '#lib/components/SignIn.svelte';
	import { conversations } from '#lib/conversations/store.svelte.ts';
	import { modeDetails } from '#lib/modes.ts';
	import { session } from '#lib/session/session.svelte.ts';
	import { pickOneStarterPerLevel, pickOneStarterPerSection } from '#lib/starters.ts';

	const pickStarters = (shown: string[] = []) =>
		session.signedIn ? pickOneStarterPerLevel(shown) : pickOneStarterPerSection(shown);
	let starters = $derived(pickStarters());
	const starterChip =
		'rounded-full border border-zinc-200 px-4 py-1.5 text-sm text-zinc-600 dark:border-zinc-700 dark:text-zinc-300';
</script>

<NoticeBanner />
<div class="flex flex-1 flex-col items-center gap-6 overflow-y-auto px-4 pt-[22vh] pb-8">
	<h1 class="thread-column text-center text-3xl font-semibold tracking-tight">
		{conversations.mode === 'language-model'
			? 'What is on your mind?'
			: 'What would you like to know?'}
	</h1>
	{#if session.signedIn}
		<div class="thread-column">
			<ModeComposer />
		</div>
	{:else}
		<div class="thread-column flex flex-col items-center gap-3">
			<p class="text-center whitespace-pre-line text-zinc-500">
				{modeDetails(conversations.mode).note}
			</p>
			<SignIn label="Sign in to ask" />
		</div>
	{/if}
	{#if conversations.mode === 'equity-research' && starters.length > 0}
		<div class="thread-column flex flex-col items-center gap-2">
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
					<Icon name="refresh" />
				</button>
			</div>
			<ul class="flex flex-wrap justify-center gap-2">
				{#each starters as starter (starter)}
					<li>
						{#if session.signedIn}
							<button
								type="button"
								onclick={() => conversations.ask(starter)}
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
