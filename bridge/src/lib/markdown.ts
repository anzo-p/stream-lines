import DOMPurify from 'dompurify';
import { marked } from 'marked';

// What formatting needs. Everything else, such as images, SVG, forms and scripts, is dropped.
const ALLOWED_TAGS = [
	...['p', 'br', 'hr', 'strong', 'em', 'del', 'code', 'pre', 'blockquote', 'a'],
	...['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li'],
	...['table', 'thead', 'tbody', 'tr', 'th', 'td']
];
const ALLOWED_ATTR = ['href', 'align'];

// Characters that cannot be seen, or that reverse the order of text, can make it read otherwise
// than it is. Zero-width joiners stay, because emoji need them.
const HIDDEN_CHARACTERS =
	/[\u00AD\u200B\u200C\u200E\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFEFF\u{E0000}-\u{E007F}]/gu;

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

/** The HTML of an answer in Markdown, with only the tags that its formatting needs. */
export function renderMarkdown(text: string): string {
	const visible = text.replace(HIDDEN_CHARACTERS, '');
	const html = marked.parse(visible, { async: false, gfm: true, breaks: true });
	return DOMPurify.sanitize(html, { ALLOWED_TAGS, ALLOWED_ATTR });
}
