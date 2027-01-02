<script lang="ts">
	import { isFailure } from '#lib/brook/client.ts';
	import type { SharedAnswer } from '#lib/brook/shared-answers.ts';
	import Confirmation from '#lib/components/Confirmation.svelte';
	import AnswerView from '#lib/components/AnswerView.svelte';
	import QuestionView from '#lib/components/QuestionView.svelte';
	import SharedLink from '#lib/components/SharedLink.svelte';
	import SignIn from '#lib/components/SignIn.svelte';
	import { conversations } from '#lib/conversations/store.svelte.ts';
	import { sharedMessagesIn } from '#lib/conversations/wire.ts';
	import { guidanceOf } from '#lib/guidance.ts';
	import { isUuid, withId, withoutInvisibleCharacters } from '#lib/helpers.ts';
	import { session } from '#lib/session/session.svelte.ts';
	import { failureCodes } from '#lib/protocol/settings.ts';
	import { keepShared, openShared } from '#lib/conversations/sharing.ts';
	import { leaveForFrontPage } from '#lib/notice.svelte.ts';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { untrack } from 'svelte';

	type View =
		| { kind: 'opening' }
		| { kind: 'yours'; shared: SharedAnswer }
		| { kind: 'offered'; shared: SharedAnswer; untilLeft: AbortSignal }
		| { kind: 'failed' };

	const leaveForLinkNotFound = () =>
		leaveForFrontPage(
			"That shared link can't be found. The person who shared it may have stopped sharing it."
		);

	let view = $state<View>({ kind: 'opening' });
	let keeping = $state(false);
	let keepFailure = $state<string>();
	const sharedAnswerId = $derived(page.params.sharedAnswerId ?? '');

	$effect(() => {
		const id = sharedAnswerId;
		if (!isUuid(id)) {
			untrack(() => void leaveForLinkNotFound());
			return;
		}
		if (!session.signedIn || !conversations.firstSyncDone) return;
		const controller = new AbortController();
		untrack(() => void open(id, controller.signal));
		return () => controller.abort();
	});

	const openCopy = (id: string) => goto(resolve('/conversations/[id]', { id }), { replace: true });

	async function open(id: string, signal: AbortSignal) {
		view = { kind: 'opening' };
		keepFailure = undefined;
		if (conversations.all.some(withId(id))) return openCopy(id);
		try {
			const shared = await openShared(id, signal);
			view = shared.sharedByYou
				? { kind: 'yours', shared }
				: { kind: 'offered', shared, untilLeft: signal };
		} catch (error) {
			if (signal.aborted) return;
			if (isGone(error)) void leaveForLinkNotFound();
			else view = { kind: 'failed' };
		}
	}

	async function keep() {
		if (view.kind !== 'offered') return;
		const { shared, untilLeft } = view;
		keeping = true;
		keepFailure = undefined;
		try {
			conversations.addSaved(await keepShared(shared.id, untilLeft));
			await openCopy(shared.id);
		} catch (error) {
			if (untilLeft.aborted) return;
			if (isGone(error)) void leaveForLinkNotFound();
			else keepFailure = 'Could not keep this answer.';
		} finally {
			keeping = false;
		}
	}

	const isGone = (error: unknown) => isFailure(error, failureCodes.sharedAnswerNotFound);
</script>

{#if !session.signedIn}
	<div class="m-auto flex w-full max-w-md flex-col items-center gap-3 px-4 pb-[10vh]">
		<h1 class="mb-3 text-center text-3xl font-semibold tracking-tight">
			An answer was shared with you
		</h1>
		<SignIn label="Sign in to see it" />
	</div>
{:else if view.kind === 'yours' || view.kind === 'offered'}
	{const messages = $derived(sharedMessagesIn(view.shared))}
	<div class="flex-1 overflow-y-auto">
		<div class="thread-column space-y-8 px-4 py-8">
			<p class="text-center text-sm text-zinc-500">
				{#if view.kind === 'yours'}
					You shared this answer. Others see it like this.
				{:else}
					Shared with you by {withoutInvisibleCharacters(view.shared.sharedBy)}
				{/if}
			</p>
			{#each messages as message (message.id)}
				<svelte:boundary>
					{#if message.role === 'user'}
						<QuestionView question={message} />
					{:else}
						<AnswerView
							answer={message}
							guidance={view.shared.mode === 'equity-research' ? guidanceOf(message) : null}
						/>
					{/if}
					{#snippet failed()}
						<p class="text-sm text-zinc-500">This message can't be shown.</p>
					{/snippet}
				</svelte:boundary>
			{/each}
			{#if view.kind === 'yours'}
				<div class="text-sm">
					<SharedLink shared={view.shared} />
				</div>
			{/if}
		</div>
	</div>
	{#if view.kind === 'offered'}
		<div class="thread-column px-4 pb-4">
			<div
				class="rounded-lg border border-zinc-200 bg-white p-3 text-sm shadow-sm dark:border-zinc-700 dark:bg-zinc-900"
			>
				<Confirmation
					message="This is a preview of a conversation shared with you. When you later continue the conversation, it becomes your own."
					failure={keepFailure}
					cancelCaption="Ignore it"
					confirmCaption="Save it"
					confirmColor="send"
					confirming={keeping}
					oncancel={() => void goto(resolve('/'))}
					onconfirm={() => void keep()}
				/>
			</div>
		</div>
	{/if}
{:else}
	<p class="m-auto px-4 text-center text-sm text-zinc-500" role="status">
		{#if view.kind === 'opening'}
			Opening the shared answer…
		{:else}
			Could not open the shared answer. Try again later.
		{/if}
	</p>
{/if}
