<script lang="ts">
	import { onMount } from 'svelte';
	import { asFailure } from '#lib/brook/client.ts';
	import { forgetPreferences } from '#lib/preferences.ts';

	type Step =
		| { kind: 'ready' }
		| { kind: 'forgetting' }
		| { kind: 'forgotten' }
		| { kind: 'failed'; message: string };

	let step = $state<Step>({ kind: 'ready' });
	const controller = new AbortController();
	onMount(() => () => controller.abort());

	async function forget() {
		step = { kind: 'forgetting' };
		try {
			await forgetPreferences(controller.signal);
			step = { kind: 'forgotten' };
		} catch (error) {
			if (!controller.signal.aborted) step = { kind: 'failed', message: asFailure(error).message };
		}
	}
</script>

<div class="flex flex-wrap items-center gap-x-2 px-3 py-1 text-xs text-zinc-500">
	<button
		type="button"
		title="Noted from your equity research questions, and used in later answers."
		disabled={step.kind === 'forgetting'}
		onclick={() => void forget()}
		class="rounded hover:text-zinc-900 disabled:opacity-50 dark:hover:text-zinc-100"
	>
		Forget my preferences
	</button>
	{#if step.kind === 'forgotten'}
		<span role="status">Forgotten</span>
	{:else if step.kind === 'failed'}
		<span role="alert" class="text-red-700 dark:text-red-300">{step.message}</span>
	{/if}
</div>
