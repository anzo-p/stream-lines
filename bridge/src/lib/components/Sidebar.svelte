<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { Side } from '#lib/conversations/list-order.ts';
	import { conversations, type Conversation } from '#lib/conversations/store.svelte.ts';
	import ConfirmButton from './ConfirmButton.svelte';
	import Icon from './Icon.svelte';
	import { resolve } from '$app/paths';

	let { onpick, account }: { onpick: () => void; account: Snippet } = $props();
	const sharedWithYou = $derived(conversations.sharedWithYou);
	const yours = $derived(conversations.yours);
	let draggedId = $state<string | null>(null);
	let dropTarget = $state<{ id: string; side: Side } | null>(null);

	/** Which half of the conversation under the pointer it is on. */
	function sideOf(event: DragEvent): Side {
		const { top, height } = (event.currentTarget as HTMLElement).getBoundingClientRect();
		return event.clientY < top + height / 2 ? 'above' : 'below';
	}

	function startDrag(event: DragEvent, conversation: Conversation, movable: boolean) {
		if (!movable || !event.dataTransfer) {
			event.preventDefault();
			return;
		}
		draggedId = conversation.id;
		event.dataTransfer.effectAllowed = 'move';
		event.dataTransfer.setData('application/x-bridge-conversation', conversation.id);
	}

	function dragOver(event: DragEvent, conversation: Conversation, movable: boolean) {
		if (!movable || draggedId === null) return;
		event.preventDefault();
		if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
		const side = sideOf(event);
		if (conversation.id === draggedId) dropTarget = null;
		else if (dropTarget?.id !== conversation.id || dropTarget.side !== side) {
			dropTarget = { id: conversation.id, side };
		}
	}

	function drop(event: DragEvent, conversation: Conversation, movable: boolean) {
		if (!movable || draggedId === null) return;
		event.preventDefault();
		void conversations.move(draggedId, conversation.id, sideOf(event));
		endDrag();
	}

	function endDrag() {
		draggedId = null;
		dropTarget = null;
	}

	const shortDate = (date: Date) =>
		date.toLocaleDateString(undefined, {
			day: 'numeric',
			month: 'short',
			year: date.getFullYear() === new Date().getFullYear() ? undefined : 'numeric'
		});
</script>

{#snippet listed(conversation: Conversation, movable: boolean)}
	{@const updatedAt = new Date(conversation.updatedAt)}
	<li
		class="group relative"
		class:opacity-50={conversation.id === draggedId}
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
			{conversation.title}
			<span class="flex justify-end gap-1 text-xs text-zinc-500">
				{#if conversation.sharedBy}
					from
					<span
						class="min-w-0 flex-1 overflow-hidden [mask-image:linear-gradient(to_left,transparent,black_1.5rem)]"
						title={conversation.sharedBy}
					>
						{conversation.sharedBy}
					</span>
				{/if}
				<time datetime={updatedAt.toISOString()} title={updatedAt.toLocaleString()}>
					{shortDate(updatedAt)}
				</time>
			</span>
		</a>
		<div class="absolute inset-y-0 right-1 flex items-center">
			<ConfirmButton
				label="Delete {conversation.title}"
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
		{#if sharedWithYou.length > 0}
			<section aria-labelledby="shared-with-you">
				<h2 id="shared-with-you" class="px-3 pb-1 text-xs font-medium text-zinc-500">
					Shared with you
				</h2>
				<ul class="space-y-0.5">
					{#each sharedWithYou as conversation (conversation.id)}
						{@render listed(conversation, false)}
					{/each}
				</ul>
			</section>
		{/if}
		{#if yours.length > 0}
			<section aria-labelledby="your-conversations">
				<h2 id="your-conversations" class="px-3 pb-1 text-xs font-medium text-zinc-500">
					Your conversations
				</h2>
				<ul
					class="space-y-0.5"
					ondragleave={(event) => {
						if (!event.currentTarget.contains(event.relatedTarget as Node | null))
							dropTarget = null;
					}}
				>
					{#each yours as conversation (conversation.id)}
						{@render listed(conversation, true)}
					{/each}
				</ul>
			</section>
		{/if}
	</div>

	{#if conversations.syncProblem}
		<p class="px-3 text-xs text-zinc-500" role="status">{conversations.syncProblem}</p>
	{/if}

	<div class="border-t border-zinc-200 pt-2 dark:border-zinc-800">
		{@render account()}
	</div>
</nav>
