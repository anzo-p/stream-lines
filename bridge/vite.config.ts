import { defineConfig } from 'vitest/config';
import tailwindcss from '@tailwindcss/vite';
import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';

const deployedBridgeUrl = process.env.BRIDGE_URL ?? 'https://bridge.anzop.net';

export default defineConfig({
	plugins: [
		tailwindcss(),
		sveltekit({
			compilerOptions: {
				// Force runes mode for the project, except for libraries. Can be removed in svelte 6.
				runes: ({ filename }) =>
					filename.split(/[/\\]/).includes('node_modules') ? undefined : true
			},
			// CloudFront serves it for addresses that have no file of their own, like /conversations/<id>.
			adapter: adapter({ fallback: '200.html' }),
			// A meta tag in the page. CloudFront adds the headers a meta tag cannot carry.
			csp: {
				mode: 'hash',
				directives: {
					'default-src': ['none'],
					'script-src': ['self'],
					'style-src': ['self'],
					'img-src': ['self', 'data:'],
					'font-src': ['self'],
					'connect-src': ['self'],
					'manifest-src': ['self'],
					'base-uri': ['none'],
					'form-action': ['none']
				}
			}
		})
	],
	server: {
		fs: { allow: ['../protocol/json-schema', '../protocol/starters.json'] },
		proxy: {
			'/v1': { target: process.env.BROOK_URL ?? deployedBridgeUrl, changeOrigin: true },
			'/oauth2': { target: deployedBridgeUrl, changeOrigin: true },
			'/config.json': { target: deployedBridgeUrl, changeOrigin: true }
		}
	},
	test: {
		expect: { requireAssertions: true },
		projects: [
			{
				extends: './vite.config.ts',
				test: {
					name: 'server',
					environment: 'node',
					include: ['src/**/*.{test,spec}.{js,ts}'],
					exclude: ['src/**/*.svelte.{test,spec}.{js,ts}']
				}
			}
		]
	}
});
