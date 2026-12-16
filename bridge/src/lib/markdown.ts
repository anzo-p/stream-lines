import DOMPurify from 'dompurify';
import { marked } from 'marked';

// What formatting needs. Everything else, such as images, SVG, forms and scripts, is dropped.
const ALLOWED_TAGS = [
	...['p', 'br', 'hr', 'strong', 'em', 'del', 'code', 'pre', 'blockquote', 'a'],
	...['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li'],
	...['table', 'thead', 'tbody', 'tr', 'th', 'td']
];
const ALLOWED_ATTR = ['href', 'align'];

DOMPurify.addHook('afterSanitizeAttributes', (node) => {
	if (node.tagName !== 'A') return;
	if (!/^https?:\/\//i.test(node.getAttribute('href') ?? '')) node.removeAttribute('href');
	node.setAttribute('target', '_blank');
	node.setAttribute('rel', 'noopener noreferrer');
});

/** The HTML of an answer in Markdown, with only the tags that its formatting needs. */
export function renderMarkdown(text: string): string {
	const html = marked.parse(text, { async: false, gfm: true, breaks: true });
	return DOMPurify.sanitize(html, { ALLOWED_TAGS, ALLOWED_ATTR });
}
