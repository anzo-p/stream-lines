<script lang="ts">
	import { onDestroy, type Snippet } from 'svelte';
	import type { QuestionSuggestions } from '#lib/brook/client.ts';
	import { isSuggestActionablePhrase, maxPromptChars } from '#lib/protocol/settings.ts';
	import Icon from './Icon.svelte';
	import QuestionHelperIcon from './QuestionHelperIcon.svelte';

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
	const helperReady = $derived(isSuggestActionablePhrase(prompt) && !busy);

	async function askForSuggestions() {
		const draft = prompt.trim();
		if (!isSuggestActionablePhrase(draft) || !onsuggest || suggesting) return;
		clearSuggestions();
		const controller = (suggesting = new AbortController());
		try {
			const suggested = await onsuggest(draft, controller.signal);
			// Stopped while the reply was already on its way
			if (!controller.signal.aborted) suggestions = suggested;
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

	/** Stops the suggestions, or hides them, and goes back to the draft. */
	function dismissSuggestions() {
		clearSuggestions();
		box.focus();
	}

	function dismissOnEscape(event: KeyboardEvent) {
		if (event.key !== 'Escape' || !(suggesting || suggestions || suggestionProblem)) return;
		event.preventDefault();
		dismissSuggestions();
	}

	function useSuggestion(question: string) {
		prompt = question;
		dismissSuggestions();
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
		dismissOnEscape(event);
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
		class="max-h-60 min-w-0 flex-1 resize-none bg-transparent py-2 leading-6 outline-none placeholder:text-zinc-400"
	></textarea>
	<!-- As tall as one line of the textarea, so the buttons stay centered on its last line -->
	<div class="flex h-10 shrink-0 items-center gap-2">
		{#if onsuggest}
			<button
				type="button"
				onclick={suggesting ? dismissSuggestions : askForSuggestions}
				onkeydown={dismissOnEscape}
				disabled={!helperReady && !suggesting}
				aria-busy={!!suggesting}
				aria-label={suggesting ? 'Stop suggesting' : 'Help improve my question'}
				title={suggesting
					? 'Stop suggesting'
					: isSuggestActionablePhrase(prompt)
						? 'Help improve my question'
						: 'Write a few more words, and I can help improve it'}
				class="grid size-9 shrink-0 place-items-center rounded-full text-zinc-500 transition-opacity"
				class:opacity-30={!helperReady && !suggesting}
			>
				<QuestionHelperIcon ready={helperReady} working={!!suggesting} />
			</button>
		{/if}
		{@render beforeSend?.()}
		{#if busy}
			<button
				type="button"
				onclick={onstop}
				aria-label="Stop"
				class="grid size-9 shrink-0 place-items-center rounded-full bg-send text-white"
			>
				<span class="size-3 rounded-sm bg-current"></span>
			</button>
		{:else}
			<button
				type="submit"
				disabled={!prompt.trim()}
				aria-label="Send"
				class="grid size-9 shrink-0 place-items-center rounded-full bg-send text-white disabled:opacity-30"
			>
				<Icon name="send" class="size-5" strokeWidth={2.2} />
			</button>
		{/if}
	</div>
</form>
{#if suggestions || suggestionProblem}
	<div class="mt-2 flex items-start gap-2 px-2">
		<div class="flex min-w-0 flex-1 flex-col items-start gap-1.5">
			{#each suggestions?.questions ?? [] as question (question)}
				<button
					type="button"
					onclick={() => useSuggestion(question)}
					onkeydown={dismissOnEscape}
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
		<button
			type="button"
			onclick={dismissSuggestions}
			onkeydown={dismissOnEscape}
			aria-label="Dismiss suggestions"
			title="Dismiss suggestions"
			class="shrink-0 rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-900 dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
		>
			<Icon name="close" />
		</button>
	</div>
{/if}
