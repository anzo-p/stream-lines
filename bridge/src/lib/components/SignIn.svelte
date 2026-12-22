<script lang="ts">
	import { session, signIn } from '#lib/session/session.svelte.ts';

	let { label }: { label: string } = $props();
</script>

<button
	type="button"
	onclick={() => void signIn()}
	class="w-full rounded-3xl bg-amber-100 px-4 py-4 font-medium text-amber-900 hover:bg-amber-200 dark:bg-amber-900 dark:text-amber-100 dark:hover:bg-amber-800"
>
	{label}
</button>
{#if session.problem}
	<p class="text-center text-sm text-amber-700 dark:text-amber-300" role="status">
		{session.problem}
	</p>
{/if}
<p class="text-center text-xs text-zinc-500">Access is by invitation.</p>
