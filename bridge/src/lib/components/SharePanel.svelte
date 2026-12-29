<script lang="ts">
	import { onMount } from 'svelte';
	import { asFailure } from '#lib/brook/client.ts';
	import type { SharedAnswer } from '#lib/brook/shared-answers.ts';
	import { share } from '#lib/conversations/sharing.ts';
	import Icon from './Icon.svelte';
	import SharedLink from './SharedLink.svelte';

	type Props = { conversationId: string; answerId: string; onclose: () => void };

	let { conversationId, answerId, onclose }: Props = $props();

	type Step =
		| { kind: 'sharing' }
		| { kind: 'shared'; shared: SharedAnswer }
		| { kind: 'failed'; message: string };

	let step = $state<Step>({ kind: 'sharing' });
	let panel: HTMLDivElement;
	const controller = new AbortController();

	onMount(() => {
		void start();
		return () => controller.abort();
	});

	$effect(() => {
		void step;
		const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
		panel.scrollIntoView({ block: 'nearest', behavior: still ? 'instant' : 'smooth' });
	});

	async function start() {
		step = { kind: 'sharing' };
		try {
			step = { kind: 'shared', shared: await share(conversationId, answerId, controller.signal) };
		} catch (error) {
			if (!controller.signal.aborted) step = { kind: 'failed', message: asFailure(error).message };
		}
	}
</script>

<div
	bind:this={panel}
	class="flex scroll-mb-8 items-start gap-2 rounded-2xl border border-zinc-200 px-3 py-2 text-sm dark:border-zinc-700"
>
	<div class="flex-1">
		{#if step.kind === 'sharing'}
			<p class="px-3 py-1 text-zinc-500" role="status">Making a link…</p>
		{:else if step.kind === 'shared'}
			<SharedLink shared={step.shared} justShared />
		{:else}
			<div class="flex flex-wrap items-center gap-x-1">
				<p class="px-3 py-1 text-red-700 dark:text-red-300" role="alert">{step.message}</p>
				<button
					type="button"
					onclick={() => void start()}
					class="rounded-full px-3 py-1 hover:bg-zinc-100 dark:hover:bg-zinc-800"
				>
					Try again
				</button>
			</div>
		{/if}
	</div>
	<button
		type="button"
		aria-label="Close"
		title="Close"
		onclick={onclose}
		class="rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-900 dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
	>
		<Icon name="close" />
	</button>
</div>
