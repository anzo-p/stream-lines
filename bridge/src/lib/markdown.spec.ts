// @vitest-environment jsdom
import { beforeAll, describe, expect, it } from 'vitest';
import { loadKatex } from './katex.svelte.ts';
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

	it('drops aria and data attributes, so a screen reader hears where a link leads', () => {
		const html = renderMarkdown(
			'<a href="https://example.com" aria-label="Official sign-in page" data-x="1">docs</a>'
		);

		expect(html).not.toMatch(/aria-label|data-x/);
		expect(html).toContain('>docs (example.com)</a>');
	});
});

describe('renderMarkdown with math', () => {
	it('shows a formula as its source until KaTeX has loaded', async () => {
		expect(renderMarkdown('\\(x^2\\)')).toBe(
			'<p><span class="math-inline math-source">x^2</span></p>\n'
		);

		await loadKatex();

		expect(renderMarkdown('\\(x^2\\)')).toMatch(
			/<span class="math-inline"><math>.*<msup><mi>x<\/mi><mn>2<\/mn><\/msup>/
		);
	});

	describe('once KaTeX has loaded', () => {
		beforeAll(loadKatex);

		it('renders the formula of the field test as a fraction in a box of its own', () => {
			const formula =
				'\\[ Aggregate\\ P/E=\\frac{\\sum market\\ value}{\\sum TTM\\ net\\ income} \\]';
			const html = renderMarkdown(`The P/E of the market:\n\n${formula}\n\nThat is high.`);

			expect(html).toMatch(/<span class="math-block"><math display="block">.*<mfrac>/s);
			expect(html).toContain('<p>That is high.</p>');
		});

		it('renders \\( … \\) in a sentence, and \\[ … \\] there on a line of its own', () => {
			const html = renderMarkdown(
				'Yield is \\(\\frac{a}{b}\\) and P/E \\[ \\frac{p}{e} \\] today.'
			);

			expect(html).toMatch(
				/^<p>Yield is <span class="math-inline"><math>.*<\/math><\/span> and P\/E <span class="math-block"><math display="block">.*<\/math><\/span> today\.<\/p>/s
			);
		});

		it('renders $$ … $$ on lines of its own', () => {
			expect(renderMarkdown('$$\nx = 1\n$$')).toMatch(
				/^<span class="math-block"><math display="block">/
			);
		});

		it('keeps a paragraph whole when a formula starts at its second character', () => {
			expect(renderMarkdown('x\\[ y \\] z')).toMatch(
				/^<p>x<span class="math-block">.*<\/span> z<\/p>\n$/s
			);
		});

		it('leaves dollar amounts, code and an unclosed \\[ as they are', () => {
			const html = renderMarkdown(
				'Revenue grew from $5 billion to $7 billion, $$ and all.\n\n' +
					'`\\(x\\)` and \\[ not closed\n\n```\n\\[x\\]\n```'
			);

			expect(html).not.toContain('<math');
			expect(html).toContain('$5 billion to $7 billion, $$ and all.');
			expect(html).toContain('<code>\\(x\\)</code>');
			expect(html).toContain('[ not closed');
			expect(html).toContain('<code>\\[x\\]\n</code>');
		});

		it('never makes MathML of a formula in an image description, or of raw MathML', () => {
			const html = renderMarkdown(
				'![\\(x\\)](https://example.com/a.png) <math><mi>y</mi></math>' +
					'<math><mtext><img src=x onerror=alert(1)></mtext></math>'
			);

			expect(html).not.toMatch(/<math|<img|onerror/);
		});

		it('keeps an answer from faking the marker of a formula', () => {
			const fake = '0123456789abcdef0123456789abcdefx0x';
			const html = renderMarkdown(`${fake} \\(y\\)`);

			expect(html).toContain(fake);
			expect(html.match(/<math>/g)).toHaveLength(1);
		});

		it('turns commands that link, style or load into plain text', () => {
			const html = renderMarkdown(
				'\\(\\href{javascript:alert(1)}{a} \\url{https://evil.example} \\htmlClass{b}{c} ' +
					'\\htmlData{onclick=alert(1)}{d} \\includegraphics{https://evil.example/t.png}\\)'
			);

			expect(html).toContain('<math>');
			expect(html).not.toMatch(/href=|style=|data-|<img|<mglyph|class="(?!math-)/);
		});

		it('keeps no character that hides or reverses text, also when \\char writes it', () => {
			const html = renderMarkdown('\\(a{\\char"202E}b{\\char"200B}c{\\char"E0041}\\)');

			expect(html).toContain('<math>');
			expect(html).not.toMatch(/[\u202E\u200B\u{E0041}]/u);
		});

		it('keeps no color, and no size or offset that could cover the page', () => {
			const html = renderMarkdown(
				'\\(\\color{white}{a}\\colorbox{red}{b}\\rule{100em}{100em} c\\kern-1000em d' +
					'\\raisebox{-50em}{e}\\Huge f\\)'
			);
			const widths = [...html.matchAll(/width="([\d.]+)em"/g)].map(([, ems]) => Number(ems));

			expect(html).toContain('<math>');
			expect(html).not.toMatch(/mathcolor|mathbackground|height=|depth=|voffset=|mathsize|="-/);
			expect(Math.max(0, ...widths)).toBeLessThanOrEqual(3);
		});

		it('shows the source of a formula that KaTeX cannot draw, as text', () => {
			const html = renderMarkdown('\\(\\frac{<img src=x onerror=alert(1)>}{\\)');

			expect(html).toContain(
				'<span class="math-inline math-source">\\frac{&lt;img src=x onerror=alert(1)&gt;}{</span>'
			);
		});

		it('leaves formulas over 1,000 characters as text, also deeply nested ones', () => {
			const nested = '{'.repeat(5000) + 'x' + '}'.repeat(5000);
			const long = 'x+'.repeat(500) + 'x';

			expect(renderMarkdown(`\\(${nested}\\)`)).not.toContain('math-');
			expect(renderMarkdown(`\\(${long}\\)`)).not.toContain('math-');
			expect(renderMarkdown(`\\(${long.slice(1)}\\)`)).toContain('<math>');
		});

		it('draws 100 formulas of an answer and shows the rest as their source', () => {
			const answer = Array.from({ length: 101 }, (_, at) => `\\(x_{${at}}\\)`).join(' ');
			const html = renderMarkdown(answer);

			expect(html.match(/<math>/g)).toHaveLength(100);
			expect(html).toContain('<span class="math-inline math-source">x_{100}</span>');
		});
	});
});
