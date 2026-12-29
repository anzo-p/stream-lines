<script lang="ts">
	import { notice } from '#lib/notice.svelte.ts';
	import { onDestroy } from 'svelte';
	import Icon from './Icon.svelte';
	import { iconButton } from './icon-button.ts';

	// Told once: the notice ends when the user leaves the front page.
	onDestroy(() => (notice.text = ''));
</script>

{#if notice.text}
	<div class="thread-column px-4 pt-4">
		<div
			role="status"
			class="flex items-start gap-2 rounded-lg border border-notice/45 bg-notice/15 py-1.5 pr-1.5 pl-4 text-sm text-zinc-800 dark:text-zinc-100"
		>
			<p class="flex-1 py-1.5">{notice.text}</p>
			<button
				type="button"
				aria-label="Close"
				title="Close"
				onclick={() => (notice.text = '')}
				class={iconButton}
			>
				<Icon name="close" />
			</button>
		</div>
	</div>
{/if}
