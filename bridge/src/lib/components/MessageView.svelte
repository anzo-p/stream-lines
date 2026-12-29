<script lang="ts">
	import { clock } from '#lib/clock.svelte.ts';
	import { maxPromptChars } from '#lib/protocol/settings.ts';
	import type { Message } from '#lib/conversations/message-tree.ts';
	import { renderMarkdown } from '#lib/markdown/markdown.ts';
	import { dateAndTime, timeAgo, withoutInvisibleCharacters } from '#lib/helpers.ts';
	import Icon from './Icon.svelte';
	import SharePanel from './SharePanel.svelte';

	type Props = {
		message: Message;
		questionBranches?: { shownBranchIndex: number; branchCount: number } | null;
		answered?: boolean;
		busy?: boolean;
		onedit?: (prompt: string) => void;
		onretry?: () => void;
		onbranch?: (branchIndex: number) => void;
		shareFromConversationId?: string | null;
	};

	let {
		message,
		questionBranches = null,
		answered = false,
		busy = false,
		onedit,
		onretry,
		onbranch,
		shareFromConversationId = null
	}: Props = $props();
	const steps = $derived(message.progress.map(withoutInvisibleCharacters));
	const lastStep = $derived(steps.at(-1));
	const shareableFrom = $derived(message.failure || !message.text ? null : shareFromConversationId);
	let editing = $state(false);
	let draft = $state('');
	let sharing = $state(false);
	const iconButton =
		'rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-900 disabled:pointer-events-none disabled:opacity-30 dark:hover:bg-zinc-800 dark:hover:text-zinc-100';

	function sendEdit() {
		const text = draft.trim();
		if (!text || busy) return;
		editing = false;
		onedit?.(text);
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
			{@attach focusAtEnd}
			onkeydown={onEditKeydown}
			maxlength={maxPromptChars}
			aria-label="Edit the question"
			class="field-sizing-content max-h-60 min-h-12 w-full resize-none rounded-3xl bg-gold/25 px-5 py-2.5 text-answer leading-6 outline-none dark:bg-send/50"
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
				class="rounded-full bg-send px-3 py-1.5 text-white disabled:opacity-30"
			>
				Send
			</button>
		</div>
	</form>
{:else if message.role === 'user'}
	<div class="group flex flex-col items-end gap-1">
		<p
			class="max-w-[85%] rounded-3xl bg-gold/32 px-5 py-2.5 text-answer leading-6 whitespace-pre-wrap dark:bg-send/50"
		>
			{withoutInvisibleCharacters(message.text)}
		</p>
		{#if onedit}
			<button
				type="button"
				aria-label="Edit"
				title="Edit"
				disabled={busy}
				onclick={() => {
					draft = message.text;
					editing = true;
				}}
				class={[
					iconButton,
					!answered && 'md:opacity-0 md:group-hover:opacity-100 md:focus-visible:opacity-100'
				]}
			>
				<Icon name="edit" />
			</button>
		{/if}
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
						{#each steps as step, i (i)}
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
				class="prose prose-sm max-w-none overflow-x-auto text-answer prose-zinc dark:prose-invert prose-a:text-greenback prose-table:my-2 prose-thead:border-gold not-dark:prose-thead:border-b-2 prose-th:px-3 prose-td:px-3 [&_td_strong]:font-normal"
			>
				<!-- eslint-disable-next-line svelte/no-at-html-tags -- renderMarkdown keeps only formatting and math tags -->
				{@html html}
			</div>
		{/if}

		{#if message.failure}
			<p
				class="rounded-xl border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-800 dark:border-red-900 dark:bg-red-950 dark:text-red-200"
				role="alert"
			>
				{withoutInvisibleCharacters(message.failure.message)}
			</p>
		{/if}

		{#if !message.pending}
			<div class="flex items-center gap-1 text-sm text-zinc-500">
				{#if questionBranches && onbranch}
					{const { shownBranchIndex, branchCount } = $derived(questionBranches)}
					<button
						type="button"
						aria-label="Previous version"
						title="Previous version"
						disabled={busy || shownBranchIndex === 0}
						onclick={() => onbranch(shownBranchIndex - 1)}
						class={iconButton}
					>
						<Icon name="previous" />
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
						<Icon name="next" />
					</button>
				{/if}
				{#if onretry}
					<button
						type="button"
						aria-label="Retry"
						title="Retry"
						disabled={busy}
						onclick={onretry}
						class={iconButton}
					>
						<Icon name="retry" />
					</button>
				{/if}
				{#if shareableFrom}
					<button
						type="button"
						aria-label="Share"
						title="Share"
						aria-expanded={sharing}
						onclick={() => (sharing = !sharing)}
						class={iconButton}
					>
						<Icon name="share" />
					</button>
				{/if}
				{#if message.answeredAt !== null}
					{const answeredAt = $derived(new Date(message.answeredAt))}
					<time class="group/time ml-1" datetime={answeredAt.toISOString()}>
						<span class="group-hover/time:hidden">{timeAgo(message.answeredAt, clock.now)}</span>
						<span class="hidden group-hover/time:inline">
							{dateAndTime(answeredAt)}
						</span>
					</time>
				{/if}
			</div>
			{#if sharing && shareableFrom}
				<SharePanel
					conversationId={shareableFrom}
					answerId={message.id}
					onclose={() => (sharing = false)}
				/>
			{/if}
		{/if}
	</div>
{/if}
