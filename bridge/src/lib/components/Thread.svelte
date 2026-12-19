<script lang="ts">
	import { branchesAt, conversations, type Conversation } from '#lib/conversations.svelte.ts';
	import MessageView from './MessageView.svelte';

	let { conversation }: { conversation: Conversation } = $props();
	let scroller: HTMLElement;
	// Follows the reply while it streams, unless you scrolled up to read.
	let following = true;
	const nearBottomPx = 80;

	$effect(() => {
		const last = conversation.shownMessages.at(-1);
		void [conversation.shownMessages.length, last?.text, last?.progress.length];
		if (following) scroller.scrollTop = scroller.scrollHeight;
	});

	$effect(() => {
		void conversation.id;
		following = true;
	});
</script>

<div
	bind:this={scroller}
	onscroll={() => {
		following = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < nearBottomPx;
	}}
	class="flex-1 overflow-y-auto"
>
	<div class="mx-auto max-w-3xl space-y-8 px-4 py-8">
		{#each conversation.shownMessages as message, i (message.id)}
			<MessageView
				{message}
				questionBranches={message.role === 'assistant' ? branchesAt(conversation, i - 1) : null}
				busy={conversations.busy}
				onedit={(prompt: string) => void conversations.edit(i, prompt)}
				onretry={() => void conversations.retry(i)}
				onbranch={(branchIndex: number) => conversations.showBranch(i - 1, branchIndex)}
			/>
		{/each}
	</div>
</div>
