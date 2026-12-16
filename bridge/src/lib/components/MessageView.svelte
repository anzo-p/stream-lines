<script lang="ts">
	import type { Message } from '#lib/desk.svelte.ts';
	import { renderMarkdown } from '#lib/markdown.ts';

	let { message }: { message: Message } = $props();
	const lastStep = $derived(message.progress.at(-1));

	// A streamed answer grows many times a second, and rendering all of it costs more the longer
	// it is. So while it streams, it is rendered at most this often.
	const renderIntervalMs = 100;
	let html = $state('');
	let renderedAt = 0;
	let timer: ReturnType<typeof setTimeout> | undefined;

	function render() {
		timer = undefined;
		renderedAt = performance.now();
		html = renderMarkdown(message.text);
	}

	$effect(() => {
		if (message.role !== 'assistant') return;
		void message.text;
		if (!message.pending) {
			clearTimeout(timer);
			render();
		} else if (timer === undefined) {
			timer = setTimeout(render, Math.max(0, renderedAt + renderIntervalMs - performance.now()));
		}
	});

	$effect(() => () => clearTimeout(timer));
</script>

{#if message.role === 'user'}
	<div class="flex justify-end">
		<p
			class="max-w-[85%] rounded-3xl bg-zinc-100 px-5 py-2.5 leading-7 whitespace-pre-wrap dark:bg-zinc-800"
		>
			{message.text}
		</p>
	</div>
{:else}
	<div class="space-y-3 leading-7">
		{#if message.progress.length > 0}
			{#if message.pending && !message.text}
				<p class="flex items-center gap-2 text-sm text-zinc-500" aria-live="polite">
					<span class="size-2 animate-pulse rounded-full bg-zinc-400"></span>
					{lastStep}
				</p>
			{:else}
				<details class="text-sm text-zinc-500">
					<summary class="cursor-pointer select-none">
						{message.progress.length}
						{message.progress.length === 1 ? 'step' : 'steps'}
					</summary>
					<ol class="mt-2 list-decimal space-y-1 pl-5">
						{#each message.progress as step, i (i)}
							<li>{step}</li>
						{/each}
					</ol>
				</details>
			{/if}
		{:else if message.pending && !message.text}
			<span
				class="inline-block size-2.5 animate-pulse rounded-full bg-zinc-400"
				aria-label="Waiting"
			></span>
		{/if}

		{#if message.text}
			<div
				class="prose max-w-none overflow-x-auto prose-zinc dark:prose-invert prose-table:my-2 prose-th:px-3 prose-td:px-3"
			>
				<!-- eslint-disable-next-line svelte/no-at-html-tags -- renderMarkdown keeps only formatting tags -->
				{@html html}
			</div>
		{/if}

		{#if message.failure}
			<p
				class="rounded-xl border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-800 dark:border-red-900 dark:bg-red-950 dark:text-red-200"
				role="alert"
			>
				{message.failure.message}
			</p>
		{/if}
	</div>
{/if}
