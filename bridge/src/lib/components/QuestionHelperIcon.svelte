<script lang="ts">
	import { prefersReducedMotion } from 'svelte/motion';

	type Props = {
		ready: boolean;
		working: boolean;
		pulseEveryMs?: number;
		sweepMs?: number;
	};

	let { ready, working, pulseEveryMs = 5000, sweepMs = 1400 }: Props = $props();

	const id = $props.id();
	const gold = '#e5b80b';
	const dollarGreen = '#2f9a3c';
	// From where the band rests left of the icon to where it rests right of it, both out of sight.
	const sweepLength = 50;

	let breathing: HTMLSpanElement;
	let icon: SVGSVGElement;
	let band: SVGRectElement;
	let shine: Animation[] = [];

	const glow = (strength: number) => ({
		filter: `drop-shadow(0 0 ${4 * strength}px rgb(229 184 11 / ${0.9 * strength}))`
	});

	/** The band's sweep and the glow, at once and then again every pulseEveryMs. */
	function startShine() {
		const share = Math.min(sweepMs / pulseEveryMs, 1);
		const [sweep] = shine;
		const progress = sweep?.effect?.getComputedTiming().progress;
		if (sweep?.playState === 'running' && progress != null && progress < share) {
			// Midway across the icon: keep going rather than jump back.
			for (const animation of shine) animation.effect!.updateTiming({ iterations: Infinity });
			return;
		}
		for (const animation of shine) animation.cancel();
		const timing = { duration: pulseEveryMs, iterations: Infinity };
		shine = [
			band.animate(
				[
					{ transform: 'translateX(0)', offset: 0, easing: 'ease-in-out' },
					{ transform: `translateX(${sweepLength}px)`, offset: share },
					{ transform: `translateX(${sweepLength}px)`, offset: 1 }
				],
				timing
			),
			icon.animate(
				[
					{ ...glow(0), offset: 0, easing: 'ease-out' },
					{ ...glow(1), offset: share * 0.4, easing: 'ease-in-out' },
					{ ...glow(0), offset: share },
					{ ...glow(0), offset: 1 }
				],
				timing
			)
		];
	}

	/** Lets a looping animation end after its current pass, so that nothing vanishes midway. */
	function finishPass(animation: Animation) {
		const pass = animation.effect?.getComputedTiming().currentIteration;
		if (pass != null) animation.effect!.updateTiming({ iterations: pass + 1 });
	}

	$effect(() => {
		if (!ready || prefersReducedMotion.current) return;
		startShine();
		return () => shine.forEach(finishPass);
	});

	$effect(() => {
		if (!working || prefersReducedMotion.current) return;
		const breath = breathing.animate([glow(0), glow(1), glow(0)], {
			duration: 1600,
			easing: 'ease-in-out',
			iterations: Infinity
		});
		return () => finishPass(breath);
	});
</script>

<span bind:this={breathing} class="relative grid place-items-center">
	<!-- The halo: on while Tug works on the suggestions. -->
	<span
		class="pointer-events-none absolute top-1/2 left-1/2 size-9 -translate-x-1/2 -translate-y-1/2 rounded-full transition-opacity duration-300 ease-out"
		class:opacity-0={!working}
		style:background="radial-gradient(circle, {gold}33 0%, {dollarGreen}17 45%, transparent 60%)"
	></span>
	<svg
		bind:this={icon}
		viewBox="0 0 24 24"
		class="relative size-5"
		fill="none"
		stroke-width="1.8"
		stroke-linejoin="round"
	>
		<defs>
			<linearGradient id="{id}-colors" x1="4" y1="4" x2="20" y2="20" gradientUnits="userSpaceOnUse">
				<stop offset="0.15" stop-color={gold} />
				<stop offset="0.85" stop-color={dollarGreen} />
			</linearGradient>
			<linearGradient id="{id}-soft-edges">
				<stop offset="0" stop-color="white" stop-opacity="0" />
				<stop offset="0.5" stop-color="white" />
				<stop offset="1" stop-color="white" stop-opacity="0" />
			</linearGradient>
			<mask id="{id}-band">
				<g transform="skewX(-20)">
					<rect
						bind:this={band}
						x="-14"
						y="-2"
						width="14"
						height="28"
						fill="url(#{id}-soft-edges)"
					/>
				</g>
			</mask>
		</defs>
		{#snippet sparkle()}
			<path d="M10 3l1.9 5.1L17 10l-5.1 1.9L10 17l-1.9-5.1L3 10l5.1-1.9z" />
			<path d="M18 14l.9 2.1L21 17l-2.1.9L18 20l-.9-2.1L15 17l2.1-.9z" />
		{/snippet}
		<g stroke="currentColor">{@render sparkle()}</g>
		<!-- A little wider, so that no gray shows at the edges of the colored part. -->
		<g stroke="url(#{id}-colors)" stroke-width="2.2" mask="url(#{id}-band)">
			{@render sparkle()}
		</g>
	</svg>
</span>
