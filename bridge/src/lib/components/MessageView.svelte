<script lang="ts">
	import { clock } from '#lib/clock.svelte.ts';
	import { maxPromptChars } from '#lib/conversation.ts';
	import type { Message } from '#lib/message-tree.ts';
	import { renderMarkdown } from '#lib/markdown.ts';
	import { timeAgo } from '#lib/time-ago.ts';

	type Props = {
		message: Message;
		questionBranches: { shownBranchIndex: number; branchCount: number } | null;
		busy: boolean;
		onedit: (prompt: string) => void;
		onretry: () => void;
		onbranch: (branchIndex: number) => void;
	};

	let { message, questionBranches, busy, onedit, onretry, onbranch }: Props = $props();
	const lastStep = $derived(message.progress.at(-1));
	let editing = $state(false);
	let draft = $state('');
	const iconButton =
		'rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-900 disabled:pointer-events-none disabled:opacity-30 dark:hover:bg-zinc-800 dark:hover:text-zinc-100';

	function sendEdit() {
		const text = draft.trim();
		if (!text || busy) return;
		editing = false;
		onedit(text);
	}

	function onEditKeydown(event: KeyboardEvent) {
		if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
			event.preventDefault();
			sendEdit();
		} else if (event.key === 'Escape') {
			editing = false;
		}
	}

	function focusAtEnd(box: HTMLTextAreaElement) {
		box.focus();
		box.setSelectionRange(box.value.length, box.value.length);
	}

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

{#if message.role === 'user' && editing}
	<form
		class="ml-auto max-w-[85%] space-y-2"
		onsubmit={(event) => {
			event.preventDefault();
			sendEdit();
		}}
	>
		<textarea
			bind:value={draft}
			use:focusAtEnd
			onkeydown={onEditKeydown}
			maxlength={maxPromptChars}
			aria-label="Edit the question"
			class="field-sizing-content max-h-60 min-h-12 w-full resize-none rounded-3xl bg-zinc-100 px-5 py-2.5 leading-7 outline-none dark:bg-zinc-800"
		></textarea>
		<div class="flex justify-end gap-2 text-sm">
			<button
				type="button"
				onclick={() => (editing = false)}
				class="rounded-full px-3 py-1.5 hover:bg-zinc-100 dark:hover:bg-zinc-800"
			>
				Cancel
			</button>
			<button
				type="submit"
				disabled={!draft.trim() || busy}
				class="rounded-full bg-zinc-900 px-3 py-1.5 text-white disabled:opacity-30 dark:bg-zinc-100 dark:text-zinc-900"
			>
				Send
			</button>
		</div>
	</form>
{:else if message.role === 'user'}
	<div class="group flex flex-col items-end gap-1">
		<p
			class="max-w-[85%] rounded-3xl bg-zinc-100 px-5 py-2.5 leading-7 whitespace-pre-wrap dark:bg-zinc-800"
		>
			{message.text}
		</p>
		<button
			type="button"
			aria-label="Edit"
			title="Edit"
			disabled={busy}
			onclick={() => {
				draft = message.text;
				editing = true;
			}}
			class="{iconButton} md:opacity-0 md:group-hover:opacity-100 md:focus-visible:opacity-100"
		>
			<svg
				viewBox="0 0 24 24"
				class="size-4"
				fill="none"
				stroke="currentColor"
				stroke-width="2"
				stroke-linecap="round"
				stroke-linejoin="round"
				aria-hidden="true"
			>
				<path d="M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16v4ZM13.5 6.5l4 4" />
			</svg>
		</button>
	</div>
{:else}
	<div class="group/answer space-y-3 leading-7">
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

		{#if !message.pending}
			<div class="flex items-center gap-1 text-sm text-zinc-500">
				{#if questionBranches}
					{@const { shownBranchIndex, branchCount } = questionBranches}
					<button
						type="button"
						aria-label="Previous version"
						title="Previous version"
						disabled={busy || shownBranchIndex === 0}
						onclick={() => onbranch(shownBranchIndex - 1)}
						class={iconButton}
					>
						<svg
							viewBox="0 0 24 24"
							class="size-4"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
						>
							<path d="m15 18-6-6 6-6" />
						</svg>
					</button>
					<span class="tabular-nums">{shownBranchIndex + 1} / {branchCount}</span>
					<button
						type="button"
						aria-label="Next version"
						title="Next version"
						disabled={busy || shownBranchIndex === branchCount - 1}
						onclick={() => onbranch(shownBranchIndex + 1)}
						class={iconButton}
					>
						<svg
							viewBox="0 0 24 24"
							class="size-4"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
						>
							<path d="m9 18 6-6-6-6" />
						</svg>
					</button>
				{/if}
				<button
					type="button"
					aria-label="Retry"
					title="Retry"
					disabled={busy}
					onclick={onretry}
					class={iconButton}
				>
					<svg
						viewBox="0 0 24 24"
						class="size-4"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<path d="M20 12a8 8 0 1 1-8-8c2.2 0 4.3.9 5.9 2.4L20 8.5M20 4v4.5h-4.5" />
					</svg>
				</button>
				{#if message.answeredAt !== null}
					{@const answeredAt = new Date(message.answeredAt)}
					<time class="ml-1" datetime={answeredAt.toISOString()}>
						<span class="group-hover/answer:hidden">{timeAgo(message.answeredAt, clock.now)}</span>
						<span class="hidden group-hover/answer:inline">
							{answeredAt.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}
						</span>
					</time>
				{/if}
			</div>
		{/if}
	</div>
{/if}
