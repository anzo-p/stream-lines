<script lang="ts">
	import { tick, type Snippet } from 'svelte';

	type Props = {
		label: string;
		class: string;
		children: Snippet;
		message: string;
		cancelCaption?: string;
		confirmCaption: string;
		placement: 'above' | 'below';
		onconfirm: () => void | Promise<void>;
	};

	let {
		label,
		class: buttonClass,
		children,
		message,
		cancelCaption = "Don't",
		confirmCaption,
		placement,
		onconfirm
	}: Props = $props();
	const id = $props.id();
	let open = $state(false);
	let confirming = $state(false);
	let failure = $state<string>();
	let control: HTMLDivElement;
	let toggle: HTMLButtonElement;
	let box = $state<HTMLDivElement>();
	let cancel = $state<HTMLButtonElement>();

	async function ask() {
		failure = undefined;
		open = true;
		await tick();
		box?.scrollIntoView({ block: 'nearest' });
		cancel?.focus();
	}

	function close() {
		if (confirming) return;
		open = false;
		toggle.focus();
	}

	async function confirm() {
		confirming = true;
		failure = undefined;
		try {
			await onconfirm();
			open = false;
			await tick();
			toggle.focus();
		} catch (error) {
			failure = error instanceof Error ? error.message : String(error);
		} finally {
			confirming = false;
		}
	}

	function closeOnClickOutside(event: MouseEvent) {
		if (open && !confirming && !control.contains(event.target as Node)) open = false;
	}

	function closeOnEscape(event: KeyboardEvent) {
		if (open && event.key === 'Escape') close();
	}
</script>

<svelte:window onclick={closeOnClickOutside} onkeydown={closeOnEscape} />

<div bind:this={control} class="contents">
	<button
		bind:this={toggle}
		type="button"
		aria-label={label}
		aria-expanded={open}
		aria-controls={id}
		disabled={confirming}
		onclick={() => (open ? close() : void ask())}
		class={buttonClass}
	>
		{@render children()}
	</button>

	{#if open}
		<div
			bind:this={box}
			{id}
			class={[
				'absolute right-0 z-30 w-52 rounded-lg border border-zinc-200 bg-white p-3 text-xs shadow-lg dark:border-zinc-700 dark:bg-zinc-900',
				placement === 'above' ? 'bottom-full mb-1' : 'top-full mt-1'
			]}
		>
			{#if failure}
				<p role="alert" class="text-red-700 dark:text-red-300">{failure}</p>
			{:else}
				<p class="text-zinc-600 dark:text-zinc-300">{message}</p>
			{/if}
			<div class="mt-2 flex justify-end gap-1">
				<button
					bind:this={cancel}
					type="button"
					disabled={confirming}
					onclick={close}
					class="rounded-full px-3 py-1 hover:bg-zinc-200 disabled:opacity-50 dark:hover:bg-zinc-800"
				>
					{cancelCaption}
				</button>
				<button
					type="button"
					disabled={confirming}
					onclick={() => void confirm()}
					class="rounded-full bg-attention px-3 py-1 text-white hover:bg-attention/85 disabled:opacity-50"
				>
					{failure ? 'Try again' : confirmCaption}
				</button>
			</div>
		</div>
	{/if}
</div>
