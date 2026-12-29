<script lang="ts">
	import { onMount } from 'svelte';
	import { asFailure } from '#lib/brook/client.ts';
	import type { SharedAnswer } from '#lib/brook/shared-answers.ts';
	import { copied } from '#lib/helpers.ts';
	import { linkTo, stopSharing } from '#lib/conversations/sharing.ts';

	let { shared, justShared = false }: { shared: SharedAnswer; justShared?: boolean } = $props();

	const link = $derived(linkTo(shared.id));
	const firstQuestion = $derived((shared.earlierMessages?.[0] ?? shared.question).text);
	const earlierQuestions = $derived(
		shared.earlierMessages?.filter(({ role }) => role === 'user').length ?? 0
	);
	const whatOthersSee = $derived(
		earlierQuestions === 0
			? 'this answer'
			: earlierQuestions === 1
				? 'this answer, the question and answer before it,'
				: `this answer, the ${earlierQuestions} questions and answers before it,`
	);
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
			await navigator.share({ text: firstQuestion, url: link });
		} catch {
			// Closed without sharing, or the browser waits for a tap of its own: Share… stays.
		}
	}

	async function copyLink() {
		note = (await copied(link)) ? 'Link copied' : 'Could not copy the link';
	}

	async function stop() {
		try {
			await stopSharing(shared.id, controller.signal);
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
			Anyone signed in to Bridge with the link sees {whatOthersSee} and your email.
		</p>
	</div>
{/if}
