<script lang="ts">
	import { leaveForFrontPage } from '#lib/notice.svelte.ts';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { untrack } from 'svelte';

	$effect(() => {
		if (page.status === 404) untrack(() => void leaveForFrontPage("That page can't be found."));
	});
</script>

{#if page.status !== 404}
	<p class="m-auto px-4 text-center text-sm text-zinc-500" role="status">
		Something went wrong. <a href={resolve('/')} class="underline">Go to the front page</a>
	</p>
{/if}
