<script lang="ts">
	import type { Snippet } from 'svelte';
	import { maxPromptChars } from '#lib/conversation.ts';

	type Props = {
		busy: boolean;
		placeholder: string;
		/** Returns false to keep the prompt in the box, unsent. */
		onsend: (prompt: string) => boolean;
		onstop: () => void;
		beforeSend?: Snippet;
	};

	let { busy, placeholder, onsend, onstop, beforeSend }: Props = $props();
	let prompt = $state('');
	let box: HTMLTextAreaElement;
	const maxHeightPx = 240;

	function fitHeight() {
		box.style.height = 'auto';
		box.style.height = `${Math.min(box.scrollHeight, maxHeightPx)}px`;
	}

	function submit() {
		const text = prompt.trim();
		if (!text || busy) return;
		if (!onsend(text)) return;
		prompt = '';
		requestAnimationFrame(fitHeight);
	}

	function onkeydown(event: KeyboardEvent) {
		if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
			event.preventDefault();
			submit();
		}
	}
</script>

<form
	class="flex items-end gap-2 rounded-3xl border border-zinc-300 bg-white p-2 pl-4 shadow-sm focus-within:border-zinc-400 dark:border-zinc-700 dark:bg-zinc-800 dark:focus-within:border-zinc-500"
	onsubmit={(event) => {
		event.preventDefault();
		submit();
	}}
>
	<textarea
		bind:this={box}
		bind:value={prompt}
		oninput={fitHeight}
		{onkeydown}
		{placeholder}
		rows="1"
		maxlength={maxPromptChars}
		aria-label="Prompt"
		class="max-h-60 flex-1 resize-none bg-transparent py-2 leading-6 outline-none placeholder:text-zinc-400"
	></textarea>
	{@render beforeSend?.()}
	{#if busy}
		<button
			type="button"
			onclick={onstop}
			aria-label="Stop"
			class="grid size-9 shrink-0 place-items-center rounded-full bg-zinc-900 text-white dark:bg-zinc-100 dark:text-zinc-900"
		>
			<span class="size-3 rounded-sm bg-current"></span>
		</button>
	{:else}
		<button
			type="submit"
			disabled={!prompt.trim()}
			aria-label="Send"
			class="grid size-9 shrink-0 place-items-center rounded-full bg-zinc-900 text-white disabled:opacity-30 dark:bg-zinc-100 dark:text-zinc-900"
		>
			<svg viewBox="0 0 24 24" class="size-5" fill="none" stroke="currentColor" stroke-width="2.2">
				<path d="M12 19V5M5 12l7-7 7 7" stroke-linecap="round" stroke-linejoin="round" />
			</svg>
		</button>
	{/if}
</form>
