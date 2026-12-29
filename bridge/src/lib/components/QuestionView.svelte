<script lang="ts">
	import type { Message } from '#lib/conversations/message-tree.ts';
	import { withoutInvisibleCharacters } from '#lib/helpers.ts';
	import { maxPromptChars } from '#lib/protocol/settings.ts';
	import Icon from './Icon.svelte';
	import { iconButton } from './icon-button.ts';

	type Props = {
		question: Message;
		answered?: boolean;
		busy?: boolean;
		onedit?: (prompt: string) => void;
	};

	let { question, answered = false, busy = false, onedit }: Props = $props();
	let editing = $state(false);
	let draft = $state('');

	function sendEdit() {
		const text = draft.trim();
		if (!text || busy) return;
		editing = false;
		onedit?.(text);
	}

	function onEditKeydown(event: KeyboardEvent) {
		if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
			event.preventDefault();
			sendEdit();
		} else if (event.key === 'Escape') {
			editing = false;
		}
	}

	function focusAtEnd(box: HTMLTextAreaElement) {
		box.focus();
		box.setSelectionRange(box.value.length, box.value.length);
	}
</script>

{#if editing}
	<form
		class="ml-auto max-w-[85%] space-y-2"
		onsubmit={(event) => {
			event.preventDefault();
			sendEdit();
		}}
	>
		<textarea
			bind:value={draft}
			{@attach focusAtEnd}
			onkeydown={onEditKeydown}
			maxlength={maxPromptChars}
			aria-label="Edit the question"
			class="field-sizing-content max-h-60 min-h-12 w-full resize-none rounded-3xl bg-gold/25 px-5 py-2.5 text-answer leading-6 outline-none dark:bg-send/50"
		></textarea>
		<div class="flex justify-end gap-2 text-sm">
			<button
				type="button"
				onclick={() => (editing = false)}
				class="rounded-full px-3 py-1.5 hover:bg-zinc-100 dark:hover:bg-zinc-800"
			>
				Cancel
			</button>
			<button
				type="submit"
				disabled={!draft.trim() || busy}
				class="rounded-full bg-send px-3 py-1.5 text-white disabled:opacity-30"
			>
				Send
			</button>
		</div>
	</form>
{:else}
	<div class="group flex flex-col items-end gap-1">
		<p
			class="max-w-[85%] rounded-3xl bg-gold/32 px-5 py-2.5 text-answer leading-6 whitespace-pre-wrap dark:bg-send/50"
		>
			{withoutInvisibleCharacters(question.text)}
		</p>
		{#if onedit}
			<button
				type="button"
				aria-label="Edit"
				title="Edit"
				disabled={busy}
				onclick={() => {
					draft = question.text;
					editing = true;
				}}
				class={[
					iconButton,
					!answered && 'md:opacity-0 md:group-hover:opacity-100 md:focus-visible:opacity-100'
				]}
			>
				<Icon name="edit" />
			</button>
		{/if}
	</div>
{/if}
