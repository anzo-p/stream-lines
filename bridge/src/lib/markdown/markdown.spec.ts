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

	it('shows raw HTML as text, so no tag or attribute of an answer reaches the page', () => {
		const html = renderMarkdown(
			'<script>alert(1)</script><img src=x onerror=alert(1)><svg><circle r="5"/></svg>' +
				'<b onclick="alert(1)">bold</b>\n\n' +
				'<a href="https://example.com" aria-label="Official sign-in page" data-x="1">docs</a>'
		);

		expect(html).not.toMatch(/<(script|img|svg|circle|b|a)\b/);
		expect(html).toContain('&lt;script&gt;alert(1)&lt;/script&gt;');
		expect(html).toContain('&lt;a href="https://example.com" aria-label=');
	});

	it('keeps line breaks of raw HTML, and the bare line break tags that models put in tables', () => {
		expect(renderMarkdown('| v |\n|---|\n| a<br>b<BR/>c<br class="x">d |')).toContain(
			'<td>a<br>b<br>c&lt;br class="x"&gt;d</td>'
		);
		expect(renderMarkdown('<div>\none\n</div>')).toBe(
			'<p>&lt;div&gt;<br>one<br>&lt;/div&gt;</p>\n'
		);
	});

	it('drops images written in Markdown', () => {
		expect(renderMarkdown('![chart](https://example.com/c.png)')).not.toContain('<img');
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

	it('shows an answer as plain text when marked cannot parse it', () => {
		const nested = renderMarkdown('>'.repeat(60_000) + ' x');
		const emphasis = renderMarkdown('*'.repeat(30_000) + 'a' + '*'.repeat(30_000));

		expect(nested).toMatch(/^<p>(&gt;){60000} x<\/p>\n$/);
		expect(emphasis).toMatch(/^<p>\*{30000}a\*{30000}<\/p>\n$/);
	});

	it('shows an answer over 100,000 characters as plain text, line by line', () => {
		const html = renderMarkdown('**bold** <b>\n'.repeat(8_334));

		expect(html).not.toMatch(/<strong>|<b>/);
		expect(html).toMatch(/^<p>\*\*bold\*\* &lt;b&gt;<br>\*\*bold\*\*/);
	});

	it(
		'renders hostile answers of up to 100,000 characters within seconds',
		{ timeout: 60_000 },
		() => {
			const hostile = [
				'$$\n'.repeat(33_333),
				'\\[\n\n'.repeat(25_000),
				'a\n$$x$$\n'.repeat(12_500),
				'['.repeat(99_000),
				'<div>'.repeat(19_000)
			];

			for (const answer of hostile) {
				const started = performance.now();
				renderMarkdown(answer);
				expect(performance.now() - started).toBeLessThan(5_000);
			}
		}
	);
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

		it('draws Markdown bold inside a formula in bold, and keeps a single asterisk', () => {
			const html = renderMarkdown('P/E \\( P/E = **65.28** \\) and \\[ a^* \\]');

			expect(html).toContain('<mn mathvariant="bold">65.28</mn>');
			expect(html.match(/∗/g)).toHaveLength(1);
		});

		it('renders $$ … $$ on lines of its own', () => {
			expect(renderMarkdown('$$\nx = 1\n$$')).toMatch(
				/^<span class="math-block"><math display="block">/
			);
		});

		it('renders $$ … $$ on the lines right after a paragraph', () => {
			expect(renderMarkdown('The P/E:\n$$\nx = 1\n$$')).toMatch(
				/^<p>The P\/E:<\/p>\n<span class="math-block"><math display="block">/
			);
		});

		it('keeps a heading underline below a formula from turning the text above it into a heading', () => {
			expect(renderMarkdown('Title\n===')).toBe('<h1>Title</h1>\n');
			expect(renderMarkdown('Title\n$$x$$\n===')).toMatch(
				/^<p>Title<\/p>\n<span class="math-block">.*<\/span><p>===<\/p>\n$/s
			);
		});

		it('renders a formula after a word, in brackets, in bold, in a table and in a link', () => {
			const html = renderMarkdown(
				'a\\(x\\)b (\\(y\\)) **\\(z\\)**\n\n| v |\n|---|\n| \\(w\\) |\n\n[\\(u\\)](https://example.com)'
			);

			expect(html.match(/<math>/g)).toHaveLength(5);
			expect(html).toContain('<td><span class="math-inline">');
			expect(html).toMatch(/<a href="https:\/\/example\.com"[^>]*><span class="math-inline">/);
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

			expect(html).not.toMatch(/<math|<img/);
			expect(html).toContain('&lt;math&gt;&lt;mi&gt;y');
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
