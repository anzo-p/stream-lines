import type { KatexOptions } from 'katex';

export type RenderToString = (tex: string, options: KatexOptions) => string;

let renderToString = $state.raw<RenderToString>();
let loading: Promise<void> | undefined;

export function katexRenderer(): RenderToString | undefined {
	if (!renderToString) void loadKatex();
	return renderToString;
}

export function loadKatex(): Promise<void> {
	loading ??= import('katex').then(
		(katex) => {
			renderToString = katex.renderToString;
		},
		() => {
			loading = undefined;
		}
	);
	return loading;
}
