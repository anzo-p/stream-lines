<script lang="ts">
	import type { Snippet } from 'svelte';
	import { conversations, type Conversation } from '#lib/conversations/store.svelte.ts';
	import ConfirmButton from './ConfirmButton.svelte';
	import Icon from './Icon.svelte';
	import { resolve } from '$app/paths';

	let { onpick, account }: { onpick: () => void; account: Snippet } = $props();
	const newest = $derived([...conversations.all].sort((a, b) => b.updatedAt - a.updatedAt));
	const sharedWithYou = $derived(newest.filter(({ sharedBy }) => sharedBy));
	const yours = $derived(newest.filter(({ sharedBy }) => !sharedBy));
</script>

{#snippet listed(conversation: Conversation)}
	<li class="group relative">
		<a
			href={resolve('/conversations/[id]', { id: conversation.id })}
			onclick={onpick}
			aria-current={conversation.id === conversations.activeId ? 'page' : undefined}
			class="block w-full truncate rounded-lg px-3 py-2 pr-8 text-left text-sm group-hover:bg-zinc-200 aria-[current=page]:bg-zinc-200 aria-[current=page]:shadow-[inset_3px_0_0_var(--color-gold)] dark:group-hover:bg-zinc-800 dark:aria-[current=page]:bg-zinc-800"
		>
			{conversation.title}
			{#if conversation.sharedBy}
				<span class="block truncate text-xs text-zinc-500">from {conversation.sharedBy}</span>
			{/if}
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

	<div class="flex-1 space-y-4 overflow-y-auto">
		{#if sharedWithYou.length > 0}
			<section aria-labelledby="shared-with-you">
				<h2 id="shared-with-you" class="px-3 pb-1 text-xs font-medium text-zinc-500">
					Shared with you
				</h2>
				<ul class="space-y-0.5">
					{#each sharedWithYou as conversation (conversation.id)}
						{@render listed(conversation)}
					{/each}
				</ul>
			</section>
		{/if}
		<ul class="space-y-0.5">
			{#each yours as conversation (conversation.id)}
				{@render listed(conversation)}
			{/each}
		</ul>
	</div>

	{#if conversations.syncProblem}
		<p class="px-3 text-xs text-zinc-500" role="status">{conversations.syncProblem}</p>
	{/if}

	<div class="border-t border-zinc-200 pt-2 dark:border-zinc-800">
		{@render account()}
	</div>
</nav>
