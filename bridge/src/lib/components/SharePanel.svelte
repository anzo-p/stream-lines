<script lang="ts">
	import { onMount } from 'svelte';
	import { BrookError } from '#lib/brook/client.ts';
	import { copied, linkTo, share, stopSharing } from '#lib/sharing.ts';
	import Icon from './Icon.svelte';

	type Props = { conversationId: string; answerId: string; question: string; onclose: () => void };

	let { conversationId, answerId, question, onclose }: Props = $props();

	type Step =
		| { kind: 'sharing' }
		| { kind: 'shared'; id: string; link: string; note: string }
		| { kind: 'stopped' }
		| { kind: 'failed'; message: string };

	let step = $state<Step>({ kind: 'sharing' });
	const hasShareMenu = 'share' in navigator;
	const controller = new AbortController();
	const textButton =
		'rounded-full px-3 py-1 hover:bg-zinc-100 disabled:opacity-30 dark:hover:bg-zinc-800';

	onMount(() => {
		void start();
		return () => controller.abort();
	});

	async function start() {
		step = { kind: 'sharing' };
		try {
			const { id } = await share(conversationId, answerId, controller.signal);
			const link = linkTo(id);
			step = { kind: 'shared', id, link, note: '' };
			if (hasShareMenu && matchMedia('(pointer: coarse)').matches) await openShareMenu(link);
			else if (await copied(link)) note('Link copied');
		} catch (error) {
			if (!controller.signal.aborted) step = { kind: 'failed', message: messageOf(error) };
		}
	}

	async function openShareMenu(link: string) {
		try {
			await navigator.share({ text: question, url: link });
		} catch {
			// Closed without sharing, or the browser waits for a tap of its own: Share… stays.
		}
	}

	async function copyLink(link: string) {
		note((await copied(link)) ? 'Link copied' : 'Could not copy the link');
	}

	async function stop(id: string) {
		try {
			await stopSharing(id, controller.signal);
			step = { kind: 'stopped' };
		} catch (error) {
			if (!controller.signal.aborted) note(messageOf(error));
		}
	}

	function note(text: string) {
		if (step.kind === 'shared') step.note = text;
	}

	function messageOf(error: unknown): string {
		return error instanceof BrookError ? error.failure.message : 'Could not reach Brook. Try again';
	}
</script>

<div
	class="flex items-start gap-2 rounded-2xl border border-zinc-200 px-3 py-2 text-sm dark:border-zinc-700"
>
	<div class="flex flex-1 flex-wrap items-center gap-x-1 gap-y-2">
		{#if step.kind === 'sharing'}
			<p class="px-3 py-1 text-zinc-500" role="status">Making a link…</p>
		{:else if step.kind === 'shared'}
			{@const { id, link } = step}
			<button type="button" onclick={() => void copyLink(link)} class={textButton}>
				Copy link
			</button>
			{#if hasShareMenu}
				<button type="button" onclick={() => void openShareMenu(link)} class={textButton}>
					Share…
				</button>
			{/if}
			<button type="button" onclick={() => void stop(id)} class={textButton}>Stop sharing</button>
			<p class="px-2 text-zinc-500" role="status">{step.note}</p>
			<p class="basis-full px-3 text-xs text-zinc-500">
				Anyone signed in to Bridge with the link sees this answer and your email.
			</p>
		{:else if step.kind === 'stopped'}
			<p class="px-3 py-1 text-zinc-500" role="status">
				You stopped sharing it. The link no longer works.
			</p>
		{:else}
			<p class="px-3 py-1 text-red-700 dark:text-red-300" role="alert">{step.message}</p>
			<button type="button" onclick={() => void start()} class={textButton}>Try again</button>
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
