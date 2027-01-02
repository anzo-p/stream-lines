<script lang="ts" module>
	const paths = {
		brainReset:
			'M6.85 2.36a2.04 2.04 0 0 0-3.94 .68A2.38 2.38 0 0 0 1.75 7.12a2.38 2.38 0 0 0 1.16 4.08A2.04 2.04 0 0 0 6.85 11.88ZM6.85 2.36a2.04 2.04 0 0 1 3.94 .68A2.38 2.38 0 0 1 11.95 7.12a2.38 2.38 0 0 1-1.16 4.08A2.04 2.04 0 0 1 6.85 11.88M2.91 3.04a2.04 2.04 0 0 0 .88 1.7M10.79 3.04a2.04 2.04 0 0 1-.88 1.7M14 18a4 4 0 1 0 1.17-2.83M14 14v2h2',
		check: 'M5 12l5 5 9-10',
		chevronUp: 'M6 15l6-6 6 6',
		close: 'M6 6l12 12M18 6L6 18',
		compass:
			'M2 12a10 10 0 1 0 20 0a10 10 0 1 0-20 0M16.24 7.76l-1.8 5.41a2 2 0 0 1-1.27 1.27L7.76 16.24l1.8-5.41a2 2 0 0 1 1.27-1.27Z',
		edit: 'M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16v4ZM13.5 6.5l4 4',
		menu: 'M4 7h16M4 12h16M4 17h16',
		moon: 'M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5Z',
		next: 'm9 18 6-6-6-6',
		plus: 'M12 5v14M5 12h14',
		previous: 'm15 18-6-6 6-6',
		refresh: 'M20 12a8 8 0 1 1-2.34-5.66M20 4v4h-4',
		retry: 'M20 12a8 8 0 1 1-8-8c2.2 0 4.3.9 5.9 2.4L20 8.5M20 4v4.5h-4.5',
		route:
			'M3 19a3 3 0 1 0 6 0a3 3 0 1 0-6 0M9 19h8.5a3.5 3.5 0 0 0 0-7h-11a3.5 3.5 0 0 1 0-7H15M15 5a3 3 0 1 0 6 0a3 3 0 1 0-6 0',
		send: 'M12 19V5M5 12l7-7 7 7',
		share: 'M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M16 6l-4-4-4 4M12 2v13',
		signOut: 'M9 20H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h3M16 16l4-4-4-4M20 12H10',
		sun: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41'
	};
</script>

<script lang="ts">
	type Props = { name: keyof typeof paths; class?: string; strokeWidth?: number };

	let { name, class: className = 'size-4', strokeWidth = 2 }: Props = $props();
</script>

<svg
	viewBox="0 0 24 24"
	class={className}
	fill="none"
	stroke="currentColor"
	stroke-width={strokeWidth}
	stroke-linecap="round"
	stroke-linejoin="round"
	aria-hidden="true"
>
	<path d={paths[name]} />
</svg>
