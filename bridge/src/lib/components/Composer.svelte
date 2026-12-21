<script lang="ts">
	import { onDestroy, type Snippet } from 'svelte';
	import type { QuestionSuggestions } from '#lib/brook/client.ts';
	import { maxPromptChars } from '#lib/conversation.ts';

	type Props = {
		busy: boolean;
		placeholder: string;
		onsend: (prompt: string) => boolean;
		onstop: () => void;
		beforeSend?: Snippet;
		onsuggest?: (draft: string, signal: AbortSignal) => Promise<QuestionSuggestions>;
	};

	let { busy, placeholder, onsend, onstop, beforeSend, onsuggest }: Props = $props();
	let prompt = $state('');
	let box: HTMLTextAreaElement;
	const maxHeightPx = 240;

	let suggestions = $state<QuestionSuggestions>();
	let suggestionProblem = $state('');
	let suggesting: AbortController | undefined = $state();

	async function askForSuggestions() {
		const draft = prompt.trim();
		if (!draft || !onsuggest || suggesting) return;
		clearSuggestions();
		const controller = (suggesting = new AbortController());
		try {
			suggestions = await onsuggest(draft, controller.signal);
		} catch {
			if (!controller.signal.aborted) suggestionProblem = "Couldn't suggest questions. Try again.";
		} finally {
			if (suggesting === controller) suggesting = undefined;
		}
	}

	function clearSuggestions() {
		suggesting?.abort();
		suggesting = undefined;
		suggestions = undefined;
		suggestionProblem = '';
	}

	function useSuggestion(question: string) {
		prompt = question;
		box.focus();
		requestAnimationFrame(fitHeight);
	}

	onDestroy(clearSuggestions);

	function fitHeight() {
		box.style.height = 'auto';
		box.style.height = `${Math.min(box.scrollHeight, maxHeightPx)}px`;
	}

	function submit() {
		const text = prompt.trim();
		if (!text || busy) return;
		if (!onsend(text)) {
			// couldn't send it? keep the prompt in the box
			return;
		}
		prompt = '';
		clearSuggestions();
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
	{#if onsuggest}
		<button
			type="button"
			onclick={askForSuggestions}
			disabled={!prompt.trim() || busy || !!suggesting}
			aria-label="Suggest better questions"
			title="Suggest better questions"
			class="grid size-9 shrink-0 place-items-center rounded-full text-zinc-500 hover:bg-zinc-100 hover:text-amber-600 disabled:opacity-30 disabled:hover:bg-transparent disabled:hover:text-zinc-500 dark:hover:bg-zinc-700"
		>
			<svg
				viewBox="0 0 24 24"
				class="size-5"
				class:animate-pulse={suggesting}
				fill="none"
				stroke="currentColor"
				stroke-width="1.8"
				stroke-linejoin="round"
			>
				<path d="M10 3l1.9 5.1L17 10l-5.1 1.9L10 17l-1.9-5.1L3 10l5.1-1.9z" />
				<path d="M18 14l.9 2.1L21 17l-2.1.9L18 20l-.9-2.1L15 17l2.1-.9z" />
			</svg>
		</button>
	{/if}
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
{#if suggestions || suggestionProblem}
	<div class="mt-2 flex flex-col items-start gap-1.5 px-2">
		{#each suggestions?.questions ?? [] as question (question)}
			<button
				type="button"
				onclick={() => useSuggestion(question)}
				class="rounded-2xl border border-zinc-200 px-3 py-1.5 text-left text-sm text-zinc-700 hover:bg-zinc-50 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800"
			>
				{question}
			</button>
		{/each}
		{#if suggestions?.note}
			<p class="text-xs text-zinc-500">{suggestions.note}</p>
		{/if}
		{#if suggestionProblem}
			<p class="text-xs text-red-600 dark:text-red-400">{suggestionProblem}</p>
		{/if}
	</div>
{/if}
