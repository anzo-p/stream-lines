<script lang="ts">
	import type { Snippet } from 'svelte';
	import { conversations } from '#lib/conversations.svelte.ts';
	import { resolve } from '$app/paths';

	let { onpick, account }: { onpick: () => void; account: Snippet } = $props();
	const newest = $derived([...conversations.all].sort((a, b) => b.updatedAt - a.updatedAt));
</script>

<nav class="flex h-full flex-col gap-2 p-3" aria-label="Conversations">
	<a
		href={resolve('/')}
		onclick={onpick}
		class="flex items-center gap-2 rounded-lg px-3 py-2 text-left text-sm font-medium hover:bg-zinc-200 dark:hover:bg-zinc-800"
	>
		<svg viewBox="0 0 24 24" class="size-4" fill="none" stroke="currentColor" stroke-width="2">
			<path d="M12 5v14M5 12h14" stroke-linecap="round" />
		</svg>
		New conversation
	</a>

	<ul class="flex-1 space-y-0.5 overflow-y-auto">
		{#each newest as conversation (conversation.id)}
			<li class="group relative">
				<a
					href={resolve('/conversations/[id]', { id: conversation.id })}
					onclick={onpick}
					aria-current={conversation.id === conversations.activeId ? 'page' : undefined}
					class="block w-full truncate rounded-lg px-3 py-2 pr-8 text-left text-sm hover:bg-zinc-200 aria-[current=page]:bg-zinc-200 dark:hover:bg-zinc-800 dark:aria-[current=page]:bg-zinc-800"
				>
					{conversation.title}
				</a>
				<button
					type="button"
					onclick={() => conversations.remove(conversation.id)}
					aria-label="Delete {conversation.title}"
					class="absolute top-1/2 right-1 hidden -translate-y-1/2 rounded p-1 text-zinc-500 group-hover:block hover:text-red-600 focus:block"
				>
					<svg
						viewBox="0 0 24 24"
						class="size-4"
						fill="none"
						stroke="currentColor"
						stroke-width="2"
					>
						<path d="M6 6l12 12M18 6L6 18" stroke-linecap="round" />
					</svg>
				</button>
			</li>
		{/each}
	</ul>

	{#if conversations.syncProblem}
		<p class="px-3 text-xs text-zinc-500" role="status">{conversations.syncProblem}</p>
	{/if}

	<div class="border-t border-zinc-200 pt-2 dark:border-zinc-800">
		{@render account()}
	</div>
</nav>
