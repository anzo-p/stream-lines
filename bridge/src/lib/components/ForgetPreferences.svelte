<script lang="ts">
	import { onMount, tick } from 'svelte';
	import { asFailure } from '#lib/brook/client.ts';
	import Icon from '#lib/components/Icon.svelte';
	import { forgetPreferences } from '#lib/preferences.ts';

	const showDoneForMs = 3000;

	type Step =
		| { kind: 'ready' }
		| { kind: 'confirming' }
		| { kind: 'forgetting' }
		| { kind: 'forgotten' }
		| { kind: 'failed'; message: string };

	let step = $state<Step>({ kind: 'ready' });
	const asking = $derived(
		step.kind === 'confirming' || step.kind === 'forgetting' || step.kind === 'failed'
	);
	let toggle: HTMLButtonElement;
	const controller = new AbortController();
	onMount(() => () => controller.abort());

	$effect(() => {
		if (step.kind !== 'forgotten') return;
		const timer = setTimeout(() => (step = { kind: 'ready' }), showDoneForMs);
		return () => clearTimeout(timer);
	});

	async function forget() {
		step = { kind: 'forgetting' };
		try {
			await forgetPreferences(controller.signal);
			step = { kind: 'forgotten' };
			await tick();
			toggle.focus();
		} catch (error) {
			if (!controller.signal.aborted) step = { kind: 'failed', message: asFailure(error).message };
		}
	}

	function close() {
		step = { kind: 'ready' };
		toggle.focus();
	}

	function closeOnEscape(event: KeyboardEvent) {
		if (asking && step.kind !== 'forgetting' && event.key === 'Escape') close();
	}
</script>

<svelte:window onkeydown={closeOnEscape} />

<button
	bind:this={toggle}
	type="button"
	aria-label="Reset preferences"
	title="Clears how Amazon Bedrock has adapted answers to your style."
	aria-expanded={asking}
	aria-controls="reset-preferences"
	disabled={step.kind === 'forgetting'}
	onclick={() => (asking ? close() : (step = { kind: 'confirming' }))}
	class="shrink-0 rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-200 hover:text-zinc-900 aria-expanded:bg-zinc-200 aria-expanded:text-zinc-900 dark:hover:bg-zinc-800 dark:hover:text-zinc-100 dark:aria-expanded:bg-zinc-800 dark:aria-expanded:text-zinc-100"
>
	<Icon name={step.kind === 'forgotten' ? 'check' : 'brainReset'} class="size-5" />
</button>
<span role="status" class="sr-only">{step.kind === 'forgotten' ? 'Preferences reset' : ''}</span>
{#if asking}
	<!-- order-last and basis-full put it on a line of its own, below the account row. -->
	<div
		id="reset-preferences"
		class="order-last basis-full rounded-lg border border-zinc-200 p-3 text-xs dark:border-zinc-800"
	>
		{#if step.kind === 'failed'}
			<p role="alert" class="text-red-700 dark:text-red-300">{step.message}</p>
		{:else}
			<p class="text-zinc-600 dark:text-zinc-300">
				Reset preferences? This clears how Amazon Bedrock has adapted answers to your style.
			</p>
		{/if}
		<div class="mt-2 flex justify-end gap-1">
			<button
				type="button"
				disabled={step.kind === 'forgetting'}
				onclick={close}
				class="rounded-full px-3 py-1 hover:bg-zinc-200 disabled:opacity-50 dark:hover:bg-zinc-800"
			>
				Cancel
			</button>
			<button
				type="button"
				disabled={step.kind === 'forgetting'}
				onclick={() => void forget()}
				class="rounded-full bg-zinc-900 px-3 py-1 text-white hover:bg-zinc-700 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-zinc-300"
			>
				{step.kind === 'failed' ? 'Try again' : 'Reset'}
			</button>
		</div>
	</div>
{/if}
