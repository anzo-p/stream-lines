<script lang="ts">
	import ModeComposer from '#lib/components/ModeComposer.svelte';
	import Thread from '#lib/components/Thread.svelte';
	import { conversations } from '#lib/conversations.svelte.ts';
</script>

{#if conversations.active}
	<Thread conversation={conversations.active} />
	<div class="mx-auto w-full max-w-3xl px-4 pb-4">
		<ModeComposer />
	</div>
{/if}
