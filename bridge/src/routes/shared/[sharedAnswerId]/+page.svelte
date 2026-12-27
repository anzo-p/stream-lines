<script lang="ts">
	import { isFailure } from '#lib/brook/client.ts';
	import type { SharedAnswer } from '#lib/brook/shared-answers.ts';
	import MessageView from '#lib/components/MessageView.svelte';
	import SharedLink from '#lib/components/SharedLink.svelte';
	import SignIn from '#lib/components/SignIn.svelte';
	import { conversations } from '#lib/conversations/store.svelte.ts';
	import { sharedMessagesIn } from '#lib/conversations/wire.ts';
	import { isUuid, withId } from '#lib/helpers.ts';
	import { session } from '#lib/session/session.svelte.ts';
	import { failureCodes } from '#lib/protocol/settings.ts';
	import { openShared } from '#lib/sharing.ts';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { untrack } from 'svelte';

	type View =
		| { kind: 'opening' }
		| { kind: 'yours'; shared: SharedAnswer }
		| { kind: 'invalid' }
		| { kind: 'gone' }
		| { kind: 'failed' };

	let view = $state<View>({ kind: 'opening' });
	const sharedAnswerId = $derived(page.params.sharedAnswerId ?? '');

	$effect(() => {
		if (!session.signedIn || !conversations.firstSyncDone) return;
		const id = sharedAnswerId;
		const controller = new AbortController();
		untrack(() => void open(id, controller.signal));
		return () => controller.abort();
	});

	async function open(id: string, signal: AbortSignal) {
		if (!isUuid(id)) {
			view = { kind: 'invalid' };
			return;
		}
		view = { kind: 'opening' };
		const openCopy = () => goto(resolve('/conversations/[id]', { id }), { replace: true });
		if (conversations.all.some(withId(id))) return openCopy();
		try {
			const shared = await openShared(id, signal);
			if (shared.sharedByYou) {
				view = { kind: 'yours', shared };
				return;
			}
			conversations.receive(shared);
			await openCopy();
		} catch (error) {
			if (!signal.aborted) {
				view = { kind: isFailure(error, failureCodes.sharedAnswerNotFound) ? 'gone' : 'failed' };
			}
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
	{const messages = $derived(sharedMessagesIn(view.shared))}
	<div class="flex-1 overflow-y-auto">
		<div class="thread-column space-y-8 px-4 py-8">
			<p class="text-center text-sm text-zinc-500">
				You shared this answer. Others see it like this.
			</p>
			{#each messages as message (message.id)}
				<svelte:boundary>
					<MessageView {message} />
					{#snippet failed()}
						<p class="text-sm text-zinc-500">This message can't be shown.</p>
					{/snippet}
				</svelte:boundary>
			{/each}
			<div class="text-sm">
				<SharedLink shared={view.shared} />
			</div>
		</div>
	</div>
{:else}
	<p class="m-auto px-4 text-center text-sm text-zinc-500" role="status">
		{#if view.kind === 'opening'}
			Opening the shared answer…
		{:else if view.kind === 'invalid'}
			This link does not lead to a shared answer.
		{:else if view.kind === 'gone'}
			This answer is no longer shared.
		{:else}
			Could not open the shared answer. Try again later.
		{/if}
	</p>
{/if}
