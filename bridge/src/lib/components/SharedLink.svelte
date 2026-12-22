<script lang="ts">
	import { onMount } from 'svelte';
	import { asFailure } from '#lib/brook/client.ts';
	import { copied, linkTo, stopSharing } from '#lib/sharing.ts';

	let {
		id,
		question,
		justShared = false
	}: { id: string; question: string; justShared?: boolean } = $props();

	const link = $derived(linkTo(id));
	const hasShareMenu = 'share' in navigator;
	const controller = new AbortController();
	let stopped = $state(false);
	let note = $state('');
	const textButton = 'rounded-full px-3 py-1 hover:bg-zinc-100 dark:hover:bg-zinc-800';

	onMount(() => {
		if (justShared) void handOut();
		return () => controller.abort();
	});

	async function handOut() {
		if (hasShareMenu && matchMedia('(pointer: coarse)').matches) await openShareMenu();
		else if (await copied(link)) note = 'Link copied';
	}

	async function openShareMenu() {
		try {
			await navigator.share({ text: question, url: link });
		} catch {
			// Closed without sharing, or the browser waits for a tap of its own: Share… stays.
		}
	}

	async function copyLink() {
		note = (await copied(link)) ? 'Link copied' : 'Could not copy the link';
	}

	async function stop() {
		try {
			await stopSharing(id, controller.signal);
			stopped = true;
		} catch (error) {
			if (!controller.signal.aborted) note = asFailure(error).message;
		}
	}
</script>

{#if stopped}
	<p class="px-3 py-1 text-zinc-500" role="status">
		You stopped sharing it. The link no longer works.
	</p>
{:else}
	<div class="flex flex-wrap items-center gap-x-1 gap-y-2">
		<button type="button" onclick={() => void copyLink()} class={textButton}>Copy link</button>
		{#if hasShareMenu}
			<button type="button" onclick={() => void openShareMenu()} class={textButton}>Share…</button>
		{/if}
		<button type="button" onclick={() => void stop()} class={textButton}>Stop sharing</button>
		<p class="px-2 text-zinc-500" role="status">{note}</p>
		<p class="basis-full px-3 text-xs text-zinc-500">
			Anyone signed in to Bridge with the link sees this answer and your email.
		</p>
	</div>
{/if}
