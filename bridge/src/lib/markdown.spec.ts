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

	it('keeps only https links, opens them in a new tab and shows where they lead', () => {
		const html = renderMarkdown(
			'[source](https://example.com) [bad](javascript:alert(1)) [plain](http://example.com)'
		);

		expect(html).toContain(
			'<a href="https://example.com" target="_blank" rel="noopener noreferrer">source (example.com)</a>'
		);
		expect(html).not.toContain('javascript:');
		expect(html).not.toContain('http://');
	});

	it('shows no address twice when the text already names it', () => {
		expect(renderMarkdown('[see example.com](https://example.com/a)')).toContain(
			'>see example.com</a>'
		);
	});

	it('removes characters that hide or reverse text', () => {
		const hidden = 'pay\u200B\u202Emoc.live\u202C\u2066 now\u{E0041}\uFEFF';

		expect(renderMarkdown(hidden)).toBe('<p>paymoc.live now</p>\n');
		expect(renderMarkdown('👨\u200D👩')).toContain('\u200D');
	});
});
