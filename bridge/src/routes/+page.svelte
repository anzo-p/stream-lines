<script lang="ts">
	import Composer from '#lib/components/Composer.svelte';
	import ModelPicker from '#lib/components/ModelPicker.svelte';
	import Sidebar from '#lib/components/Sidebar.svelte';
	import Thread from '#lib/components/Thread.svelte';
	import { desk, type Mode } from '#lib/desk.svelte.ts';
	import { refresh, resumeSession, session, signIn, signOut } from '#lib/session.svelte.ts';
	import { pickStarters } from '#lib/starters.ts';
	import { replaceState } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';

	let sidebarOpen = $state(false);
	const mode = $derived(desk.active?.mode ?? desk.newMode);

	const modes: { value: Mode; label: string }[] = [
		{ value: 'market-data', label: 'Market data' },
		{ value: 'chat', label: 'Chat' }
	];
	let starters = $state(pickStarters());

	onMount(() => {
		const replyFromSignIn = new URLSearchParams(location.search);
		if (replyFromSignIn.size > 0) void replaceState(resolve('/'), {});
		void resumeSession(replyFromSignIn);
	});

	function send(prompt: string): boolean {
		if (!session.signedIn) {
			session.problem = 'Sign in to ask';
			return false;
		}
		// send() reports its failures in the reply, and never rejects.
		void desk.send(prompt).then(async () => {
			if (desk.active?.messages.at(-1)?.failure?.code === 'unauthorized') await refresh();
		});
		return true;
	}
</script>

<svelte:head>
	<title>{desk.active?.title ?? 'Bridge'}</title>
</svelte:head>

<div class="flex h-dvh bg-white text-zinc-900 dark:bg-zinc-900 dark:text-zinc-100">
	<aside
		class="fixed inset-y-0 left-0 z-20 w-64 -translate-x-full bg-zinc-50 transition-transform md:static md:translate-x-0 dark:bg-zinc-950"
		class:translate-x-0={sidebarOpen}
	>
		<Sidebar onpick={() => (sidebarOpen = false)}>
			{#snippet account()}
				{#if session.signedIn}
					<div class="flex items-center gap-2 px-3 py-1 text-sm">
						<span class="min-w-0 flex-1 truncate text-zinc-500" title={session.email}>
							{session.email || 'Signed in'}
						</span>
						<button
							type="button"
							onclick={() => {
								desk.forgetAll();
								void signOut();
							}}
							class="shrink-0 rounded-lg px-2 py-1 text-zinc-500 hover:bg-zinc-200 dark:hover:bg-zinc-800"
						>
							Sign out
						</button>
					</div>
				{:else}
					{@render signInButton('w-full text-left')}
				{/if}
			{/snippet}
		</Sidebar>
	</aside>
	{#if sidebarOpen}
		<button
			type="button"
			aria-label="Close the conversations"
			onclick={() => (sidebarOpen = false)}
			class="fixed inset-0 z-10 bg-black/30 md:hidden"
		></button>
	{/if}

	<main class="flex min-w-0 flex-1 flex-col">
		<header class="flex items-center gap-3 px-4 py-3">
			<button
				type="button"
				aria-label="Open the conversations"
				onclick={() => (sidebarOpen = true)}
				class="rounded-lg p-1.5 hover:bg-zinc-100 md:hidden dark:hover:bg-zinc-800"
			>
				<svg viewBox="0 0 24 24" class="size-5" fill="none" stroke="currentColor" stroke-width="2">
					<path d="M4 7h16M4 12h16M4 17h16" stroke-linecap="round" />
				</svg>
			</button>

			{#if desk.active}
				<span class="text-sm text-zinc-500">
					{modes.find((option) => option.value === desk.active?.mode)?.label}
				</span>
			{:else}
				<div class="flex rounded-full bg-zinc-100 p-0.5 text-sm dark:bg-zinc-800" role="radiogroup">
					{#each modes as option (option.value)}
						<button
							type="button"
							role="radio"
							aria-checked={desk.newMode === option.value}
							onclick={() => (desk.newMode = option.value)}
							class="rounded-full px-3 py-1 aria-checked:bg-white aria-checked:shadow-sm dark:aria-checked:bg-zinc-600"
						>
							{option.label}
						</button>
					{/each}
				</div>
			{/if}
			{#if !session.signedIn}
				<div class="ml-auto flex items-center gap-3 text-sm">
					{#if session.problem}
						<span class="text-zinc-500" role="status">{session.problem}</span>
					{/if}
					{@render signInButton('')}
				</div>
			{/if}
		</header>

		{#if desk.active}
			<Thread conversation={desk.active} />
			<div class="mx-auto w-full max-w-3xl px-4 pb-4">
				<Composer
					busy={desk.busy}
					placeholder={mode === 'chat' ? 'Message' : 'Ask about the market'}
					onsend={send}
					onstop={() => desk.stop()}
					beforeSend={mode === 'market-data' ? modelPicker : undefined}
				/>
			</div>
		{:else}
			<div class="flex flex-1 flex-col items-center gap-6 overflow-y-auto px-4 pt-[22vh] pb-8">
				<h1 class="text-center text-3xl font-semibold tracking-tight">
					{mode === 'chat' ? 'What is on your mind?' : 'What would you like to know?'}
				</h1>
				<div class="w-full max-w-3xl">
					<Composer
						busy={desk.busy}
						placeholder={mode === 'chat' ? 'Message' : 'Ask about the market'}
						onsend={send}
						onstop={() => desk.stop()}
						beforeSend={mode === 'market-data' ? modelPicker : undefined}
					/>
				</div>
				{#if mode === 'market-data' && starters.length > 0}
					<div class="flex max-w-3xl flex-col items-center gap-2">
						<button
							type="button"
							onclick={() => (starters = pickStarters(starters))}
							aria-label="Other starters"
							title="Other starters"
							class="rounded-full p-2 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
						>
							<svg
								viewBox="0 0 24 24"
								class="size-4"
								fill="none"
								stroke="currentColor"
								stroke-width="2"
							>
								<path
									d="M20 12a8 8 0 1 1-2.34-5.66M20 4v4h-4"
									stroke-linecap="round"
									stroke-linejoin="round"
								/>
							</svg>
						</button>
						<ul class="flex flex-wrap justify-center gap-2">
							{#each starters as starter (starter)}
								<li>
									<button
										type="button"
										onclick={() => send(starter)}
										class="rounded-full border border-zinc-200 px-4 py-1.5 text-sm text-zinc-600 hover:bg-zinc-50 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800"
									>
										{starter}
									</button>
								</li>
							{/each}
						</ul>
					</div>
				{/if}
			</div>
		{/if}
	</main>
</div>

{#snippet modelPicker()}
	<ModelPicker model={desk.model} onchoose={(model: string) => desk.chooseModel(model)} />
{/snippet}

{#snippet signInButton(extraClasses: string)}
	<button
		type="button"
		onclick={() => void signIn()}
		class="rounded-lg bg-amber-100 px-3 py-2 text-sm text-amber-900 dark:bg-amber-900 dark:text-amber-100 {extraClasses}"
	>
		Sign in
	</button>
{/snippet}
