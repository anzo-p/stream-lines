<script lang="ts">
	import ModeComposer from '#lib/components/ModeComposer.svelte';
	import Thread from '#lib/components/Thread.svelte';
	import { conversations } from '#lib/conversations/store.svelte.ts';
</script>

{#if conversations.active?.messages.length}
	<Thread conversation={conversations.active} />
	<div class="mx-auto w-full max-w-3xl px-4 pb-4">
		<ModeComposer />
	</div>
{:else}
	<p class="m-auto text-sm text-zinc-500" role="status">
		{conversations.syncProblem ? 'Could not load this conversation' : 'Loading…'}
	</p>
{/if}
