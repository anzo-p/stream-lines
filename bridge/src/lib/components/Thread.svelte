<script lang="ts">
	import type { Conversation } from '#lib/desk.svelte.ts';
	import MessageView from './MessageView.svelte';

	let { conversation }: { conversation: Conversation } = $props();
	let scroller: HTMLElement;
	// Follows the reply while it streams, unless you scrolled up to read.
	let following = true;
	const nearBottomPx = 80;

	$effect(() => {
		const last = conversation.messages.at(-1);
		void [conversation.messages.length, last?.text, last?.progress.length];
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
		{#each conversation.messages as message (message.id)}
			<MessageView {message} />
		{/each}
	</div>
</div>
