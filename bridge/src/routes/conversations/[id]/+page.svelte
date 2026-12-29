<script lang="ts">
	import ModeComposer from '#lib/components/ModeComposer.svelte';
	import SignIn from '#lib/components/SignIn.svelte';
	import Thread from '#lib/components/Thread.svelte';
	import { conversations } from '#lib/conversations/store.svelte.ts';
	import { session } from '#lib/session/session.svelte.ts';
</script>

{#if conversations.active?.messages.length}
	<Thread conversation={conversations.active} />
	<div class="thread-column px-4 pb-4">
		<ModeComposer />
	</div>
{:else if !session.signedIn && !session.resuming}
	<div class="m-auto flex w-full max-w-md flex-col items-center gap-3 px-4 pb-[10vh]">
		<SignIn label="Sign in to see this conversation" />
	</div>
{:else}
	<p class="m-auto text-sm text-zinc-500" role="status">
		{conversations.syncProblem ? 'Could not load this conversation' : 'Loading…'}
	</p>
{/if}
