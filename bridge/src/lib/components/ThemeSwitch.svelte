<script lang="ts">
	import Icon from '#lib/components/Icon.svelte';
	import { switchTheme, theme } from '#lib/theme/theme.svelte.ts';

	const label = $derived(theme.current === 'dark' ? 'Light mode' : 'Dark mode');
</script>

<button
	type="button"
	aria-label={label}
	title={label}
	onclick={switchTheme}
	class="rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-900 dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
>
	<Icon name={theme.current === 'dark' ? 'sun' : 'moon'} class="size-5" />
</button>
