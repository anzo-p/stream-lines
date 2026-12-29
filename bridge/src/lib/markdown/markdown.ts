import DOMPurify, { type Config } from 'dompurify';
import { Marked, type Tokens, type TokensList } from 'marked';
import {
	formulaExtensions,
	isFormulaToken,
	putPlaceholders,
	replacePlaceholdersWithFormulas,
	underlinedHeadingsEndAtFormulas,
	type FormulaToken
} from './formulas.ts';
import { withoutInvisibleCharacters } from '../helpers.ts';

const MAX_FORMATTED_CHARACTERS = 100_000;

const MARKDOWN_CONFIG = {
	ALLOWED_TAGS: [
		...['p', 'br', 'hr', 'strong', 'em', 'del', 'code', 'pre', 'blockquote', 'a'],
		...['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li'],
		...['table', 'thead', 'tbody', 'tr', 'th', 'td']
	],
	ALLOWED_ATTR: ['href', 'align'],
	ALLOW_ARIA_ATTR: false,
	ALLOW_DATA_ATTR: false
} satisfies Config;

const LINE_BREAK_TAG = /^<br\s*\/?>$/i;

const HTML_ESCAPES: Record<string, string> = {
	'&': '&amp;',
	'<': '&lt;',
	'>': '&gt;',
	'"': '&quot;',
	"'": '&#39;'
};

const markdown = new Marked({
	async: false,
	gfm: true,
	breaks: true,
	extensions: formulaExtensions,
	tokenizer: underlinedHeadingsEndAtFormulas,
	renderer: { html: rawHtmlAsText }
});

// Links open only on https, in a new tab, and show where they lead when their text does not.
DOMPurify.addHook('afterSanitizeAttributes', (node) => {
	if (node.tagName !== 'A') return;
	const host = httpsHost(node.getAttribute('href') ?? '');
	if (host === null) {
		node.removeAttribute('href');
		return;
	}
	node.setAttribute('target', '_blank');
	node.setAttribute('rel', 'noopener noreferrer');
	if (!node.textContent?.toLowerCase().includes(host)) node.append(` (${host})`);
});

function httpsHost(href: string): string | null {
	try {
		const url = new URL(href);
		return url.protocol === 'https:' ? url.host : null;
	} catch {
		return null;
	}
}

export function renderMarkdown(text: string): string {
	const visible = withoutInvisibleCharacters(text);
	if (visible.length > MAX_FORMATTED_CHARACTERS) return plainTextHtml(visible);
	try {
		return formattedHtml(visible);
	} catch {
		return plainTextHtml(visible);
	}
}

function formattedHtml(text: string): string {
	const tokens = markdown.lexer(text);
	const placeholders = putPlaceholders(formulaTokens(tokens));
	const html = DOMPurify.sanitize(markdown.parser(tokens), MARKDOWN_CONFIG);
	return placeholders.formulas.length ? replacePlaceholdersWithFormulas(html, placeholders) : html;
}

function formulaTokens(tokens: TokensList): FormulaToken[] {
	const formulas: FormulaToken[] = [];
	void markdown.walkTokens(tokens, (token) => {
		if (isFormulaToken(token)) formulas.push(token);
	});
	return formulas;
}

function rawHtmlAsText({ text, block }: Tokens.HTML | Tokens.Tag): string {
	if (LINE_BREAK_TAG.test(text.trim())) return '<br>';
	return block ? plainTextHtml(text.trim()) : escaped(text);
}

function plainTextHtml(text: string): string {
	return `<p>${escaped(text).replaceAll('\n', '<br>')}</p>\n`;
}

function escaped(text: string): string {
	return text.replace(/[&<>"']/g, (character) => HTML_ESCAPES[character]);
}
