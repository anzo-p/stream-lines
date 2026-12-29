<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { Side } from '#lib/conversations/list-order.ts';
	import { conversations, type Conversation } from '#lib/conversations/store.svelte.ts';
	import { withId, withoutInvisibleCharacters } from '#lib/helpers.ts';
	import { modes } from '#lib/modes.ts';
	import ConfirmButton from './ConfirmButton.svelte';
	import { foldedSections, toggleFolded } from './folded-sections.svelte.ts';
	import Icon from './Icon.svelte';
	import { resolve } from '$app/paths';

	let { onpick, account }: { onpick: () => void; account: Snippet } = $props();
	let dragged = $state.raw<Conversation | null>(null);
	let dropTarget = $state<{ id: string; side: Side } | null>(null);

	function sideOf(event: DragEvent): Side {
		const { top, height } = (event.currentTarget as HTMLElement).getBoundingClientRect();
		return event.clientY < top + height / 2 ? 'above' : 'below';
	}

	function startDrag(event: DragEvent, conversation: Conversation, movable: boolean) {
		if (!movable || !event.dataTransfer) {
			event.preventDefault();
			return;
		}
		dragged = conversation;
		event.dataTransfer.effectAllowed = 'move';
		event.dataTransfer.setData('application/x-bridge-conversation', conversation.id);
	}

	function draggedOnto(conversation: Conversation, movable: boolean): Conversation | null {
		return movable && dragged?.mode === conversation.mode ? dragged : null;
	}

	function dragOver(event: DragEvent, conversation: Conversation, movable: boolean) {
		const moving = draggedOnto(conversation, movable);
		if (!moving) return;
		event.preventDefault();
		if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
		const side = sideOf(event);
		if (conversation.id === moving.id) dropTarget = null;
		else if (dropTarget?.id !== conversation.id || dropTarget.side !== side) {
			dropTarget = { id: conversation.id, side };
		}
	}

	function drop(event: DragEvent, conversation: Conversation, movable: boolean) {
		const moving = draggedOnto(conversation, movable);
		if (!moving) return;
		event.preventDefault();
		void conversations.move(moving.id, conversation.id, sideOf(event));
		endDrag();
	}

	function endDrag() {
		dragged = null;
		dropTarget = null;
	}
</script>

{#snippet listed(conversation: Conversation, movable: boolean)}
	{const title = $derived(withoutInvisibleCharacters(conversation.title))}
	{const sharedBy = $derived(withoutInvisibleCharacters(conversation.sharedBy ?? ''))}
	<li
		class={['group relative', { 'opacity-50': conversation.id === dragged?.id }]}
		draggable={movable}
		ondragstart={(event) => startDrag(event, conversation, movable)}
		ondragover={(event) => dragOver(event, conversation, movable)}
		ondrop={(event) => drop(event, conversation, movable)}
		ondragend={endDrag}
	>
		{#if dropTarget?.id === conversation.id}
			<div
				class="pointer-events-none absolute inset-x-2 h-0.5 rounded-full bg-gold {dropTarget.side ===
				'above'
					? '-top-px'
					: '-bottom-px'}"
			></div>
		{/if}
		<a
			href={resolve('/conversations/[id]', { id: conversation.id })}
			onclick={onpick}
			draggable="false"
			aria-current={conversation.id === conversations.activeId ? 'page' : undefined}
			class="block w-full truncate rounded-lg px-3 py-2 pr-8 text-left text-sm group-hover:bg-zinc-200 aria-[current=page]:bg-zinc-200 aria-[current=page]:shadow-[inset_3px_0_0_var(--color-gold)] dark:group-hover:bg-zinc-800 dark:aria-[current=page]:bg-zinc-800"
		>
			{title}
			{#if sharedBy}
				<span class="flex gap-1 text-xs text-zinc-500">
					from
					<span
						class="min-w-0 flex-1 overflow-hidden [mask-image:linear-gradient(to_left,transparent,black_1.5rem)]"
						title={sharedBy}
					>
						{sharedBy}
					</span>
				</span>
			{/if}
		</a>
		<div class="absolute inset-y-0 right-1 flex items-center">
			<ConfirmButton
				label="Delete {title}"
				message="This conversation will be removed permanently."
				confirmCaption="Delete"
				placement="below"
				onconfirm={() => conversations.remove(conversation.id)}
				class="hidden rounded p-1 text-zinc-500 group-hover:block hover:text-attention focus:block aria-expanded:block aria-expanded:text-attention"
			>
				<Icon name="close" />
			</ConfirmButton>
		</div>
	</li>
{/snippet}

{#snippet section(id: string, heading: string, shown: Conversation[], movable: boolean)}
	{#if shown.length > 0}
		{const open = $derived(!foldedSections.has(id))}
		<!-- A folded section still shows the open conversation, so that it never goes out of sight. -->
		{const listedNow = $derived(open ? shown : shown.filter(withId(conversations.activeId)))}
		<section aria-labelledby="{id}-heading">
			<h2 id="{id}-heading">
				<button
					type="button"
					aria-expanded={open}
					aria-controls="{id}-list"
					onclick={() => toggleFolded(id)}
					class="flex w-full items-center gap-1 rounded-lg px-3 pb-1 text-left text-xs font-medium text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-100"
				>
					<Icon name="next" class="size-3 transition-transform {open ? 'rotate-90' : ''}" />
					{heading}
				</button>
			</h2>
			<ul
				id="{id}-list"
				class="space-y-0.5"
				ondragleave={(event) => {
					if (!event.currentTarget.contains(event.relatedTarget as Node | null)) dropTarget = null;
				}}
			>
				{#each listedNow as conversation (conversation.id)}
					{@render listed(conversation, movable)}
				{/each}
			</ul>
		</section>
	{/if}
{/snippet}

<nav class="flex h-full flex-col gap-2 p-3" aria-label="Conversations">
	<a
		href={resolve('/')}
		onclick={onpick}
		class="flex items-center gap-2 rounded-lg px-3 py-2 text-left text-sm font-medium hover:bg-zinc-200 dark:hover:bg-zinc-800"
	>
		<Icon name="plus" />
		New conversation
	</a>

	<div class="flex-1 space-y-6 overflow-y-auto">
		{@render section('shared-with-you', 'Shared with you', conversations.sharedWithYou, false)}
		{#each modes as mode (mode.value)}
			{@render section(mode.value, mode.label, conversations.yoursIn(mode.value), true)}
		{/each}
	</div>

	{#if conversations.syncProblem}
		<p class="px-3 text-xs text-zinc-500" role="status">{conversations.syncProblem}</p>
	{/if}

	<div class="border-t border-zinc-200 pt-2 dark:border-zinc-800">
		{@render account()}
	</div>
</nav>
