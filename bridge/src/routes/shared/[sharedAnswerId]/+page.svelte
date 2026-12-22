<script lang="ts">
	import { BrookError } from '#lib/brook/client.ts';
	import MessageView from '#lib/components/MessageView.svelte';
	import SignIn from '#lib/components/SignIn.svelte';
	import type { Message } from '#lib/conversations/message-tree.ts';
	import { conversations } from '#lib/conversations/store.svelte.ts';
	import { messageIn } from '#lib/conversations/wire.ts';
	import { session } from '#lib/session/session.svelte.ts';
	import { copied, linkTo, openShared, stopSharing } from '#lib/sharing.ts';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { untrack } from 'svelte';

	type View =
		| { kind: 'opening' }
		| { kind: 'yours'; id: string; messages: Message[]; note: string }
		| { kind: 'stopped' }
		| { kind: 'gone' }
		| { kind: 'failed' };

	let view = $state<View>({ kind: 'opening' });
	const sharedAnswerId = $derived(page.params.sharedAnswerId ?? '');
	const textButton =
		'rounded-full px-3 py-1.5 hover:bg-zinc-100 disabled:opacity-30 dark:hover:bg-zinc-800';

	$effect(() => {
		if (!session.signedIn || !conversations.firstSyncDone) return;
		const id = sharedAnswerId;
		const controller = new AbortController();
		untrack(() => void open(id, controller.signal));
		return () => controller.abort();
	});

	async function open(id: string, signal: AbortSignal) {
		view = { kind: 'opening' };
		const openCopy = () => goto(resolve('/conversations/[id]', { id }), { replace: true });
		if (conversations.all.some((conversation) => conversation.id === id)) return openCopy();
		try {
			const shared = await openShared(id, signal);
			if (shared.sharedByYou) {
				const messages = [shared.question, shared.answer].map(messageIn);
				view = { kind: 'yours', id, messages, note: '' };
				return;
			}
			conversations.receive(shared);
			await openCopy();
		} catch (error) {
			if (signal.aborted) return;
			const gone = error instanceof BrookError && error.failure.code === 'shared_answer_not_found';
			view = { kind: gone ? 'gone' : 'failed' };
		}
	}

	async function copyLink(id: string) {
		const note = (await copied(linkTo(id))) ? 'Link copied' : 'Could not copy the link';
		if (view.kind === 'yours') view.note = note;
	}

	async function stop(id: string) {
		try {
			await stopSharing(id, new AbortController().signal);
			view = { kind: 'stopped' };
		} catch (error) {
			const note = error instanceof BrookError ? error.failure.message : 'Could not reach Brook';
			if (view.kind === 'yours') view.note = note;
		}
	}
</script>

{#if !session.signedIn}
	<div class="m-auto flex w-full max-w-md flex-col items-center gap-3 px-4 pb-[10vh]">
		<h1 class="mb-3 text-center text-3xl font-semibold tracking-tight">
			An answer was shared with you
		</h1>
		<SignIn label="Sign in to see it" />
	</div>
{:else if view.kind === 'yours'}
	{@const { id, messages, note } = view}
	<div class="flex-1 overflow-y-auto">
		<div class="mx-auto max-w-3xl space-y-8 px-4 py-8">
			<p class="text-center text-sm text-zinc-500">
				You shared this answer. Anyone signed in to Bridge with the link sees it like this, with
				your email.
			</p>
			{#each messages as message (message.id)}
				<MessageView {message} />
			{/each}
			<div class="flex flex-wrap items-center gap-1 text-sm">
				<button type="button" onclick={() => void copyLink(id)} class={textButton}>
					Copy link
				</button>
				<button type="button" onclick={() => void stop(id)} class={textButton}>
					Stop sharing
				</button>
				<p class="px-2 text-zinc-500" role="status">{note}</p>
			</div>
		</div>
	</div>
{:else}
	<p class="m-auto px-4 text-center text-sm text-zinc-500" role="status">
		{#if view.kind === 'opening'}
			Opening the shared answer…
		{:else if view.kind === 'stopped'}
			You stopped sharing this answer. The link no longer works.
		{:else if view.kind === 'gone'}
			This answer is no longer shared.
		{:else}
			Could not open the shared answer. Try again later.
		{/if}
	</p>
{/if}
