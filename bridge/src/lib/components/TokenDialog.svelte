<script lang="ts">
	import { useToken } from '#lib/session.svelte.ts';

	let { open = $bindable(false) }: { open: boolean } = $props();
	let dialog: HTMLDialogElement;
	let pasted = $state('');
	let problem = $state<string | null>(null);

	$effect(() => {
		if (open && !dialog.open) dialog.showModal();
		else if (!open && dialog.open) dialog.close();
	});

	function save(event: SubmitEvent) {
		event.preventDefault();
		problem = useToken(pasted);
		if (problem === null) {
			pasted = '';
			open = false;
		}
	}
</script>

<dialog
	bind:this={dialog}
	onclose={() => (open = false)}
	class="m-auto w-full max-w-lg rounded-2xl bg-white p-6 text-zinc-900 shadow-xl backdrop:bg-black/40 dark:bg-zinc-900 dark:text-zinc-100"
>
	<form onsubmit={save} class="space-y-4">
		<h2 class="text-lg font-semibold">Access token</h2>
		<p class="text-sm text-zinc-500">
			Paste a token from <code>brook/scripts/auth.py --domain …</code>. Bridge keeps it in memory
			only, until you close or reload the page.
		</p>
		<textarea
			bind:value={pasted}
			rows="4"
			spellcheck="false"
			autocomplete="off"
			aria-label="Access token"
			class="w-full rounded-lg border border-zinc-300 bg-transparent p-3 font-mono text-xs break-all outline-none focus:border-zinc-500 dark:border-zinc-700"
		></textarea>
		{#if problem}
			<p class="text-sm text-red-600" role="alert">{problem}</p>
		{/if}
		<div class="flex justify-end gap-2">
			<button
				type="button"
				onclick={() => (open = false)}
				class="rounded-lg px-4 py-2 text-sm hover:bg-zinc-100 dark:hover:bg-zinc-800"
			>
				Cancel
			</button>
			<button
				type="submit"
				class="rounded-lg bg-zinc-900 px-4 py-2 text-sm text-white dark:bg-zinc-100 dark:text-zinc-900"
			>
				Use token
			</button>
		</div>
	</form>
</dialog>
