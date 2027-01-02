<script lang="ts">
	import { clock } from '#lib/clock.svelte.ts';
	import type { Message } from '#lib/conversations/message-tree.ts';
	import { guidanceDetails } from '#lib/guidance.ts';
	import { dateAndTime, timeAgo, withoutInvisibleCharacters } from '#lib/helpers.ts';
	import type { Guidance } from '#lib/protocol/guidance.ts';
	import { renderMarkdown } from '#lib/markdown/markdown.ts';
	import Icon from './Icon.svelte';
	import { iconButton } from './icon-button.ts';
	import SharePanel from './SharePanel.svelte';

	type Props = {
		answer: Message;
		questionBranches?: { shownBranchIndex: number; branchCount: number } | null;
		busy?: boolean;
		onretry?: () => void;
		onbranch?: (branchIndex: number) => void;
		shareFromConversationId?: string | null;
		/** The mode that the answer came in, to show beside it, or null for none. */
		guidance?: Guidance | null;
	};

	let {
		answer,
		questionBranches = null,
		busy = false,
		onretry,
		onbranch,
		shareFromConversationId = null,
		guidance = null
	}: Props = $props();
	const steps = $derived(answer.progress.map(withoutInvisibleCharacters));
	const lastStep = $derived(steps.at(-1));
	const stepCount = $derived(`${steps.length} ${steps.length === 1 ? 'step' : 'steps'}`);
	const working = $derived(answer.pending && !answer.text);
	let stepsShown = $state(false);
	let stepList = $state<HTMLOListElement>();

	function showNewestStep(event: Event) {
		const opened = (event.currentTarget as HTMLDetailsElement).open;
		if (opened && answer.pending) stepList?.lastElementChild?.scrollIntoView({ block: 'nearest' });
	}
	const shareableFrom = $derived(answer.failure || !answer.text ? null : shareFromConversationId);
	let sharing = $state(false);

	const renderIntervalMs = 100;
	let html = $state('');
	let renderedAt = 0;
	let timer: ReturnType<typeof setTimeout> | undefined;

	function render() {
		timer = undefined;
		renderedAt = performance.now();
		html = renderMarkdown(answer.text);
	}

	$effect(() => {
		void answer.text;
		if (!answer.pending) {
			clearTimeout(timer);
			render();
		} else if (timer === undefined) {
			timer = setTimeout(render, Math.max(0, renderedAt + renderIntervalMs - performance.now()));
		}
	});

	$effect(() => () => clearTimeout(timer));
</script>

<div class="space-y-3 leading-7">
	{#if answer.progress.length > 0}
		<details bind:open={stepsShown} ontoggle={showNewestStep} class="text-sm text-zinc-500">
			<summary class="cursor-pointer select-none">
				{#if working}
					<span class="mx-1 inline-block size-2 animate-pulse rounded-full bg-zinc-400 align-middle"
					></span>
				{/if}
				<span aria-live={working ? 'polite' : undefined}>
					{#if !working}
						{stepCount}
					{:else if stepsShown}
						{stepCount} so far
					{:else}
						{lastStep}
					{/if}
				</span>
			</summary>
			<ol bind:this={stepList} class="mt-2 list-decimal space-y-1 pl-5">
				{#each steps as step, i (i)}
					<li>{step}</li>
				{/each}
			</ol>
		</details>
	{:else if answer.pending && !answer.text}
		<span class="inline-block size-2.5 animate-pulse rounded-full bg-zinc-400" aria-label="Waiting"
		></span>
	{/if}

	{#if answer.text}
		<div
			class="prose prose-sm max-w-none overflow-x-auto text-answer prose-zinc dark:prose-invert prose-a:text-greenback prose-table:my-2 prose-thead:border-gold not-dark:prose-thead:border-b-2 prose-th:px-3 prose-td:px-3 [&_td_strong]:font-normal"
		>
			<!-- eslint-disable-next-line svelte/no-at-html-tags -- renderMarkdown keeps only formatting and math tags -->
			{@html html}
		</div>
	{/if}

	{#if answer.failure}
		<p
			class="rounded-xl border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-800 dark:border-red-900 dark:bg-red-950 dark:text-red-200"
			role="alert"
		>
			{withoutInvisibleCharacters(answer.failure.message)}
		</p>
	{/if}

	{#if !answer.pending}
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
			{#if guidance}
				{const { icon, explained } = $derived(guidanceDetails[guidance])}
				<span role="img" aria-label={explained} title={explained} class="p-1.5">
					<Icon name={icon} />
				</span>
			{/if}
			{#if answer.answeredAt !== null}
				{const answeredAt = $derived(new Date(answer.answeredAt))}
				<time class="group/time ml-1" datetime={answeredAt.toISOString()}>
					<span class="group-hover/time:hidden">{timeAgo(answer.answeredAt, clock.now)}</span>
					<span class="hidden group-hover/time:inline">
						{dateAndTime(answeredAt)}
					</span>
				</time>
			{/if}
		</div>
		{#if sharing && shareableFrom}
			<SharePanel
				conversationId={shareableFrom}
				answerId={answer.id}
				onclose={() => (sharing = false)}
			/>
		{/if}
	{/if}
</div>
