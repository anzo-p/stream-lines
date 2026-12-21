<script lang="ts">
	import { equityResearchModels } from '#lib/conversation.ts';

	type Props = {
		equityResearchModel: string | undefined;
		onchoose: (equityResearchModel: string | undefined) => void;
	};

	let { equityResearchModel, onchoose }: Props = $props();
	let open = $state(false);
	let picker: HTMLDivElement;
	let toggle: HTMLButtonElement;

	const choices = [
		{ alias: undefined, label: `Default (${equityResearchModels.default})`, name: '' },
		...equityResearchModels.inUse.map(({ alias, name }) => ({ alias, label: alias, name }))
	];

	function choose(alias: string | undefined) {
		onchoose(alias);
		open = false;
		toggle.focus();
	}

	function closeOnClickOutside(event: MouseEvent) {
		if (open && !picker.contains(event.target as Node)) open = false;
	}

	function closeOnEscape(event: KeyboardEvent) {
		if (open && event.key === 'Escape') {
			open = false;
			toggle.focus();
		}
	}
</script>

<svelte:window onclick={closeOnClickOutside} onkeydown={closeOnEscape} />

<div bind:this={picker} class="relative shrink-0">
	<button
		bind:this={toggle}
		type="button"
		onclick={() => (open = !open)}
		aria-haspopup="menu"
		aria-expanded={open}
		aria-label="Model: {equityResearchModel ?? equityResearchModels.default}"
		class="group flex h-9 items-center gap-1 rounded-full px-3 text-sm text-zinc-500 hover:bg-zinc-100 hover:text-zinc-800 aria-expanded:bg-zinc-100 aria-expanded:text-zinc-800 dark:text-zinc-400 dark:hover:bg-zinc-700 dark:hover:text-zinc-100 dark:aria-expanded:bg-zinc-700 dark:aria-expanded:text-zinc-100"
	>
		{equityResearchModel ?? equityResearchModels.default}
		<svg
			viewBox="0 0 24 24"
			class="size-3.5 opacity-0 group-hover:opacity-100 group-aria-expanded:opacity-100"
			fill="none"
			stroke="currentColor"
			stroke-width="2.2"
		>
			<path d="M6 15l6-6 6 6" stroke-linecap="round" stroke-linejoin="round" />
		</svg>
	</button>

	{#if open}
		<ul
			role="menu"
			class="absolute right-0 bottom-full z-30 mb-2 w-64 rounded-2xl border border-zinc-200 bg-white p-1 shadow-lg dark:border-zinc-700 dark:bg-zinc-800"
		>
			{#each choices as choice (choice.label)}
				<li role="none">
					<button
						type="button"
						role="menuitemradio"
						aria-checked={choice.alias === equityResearchModel}
						onclick={() => choose(choice.alias)}
						class="flex w-full items-center gap-3 rounded-xl px-3 py-2 text-left text-sm hover:bg-zinc-100 dark:hover:bg-zinc-700"
					>
						<span class="flex-1">
							<span class="block">{choice.label}</span>
							{#if choice.name}
								<span class="block text-xs text-zinc-500 dark:text-zinc-400">{choice.name}</span>
							{/if}
						</span>
						{#if choice.alias === equityResearchModel}
							<svg
								viewBox="0 0 24 24"
								class="size-4"
								fill="none"
								stroke="currentColor"
								stroke-width="2.2"
							>
								<path d="M5 12l5 5 9-10" stroke-linecap="round" stroke-linejoin="round" />
							</svg>
						{/if}
					</button>
				</li>
			{/each}
		</ul>
	{/if}
</div>
