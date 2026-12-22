<script lang="ts">
	import { session, signIn } from '#lib/session/session.svelte.ts';

	let { label }: { label: string } = $props();
</script>

<button
	type="button"
	onclick={() => void signIn()}
	class="w-full rounded-3xl bg-gold/25 px-4 py-4 font-medium hover:bg-gold/35 dark:bg-send/50 dark:hover:bg-send/70"
>
	{label}
</button>
{#if session.problem}
	<p class="text-center text-sm text-amber-700 dark:text-amber-300" role="status">
		{session.problem}
	</p>
{/if}
<p class="text-center text-xs text-zinc-500">Access is by invitation.</p>
