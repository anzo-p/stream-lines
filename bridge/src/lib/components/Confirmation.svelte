<script lang="ts">
	type Props = {
		message: string;
		failure?: string;
		cancelCaption?: string;
		confirmCaption: string;
		confirmColor?: 'attention' | 'send';
		confirming: boolean;
		oncancel: () => void;
		onconfirm: () => void;
		cancelButton?: HTMLButtonElement;
	};

	let {
		message,
		failure,
		cancelCaption = "Don't",
		confirmCaption,
		confirmColor = 'attention',
		confirming,
		oncancel,
		onconfirm,
		cancelButton = $bindable()
	}: Props = $props();
</script>

{#if failure}
	<p role="alert" class="text-red-700 dark:text-red-300">{failure}</p>
{:else}
	<p class="text-zinc-600 dark:text-zinc-300">{message}</p>
{/if}
<div class="mt-2 flex justify-end gap-1">
	<button
		bind:this={cancelButton}
		type="button"
		disabled={confirming}
		onclick={oncancel}
		class="rounded-full px-3 py-1 hover:bg-zinc-200 disabled:opacity-50 dark:hover:bg-zinc-800"
	>
		{cancelCaption}
	</button>
	<button
		type="button"
		disabled={confirming}
		onclick={onconfirm}
		class={[
			'rounded-full px-3 py-1 text-white disabled:opacity-50',
			confirmColor === 'send' ? 'bg-send hover:bg-send/85' : 'bg-attention hover:bg-attention/85'
		]}
	>
		{failure ? 'Try again' : confirmCaption}
	</button>
</div>
