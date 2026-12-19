<script lang="ts">
	import Composer from '#lib/components/Composer.svelte';
	import ModelPicker from '#lib/components/ModelPicker.svelte';
	import Sidebar from '#lib/components/Sidebar.svelte';
	import Thread from '#lib/components/Thread.svelte';
	import { chatModel } from '#lib/conversation.ts';
	import { conversations, type Mode } from '#lib/conversations.svelte.ts';
	import {
		isReplyFromSignIn,
		resumeSession,
		session,
		signIn,
		signOut
	} from '#lib/session.svelte.ts';
	import { pickStarters } from '#lib/starters.ts';
	import { goto, replaceState } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { onMount, untrack } from 'svelte';

	const conversationInAddress = 'c';

	const externalLinks = [
		{
			label: 'Source code on GitHub',
			href: 'https://github.com/anzo-p/stream-lines',
			viewBox: '0 0 16 16',
			icon: 'M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 0 .67.01 1.3.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 8-8Z'
		},
		{
			label: 'Site author on LinkedIn',
			href: 'https://www.linkedin.com/in/anssi-pitk%C3%A4nen/',
			viewBox: '0 0 24 24',
			icon: 'M20.447 20.452h-3.554v-5.569c0-1.328-.027-3.037-1.852-3.037-1.853 0-2.136 1.445-2.136 2.939v5.667H9.351V9h3.414v1.561h.046c.477-.9 1.637-1.85 3.37-1.85 3.601 0 4.267 2.37 4.267 5.455v6.286zM5.337 7.433c-1.144 0-2.063-.926-2.063-2.065 0-1.138.92-2.063 2.063-2.063 1.14 0 2.064.925 2.064 2.063 0 1.139-.925 2.065-2.064 2.065zm1.782 13.019H3.555V9h3.564v11.452zM22.225 0H1.771C.792 0 0 .774 0 1.729v20.542C0 23.227.792 24 1.771 24h20.451C23.2 24 24 23.227 24 22.271V1.729C24 .774 23.2 0 22.222 0h.003z'
		}
	];
	let sidebarOpen = $state(false);
	const mode = $derived(conversations.active?.mode ?? conversations.newMode);

	const modes: { value: Mode; label: string; placeholder: string; note: string }[] = [
		{
			value: 'market-data',
			label: 'Market research',
			placeholder: 'Ask about the market',
			note: 'Research on prices and fundamentals of top 200 companies of the S&P 500. AI can make mistakes, data can have errors.'
		},
		{
			value: 'chat',
			label: 'Bedrock chat',
			placeholder: 'Message',
			note: `Chats with ${chatModel.name} on AWS Bedrock. No market data. AI can make mistakes.`
		}
	];
	const modeDetails = $derived(modes.find((option) => option.value === mode) ?? modes[0]);
	let starters = $state(pickStarters());

	onMount(() => {
		const query = new URLSearchParams(location.search);
		if (isReplyFromSignIn(query)) void replaceState(resolve('/'), {});
		void resumeSession(query);
	});

	$effect(() => {
		const addressed = page.url.searchParams.get(conversationInAddress);
		untrack(() => conversations.open(addressed));
	});

	$effect(() => {
		const open = conversations.activeId;
		untrack(() => {
			const addressed = page.url.searchParams.get(conversationInAddress);
			if (open === addressed) return;
			const addressPointsNowhere =
				addressed !== null && !conversations.all.some(({ id }) => id === addressed);
			void goto(resolve(open ? `/?${conversationInAddress}=${open}` : '/'), {
				replace: addressPointsNowhere,
				reset: false
			});
		});
	});

	function send(prompt: string): boolean {
		if (!session.signedIn) {
			session.problem = 'Sign in to ask';
			return false;
		}
		void conversations.send(prompt);
		return true;
	}
</script>

<svelte:head>
	<title>{conversations.active?.title ?? 'Bridge'}</title>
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
							aria-label="Sign out"
							title="Sign out"
							onclick={() => {
								conversations.forgetAll();
								void signOut();
							}}
							class="shrink-0 rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-200 hover:text-zinc-900 dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
						>
							<svg
								viewBox="0 0 24 24"
								class="size-5"
								fill="none"
								stroke="currentColor"
								stroke-width="2"
								stroke-linecap="round"
								stroke-linejoin="round"
								aria-hidden="true"
							>
								<path d="M9 20H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h3M16 16l4-4-4-4M20 12H10" />
							</svg>
						</button>
					</div>
				{:else if !session.resuming}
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

			{#if conversations.active}
				<span class="text-sm text-zinc-500">
					{modes.find((option) => option.value === conversations.active?.mode)?.label}
				</span>
			{:else}
				<div class="flex rounded-full bg-zinc-100 p-0.5 text-sm dark:bg-zinc-800" role="radiogroup">
					{#each modes as option (option.value)}
						<button
							type="button"
							role="radio"
							aria-checked={conversations.newMode === option.value}
							onclick={() => (conversations.newMode = option.value)}
							class="rounded-full px-3 py-1 aria-checked:bg-white aria-checked:shadow-sm dark:aria-checked:bg-zinc-600"
						>
							{option.label}
						</button>
					{/each}
				</div>
			{/if}
			<div class="ml-auto flex items-center gap-3 text-sm">
				{#if !session.signedIn && !session.resuming}
					{#if session.problem}
						<span class="text-zinc-500" role="status">{session.problem}</span>
					{/if}
					{@render signInButton('')}
				{/if}
				{#each externalLinks as link (link.href)}
					<a
						href={link.href}
						target="_blank"
						rel="noopener noreferrer"
						aria-label={link.label}
						title={link.label}
						class="rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-900 dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
					>
						<svg viewBox={link.viewBox} class="size-5" fill="currentColor" aria-hidden="true">
							<path d={link.icon} />
						</svg>
					</a>
				{/each}
			</div>
		</header>

		{#if conversations.active}
			<Thread conversation={conversations.active} />
			<div class="mx-auto w-full max-w-3xl px-4 pb-4">
				<Composer
					busy={conversations.busy}
					placeholder={modeDetails.placeholder}
					onsend={send}
					onstop={() => conversations.stop()}
					beforeSend={mode === 'market-data' ? modelPicker : undefined}
				/>
				{@render modeNote()}
			</div>
		{:else}
			<div class="flex flex-1 flex-col items-center gap-6 overflow-y-auto px-4 pt-[22vh] pb-8">
				<h1 class="text-center text-3xl font-semibold tracking-tight">
					{mode === 'chat' ? 'What is on your mind?' : 'What would you like to know?'}
				</h1>
				<div class="w-full max-w-3xl">
					<Composer
						busy={conversations.busy}
						placeholder={modeDetails.placeholder}
						onsend={send}
						onstop={() => conversations.stop()}
						beforeSend={mode === 'market-data' ? modelPicker : undefined}
					/>
					{@render modeNote()}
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
	<ModelPicker
		tugModel={conversations.tugModel}
		onchoose={(tugModel: string | undefined) => conversations.chooseTugModel(tugModel)}
	/>
{/snippet}

{#snippet modeNote()}
	<p class="mt-2 text-center text-xs text-zinc-500">{modeDetails.note}</p>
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
