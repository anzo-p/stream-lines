// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { renderMarkdown } from './markdown.ts';

describe('renderMarkdown', () => {
	it('renders tables, emphasis and lists', () => {
		const html = renderMarkdown(
			'**P/E**\n\n| ticker | P/E |\n|---|---|\n| MSFT | 22.24 |\n\n- one'
		);

		expect(html).toContain('<strong>P/E</strong>');
		expect(html).toContain('<td>MSFT</td>');
		expect(html).toContain('<li>one</li>');
	});

	it('drops scripts, images, SVG and event handlers', () => {
		const html = renderMarkdown(
			'<script>alert(1)</script><img src=x onerror=alert(1)>' +
				'![chart](https://example.com/c.png)<svg><circle r="5"/></svg><b onclick="alert(1)">bold</b>'
		);

		expect(html).not.toMatch(/<script|<img|<svg|onerror|onclick|alert/);
		expect(html).toContain('bold');
	});

	it('keeps only web links, and opens them in a new tab', () => {
		const html = renderMarkdown('[source](https://example.com) [bad](javascript:alert(1))');

		expect(html).toContain(
			'<a href="https://example.com" target="_blank" rel="noopener noreferrer">source</a>'
		);
		expect(html).not.toContain('javascript:');
	});
});
