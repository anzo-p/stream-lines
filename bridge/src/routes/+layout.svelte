<script lang="ts">
	import './layout.css';
	import favicon from '#lib/assets/favicon.svg';
	import ForgetPreferences from '#lib/components/ForgetPreferences.svelte';
	import Icon from '#lib/components/Icon.svelte';
	import Sidebar from '#lib/components/Sidebar.svelte';
	import ThemeSwitch from '#lib/components/ThemeSwitch.svelte';
	import { conversations } from '#lib/conversations/store.svelte.ts';
	import { withId, withoutInvisibleCharacters } from '#lib/helpers.ts';
	import { modeDetails, modes } from '#lib/modes.ts';
	import {
		isReplyFromSignIn,
		resumeSession,
		session,
		signOut
	} from '#lib/session/session.svelte.ts';
	import { showTheme } from '#lib/theme/theme.svelte.ts';
	import { goto, replaceState } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { onMount, untrack } from 'svelte';
	import type { LayoutProps } from './$types';

	let { children }: LayoutProps = $props();

	showTheme();

	const externalLinks = [
		{
			label: 'Source code on GitHub',
			href: 'https://github.com/anzo-p/stream-lines#stream-lines',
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

	onMount(() => {
		const query = new URLSearchParams(location.search);
		if (isReplyFromSignIn(query)) void replaceState(resolve('/'), {});
		// eslint-disable-next-line svelte/no-navigation-without-resolve -- startedFrom is a pathname of this page, so resolved already
		void resumeSession(query, (startedFrom) => goto(startedFrom, { replace: true }));
	});

	$effect(() => {
		if (session.signedIn) untrack(() => void conversations.sync());
	});

	const addressed = $derived(page.params.id ?? null);
	const addressedIsKnown = $derived(conversations.all.some(withId(addressed)));
	const brookMayKnowIt = $derived(
		(session.resuming || session.signedIn) && !conversations.firstSyncDone
	);

	$effect(() => {
		const id = addressedIsKnown ? addressed : null;
		untrack(() => conversations.open(id));
	});

	$effect(() => {
		const open = conversations.activeId;
		const keepAddress = brookMayKnowIt;
		untrack(() => {
			if (open === addressed) return;
			const addressPointsNowhere = addressed !== null && !addressedIsKnown;
			if (open === null && addressPointsNowhere && keepAddress) return;
			void goto(open ? resolve('/conversations/[id]', { id: open }) : resolve('/'), {
				replace: addressPointsNowhere,
				reset: false
			});
		});
	});
</script>

<svelte:head>
	<link rel="icon" href={favicon} />
	<title>{withoutInvisibleCharacters(conversations.active?.title ?? 'Bridge')}</title>
</svelte:head>

<div
	class={[
		'flex h-dvh bg-white text-zinc-900 dark:bg-zinc-900 dark:text-zinc-100',
		{ invisible: session.resuming }
	]}
>
	{#if session.signedIn}
		<aside
			class={[
				'fixed inset-y-0 left-0 z-20 w-70 -translate-x-full bg-zinc-50 transition-transform md:static md:translate-x-0 xl:w-sidebar dark:bg-zinc-950',
				{ 'translate-x-0': sidebarOpen }
			]}
		>
			<Sidebar onpick={() => (sidebarOpen = false)}>
				{#snippet account()}
					<!-- relative: the reset preferences box floats above this whole row. -->
					<div class="relative flex flex-wrap items-center gap-2 px-3 py-1 text-sm">
						<span class="min-w-0 flex-1 truncate text-zinc-500" title={session.email}>
							{session.email || 'Signed in'}
						</span>
						<ForgetPreferences />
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
							<Icon name="signOut" class="size-5" />
						</button>
					</div>
				{/snippet}
			</Sidebar>
		</aside>
	{/if}
	{#if sidebarOpen}
		<button
			type="button"
			aria-label="Close the conversations"
			onclick={() => (sidebarOpen = false)}
			class="fixed inset-0 z-10 bg-black/30 md:hidden"
		></button>
	{/if}

	<main class={['flex min-w-0 flex-1 flex-col', { 'beside-sidebar': session.signedIn }]}>
		<header class="flex items-center gap-3 px-4 py-3">
			{#if session.signedIn}
				<button
					type="button"
					aria-label="Open the conversations"
					onclick={() => (sidebarOpen = true)}
					class="rounded-lg p-1.5 hover:bg-zinc-100 md:hidden dark:hover:bg-zinc-800"
				>
					<Icon name="menu" class="size-5" />
				</button>
			{/if}

			{#if conversations.active}
				<span class="text-sm text-zinc-500">{modeDetails(conversations.mode).label}</span>
			{:else if page.route.id !== '/shared/[sharedAnswerId]'}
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
				<ThemeSwitch />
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

		{@render children()}
	</main>
</div>
