<script lang="ts">
	import { onMount } from 'svelte';
	import { asFailure } from '#lib/brook/client.ts';
	import ConfirmButton from '#lib/components/ConfirmButton.svelte';
	import Icon from '#lib/components/Icon.svelte';
	import { forgetPreferences } from '#lib/preferences.ts';

	const showDoneForMs = 3000;

	let forgotten = $state(false);
	const controller = new AbortController();
	onMount(() => () => controller.abort());

	$effect(() => {
		if (!forgotten) return;
		const timer = setTimeout(() => (forgotten = false), showDoneForMs);
		return () => clearTimeout(timer);
	});

	async function forget() {
		try {
			await forgetPreferences(controller.signal);
		} catch (error) {
			throw new Error(asFailure(error).message, { cause: error });
		}
		forgotten = true;
	}
</script>

<ConfirmButton
	label="Reset preferences"
	message="This clears how the agent has adapted answers to your style."
	confirmCaption="Reset"
	placement="above"
	onconfirm={forget}
	class="shrink-0 rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-200 hover:text-zinc-900 aria-expanded:bg-zinc-200 aria-expanded:text-zinc-900 dark:hover:bg-zinc-800 dark:hover:text-zinc-100 dark:aria-expanded:bg-zinc-800 dark:aria-expanded:text-zinc-100"
>
	<Icon name={forgotten ? 'check' : 'brainReset'} class="size-5" />
</ConfirmButton>
<span role="status" class="sr-only">{forgotten ? 'Preferences reset' : ''}</span>
