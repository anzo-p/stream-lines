<script lang="ts">
	import { conversations, type Conversation } from '#lib/conversations/store.svelte.ts';
	import { branchesOf, pathTo, type Message } from '#lib/conversations/message-tree.ts';
	import { withId, withoutInvisibleCharacters } from '#lib/helpers.ts';
	import MessageView from './MessageView.svelte';

	let { conversation }: { conversation: Conversation } = $props();
	const shownMessages = $derived(pathTo(conversation.messages, conversation.shownMessageId));
	let scroller: HTMLElement;
	let followStreamRendering = true;
	const nearBottomPx = 80;

	$effect(() => {
		const last = shownMessages.at(-1);
		void [shownMessages.length, last?.text, last?.progress.length];
		if (followStreamRendering) scroller.scrollTop = scroller.scrollHeight;
	});

	$effect(() => {
		void conversation.id;
		followStreamRendering = true;
	});

	function branchesAt(question: Message) {
		const branches = branchesOf(conversation.messages, question);
		return branches.length > 1
			? {
					shownBranchIndex: branches.findIndex(withId(question.id)),
					branchCount: branches.length
				}
			: null;
	}
</script>

<div
	bind:this={scroller}
	onscroll={() => {
		followStreamRendering =
			scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < nearBottomPx;
	}}
	class="flex-1 overflow-y-auto"
>
	<div class="thread-column space-y-8 px-4 py-8">
		{#if conversation.sharedBy}
			<p class="text-center text-sm text-zinc-500">
				Shared with you by {withoutInvisibleCharacters(conversation.sharedBy)}
			</p>
		{/if}
		{#each shownMessages as message, i (message.id)}
			{const question = $derived(message.role === 'user' ? message : shownMessages[i - 1])}
			<svelte:boundary>
				<MessageView
					{message}
					questionBranches={message.role === 'assistant' ? branchesAt(question) : null}
					answered={message.role === 'user' && shownMessages[i + 1]?.pending === false}
					busy={conversations.busy}
					onedit={(prompt: string) => void conversations.edit(question, prompt)}
					onretry={() => void conversations.retry(message)}
					onbranch={(branchIndex: number) => conversations.showBranch(question, branchIndex)}
					shareFromConversationId={message.role === 'assistant' &&
					conversation.mode === 'equity-research'
						? conversation.id
						: null}
				/>
				{#snippet failed()}
					<p class="text-sm text-zinc-500">This message can't be shown.</p>
				{/snippet}
			</svelte:boundary>
		{/each}
		{#if conversations.waiting}
			<p class="flex items-center gap-2 text-sm text-zinc-500" role="status">
				<span class="size-2 animate-pulse rounded-full bg-zinc-400"></span>
				Waiting for the answer
			</p>
		{/if}
	</div>
</div>
