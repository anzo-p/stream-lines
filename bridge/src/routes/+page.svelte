<script lang="ts">
	import Composer from '#lib/components/Composer.svelte';
	import Sidebar from '#lib/components/Sidebar.svelte';
	import Thread from '#lib/components/Thread.svelte';
	import TokenDialog from '#lib/components/TokenDialog.svelte';
	import { tugModels } from '#lib/conversation.ts';
	import { desk, type Mode } from '#lib/desk.svelte.ts';
	import { session } from '#lib/session.svelte.ts';

	let askingForToken = $state(false);
	let sidebarOpen = $state(false);
	let now = $state(Date.now());
	const minutesLeft = $derived(Math.max(0, Math.floor((session.expiresAt - now) / 60_000)));
	const hasToken = $derived(session.token !== '' && session.expiresAt > now);
	const mode = $derived(desk.active?.mode ?? desk.newMode);

	const modes: { value: Mode; label: string }[] = [
		{ value: 'market-data', label: 'Market data' },
		{ value: 'chat', label: 'Chat' }
	];
	const examples = [
		'Which companies drove the index this month?',
		'How did the semiconductor stocks do this week?',
		'Which sectors fell the most in the last downturn?'
	];

	$effect(() => {
		const timer = setInterval(() => (now = Date.now()), 30_000);
		return () => clearInterval(timer);
	});

	function send(prompt: string): boolean {
		now = Date.now();
		if (!hasToken) {
			askingForToken = true;
			return false;
		}
		// send() reports its failures in the reply, and never rejects.
		void desk.send(prompt).then(() => {
			if (desk.active?.messages.at(-1)?.failure?.code === 'unauthorized') askingForToken = true;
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
		<Sidebar onpick={() => (sidebarOpen = false)} />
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
					{modes.find((option) => option.value === desk.active?.mode)?.label}{desk.active.model
						? ` · ${desk.active.model}`
						: ''}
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
				{#if desk.newMode === 'market-data'}
					<select
						bind:value={desk.newModel}
						aria-label="Tug's model"
						class="rounded-lg bg-transparent px-2 py-1 text-sm text-zinc-600 dark:text-zinc-300"
					>
						<option value="">Default ({tugModels.default})</option>
						{#each tugModels.aliases as model (model)}
							<option value={model}>{model}</option>
						{/each}
					</select>
				{/if}
			{/if}

			<button
				type="button"
				onclick={() => (askingForToken = true)}
				class="ml-auto rounded-full px-3 py-1 text-sm {hasToken
					? 'text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800'
					: 'bg-amber-100 text-amber-900 dark:bg-amber-900 dark:text-amber-100'}"
			>
				{hasToken ? `Token · ${minutesLeft} min` : 'Add token'}
			</button>
		</header>

		{#if desk.active}
			<Thread conversation={desk.active} />
			<div class="mx-auto w-full max-w-3xl px-4 pb-4">
				<Composer
					busy={desk.busy}
					placeholder={mode === 'chat' ? 'Message' : 'Ask about the market'}
					onsend={send}
					onstop={() => desk.stop()}
				/>
			</div>
		{:else}
			<div class="flex flex-1 flex-col items-center justify-center gap-6 px-4 pb-24">
				<h1 class="text-center text-3xl font-semibold tracking-tight">
					{mode === 'chat' ? 'What is on your mind?' : 'What would you like to know?'}
				</h1>
				<div class="w-full max-w-3xl">
					<Composer
						busy={desk.busy}
						placeholder={mode === 'chat' ? 'Message' : 'Ask about the market'}
						onsend={send}
						onstop={() => desk.stop()}
					/>
				</div>
				{#if mode === 'market-data'}
					<ul class="flex max-w-3xl flex-wrap justify-center gap-2">
						{#each examples as example (example)}
							<li>
								<button
									type="button"
									onclick={() => send(example)}
									class="rounded-full border border-zinc-200 px-4 py-1.5 text-sm text-zinc-600 hover:bg-zinc-50 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800"
								>
									{example}
								</button>
							</li>
						{/each}
					</ul>
				{/if}
			</div>
		{/if}
	</main>
</div>

<TokenDialog bind:open={askingForToken} />
