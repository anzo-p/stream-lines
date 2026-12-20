import DOMPurify from 'dompurify';
import { marked } from 'marked';

const ALLOWED_TAGS = [
	...['p', 'br', 'hr', 'strong', 'em', 'del', 'code', 'pre', 'blockquote', 'a'],
	...['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li'],
	...['table', 'thead', 'tbody', 'tr', 'th', 'td']
];
const ALLOWED_ATTRS = ['href', 'align'];

const INVISIBLE_OR_REORDERING_CHARACTERS_TO_FILTER_OUT =
	// u200D, the zero-width joiner for emojis allowed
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

export function renderMarkdown(text: string): string {
	const visible = text.replace(INVISIBLE_OR_REORDERING_CHARACTERS_TO_FILTER_OUT, '');
	const html = marked.parse(visible, { async: false, gfm: true, breaks: true });
	return DOMPurify.sanitize(html, { ALLOWED_TAGS, ALLOWED_ATTR: ALLOWED_ATTRS });
}
