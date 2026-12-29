import DOMPurify, { type Config } from 'dompurify';
import type { KatexOptions } from 'katex';
import {
	Tokenizer,
	type Token,
	type TokenizerAndRendererExtension,
	type TokenizerObject,
	type Tokens
} from 'marked';
import { withoutInvisibleCharacters } from '../helpers.ts';
import { katexRenderer, type RenderToString } from './katex.svelte.ts';

export interface FormulaToken extends Tokens.Generic {
	tex: string;
	display: boolean;
	placeholder?: string;
}

export interface FormulaPlaceholders {
	formulas: FormulaToken[];
	pattern: RegExp;
}

const MAX_FORMULA_CHARACTERS = 1000;
const MAX_DRAWN_FORMULAS_PER_ANSWER = 100;
const MAX_CACHED_FORMULAS = 500;
const MAX_LENGTH_EM = 3;
const MAX_CHARACTERS_SEARCHED_FOR_NEXT_BLOCK_FORMULA = 2000;

// Models sometimes write Markdown bold inside a formula, where TeX would draw each asterisk.
const MARKDOWN_BOLD = /\*\*(?=\S)(.+?)(?<=\S)\*\*/g;

const BLOCK_FORMULA_OPENING = /^ {0,3}(\\\[|\$\$)/;
const BLOCK_FORMULA_AFTER_LINE_BREAK = /\n {0,3}(?:\\\[|\$\$)/;
const BLOCK_CLOSING_DELIMITERS: Partial<Record<string, string>> = { '\\[': '\\]', $$: '$$' };
const INLINE_CLOSING_DELIMITERS: Partial<Record<string, string>> = { '\\(': '\\)', '\\[': '\\]' };

const ANY_TAG = '*';
const TAG_FOR_LENGTH_ATTR: Partial<Record<string, string>> = {
	minsize: ANY_TAG,
	maxsize: ANY_TAG,
	linethickness: ANY_TAG,
	columnspacing: ANY_TAG,
	rowspacing: ANY_TAG,
	width: 'mspace',
	lspace: 'mo',
	rspace: 'mo'
};
const KATEX_SOURCE_ANNOTATION = 'annotation';

const MATHML_CONFIG = {
	ALLOWED_TAGS: [
		...['math', 'mrow', 'mi', 'mn', 'mo', 'mtext', 'mspace', 'mfrac', 'msqrt', 'mroot'],
		...['msub', 'msup', 'msubsup', 'munder', 'mover', 'munderover'],
		...['mtable', 'mtr', 'mtd', 'mstyle', 'mpadded', 'mphantom']
	],
	ALLOWED_ATTR: [
		...['display', 'mathvariant', 'displaystyle', 'scriptlevel', 'fence', 'stretchy', 'separator'],
		...['largeop', 'movablelimits', 'accent', 'accentunder', 'symmetric'],
		...['columnalign', 'rowalign', 'columnlines', 'rowlines'],
		...Object.keys(TAG_FOR_LENGTH_ATTR)
	],
	ADD_FORBID_CONTENTS: [KATEX_SOURCE_ANNOTATION],
	ALLOW_ARIA_ATTR: false,
	ALLOW_DATA_ATTR: false
} satisfies Config;

const KATEX_OPTIONS = {
	output: 'mathml',
	throwOnError: true,
	trust: false,
	strict: 'ignore',
	maxSize: MAX_LENGTH_EM,
	maxExpand: 1000
} satisfies KatexOptions;

const mathmlPurifier = DOMPurify();

mathmlPurifier.addHook('uponSanitizeAttribute', (node, attribute) => {
	const allowedTag = TAG_FOR_LENGTH_ATTR[attribute.attrName];
	if (allowedTag === undefined) return;
	const onAllowedTag = allowedTag === ANY_TAG || allowedTag === node.localName;
	if (!onAllowedTag || !attribute.attrValue.split(/\s+/).every(isSmallLength)) {
		attribute.keepAttr = false;
	}
});

function isSmallLength(value: string): boolean {
	const length = /^(\d+(?:\.\d+)?)(em|px)$/.exec(value);
	if (!length) return false;
	const [, amount, unit] = length;
	const ems = unit === 'px' ? Number(amount) / 16 : Number(amount);
	return ems <= MAX_LENGTH_EM;
}

export const formulaExtensions: TokenizerAndRendererExtension[] = [
	{
		name: 'blockFormula',
		level: 'block',
		start: nextBlockFormulaLine,
		tokenizer: blockFormulaAt,
		renderer: placeholderOf
	},
	{
		name: 'inlineFormula',
		level: 'inline',
		tokenizer(src) {
			const opening = src.slice(0, 2);
			const closing = INLINE_CLOSING_DELIMITERS[opening];
			if (!closing) return undefined;
			const texEnd = findTexEnd(src, opening.length, closing);
			if (texEnd === undefined) return undefined;
			const raw = src.slice(0, texEnd + closing.length);
			const tex = src.slice(opening.length, texEnd);
			return formulaToken('inlineFormula', raw, tex, opening === '\\[');
		},
		renderer: placeholderOf
	}
];

export const underlinedHeadingsEndAtFormulas: TokenizerObject = {
	lheading(src) {
		return Tokenizer.prototype.lheading.call(this, src.slice(0, nextBlockFormulaLine(src)));
	}
};

export function isFormulaToken(token: Token): token is FormulaToken {
	return token.type === 'blockFormula' || token.type === 'inlineFormula';
}

export function putPlaceholders(formulas: FormulaToken[]): FormulaPlaceholders {
	const id = randomHex(16);
	formulas.forEach((formula, index) => {
		formula.placeholder = `${id}x${index}x`;
	});
	return { formulas, pattern: new RegExp(`${id}x(\\d+)x`) };
}

export function replacePlaceholdersWithFormulas(
	html: string,
	{ formulas, pattern }: FormulaPlaceholders
): string {
	const page = document.implementation.createHTMLDocument('');
	page.body.innerHTML = html;
	const boxes = formulaBoxes(page, formulas);
	for (const text of textNodes(page)) {
		const textsAndIndexes = text.data.split(pattern);
		if (textsAndIndexes.length === 1) continue;
		text.replaceWith(
			...textsAndIndexes.map((part, at) => (at % 2 === 0 ? part : boxes[Number(part)]))
		);
	}
	return page.body.innerHTML;
}

function nextBlockFormulaLine(src: string): number | undefined {
	const searched = src.slice(0, MAX_CHARACTERS_SEARCHED_FOR_NEXT_BLOCK_FORMULA);
	const lineBreak = BLOCK_FORMULA_AFTER_LINE_BREAK.exec(searched);
	return lineBreak ? lineBreak.index + 1 : undefined;
}

function blockFormulaAt(src: string): FormulaToken | undefined {
	const opening = BLOCK_FORMULA_OPENING.exec(src);
	const closing = opening ? BLOCK_CLOSING_DELIMITERS[opening[1]] : undefined;
	if (!opening || !closing) return undefined;
	const texStart = opening[0].length;
	const texEnd = findTexEnd(src, texStart, closing);
	if (texEnd === undefined) return undefined;
	const afterClosing = texEnd + closing.length;
	const nextLine = startOfNextLine(src, afterClosing);
	if (src.slice(afterClosing, nextLine).trim()) return undefined;
	return formulaToken('blockFormula', src.slice(0, nextLine), src.slice(texStart, texEnd), true);
}

function findTexEnd(src: string, texStart: number, closing: string): number | undefined {
	const searched = src.slice(texStart, texStart + MAX_FORMULA_CHARACTERS + closing.length);
	const closingAt = searched.indexOf(closing);
	return closingAt < 0 ? undefined : texStart + closingAt;
}

function startOfNextLine(src: string, from: number): number {
	const lineBreak = src.indexOf('\n', from);
	return lineBreak < 0 ? src.length : lineBreak + 1;
}

function formulaToken(
	type: string,
	raw: string,
	tex: string,
	display: boolean
): FormulaToken | undefined {
	const trimmed = tex.trim();
	return trimmed ? { type, raw, tex: trimmed, display } : undefined;
}

function placeholderOf(token: Tokens.Generic): string | undefined {
	return (token as FormulaToken).placeholder;
}

function textNodes(page: Document): Text[] {
	const walker = page.createTreeWalker(page.body, NodeFilter.SHOW_TEXT);
	const nodes: Text[] = [];
	while (walker.nextNode()) nodes.push(walker.currentNode as Text);
	return nodes;
}

function formulaBoxes(page: Document, formulas: FormulaToken[]): HTMLElement[] {
	const renderToString = katexRenderer();
	return formulas.map((formula, index) => {
		const drawable = renderToString !== undefined && index < MAX_DRAWN_FORMULAS_PER_ANSWER;
		return formulaBox(page, formula, drawable ? drawnFormula(formula, renderToString) : null);
	});
}

function formulaBox(
	page: Document,
	formula: FormulaToken,
	mathml: DocumentFragment | null
): HTMLElement {
	const box = page.createElement('span');
	box.className = formula.display ? 'math-block' : 'math-inline';
	if (mathml) {
		box.append(mathml);
	} else {
		box.classList.add('math-source');
		box.textContent = formula.tex;
	}
	return box;
}

const drawnFormulas = new Map<string, DocumentFragment | null>();

function drawnFormula(
	formula: FormulaToken,
	renderToString: RenderToString
): DocumentFragment | null {
	const key = `${formula.display} ${formula.tex}`;
	if (!drawnFormulas.has(key)) {
		if (drawnFormulas.size >= MAX_CACHED_FORMULAS) drawnFormulas.clear();
		drawnFormulas.set(key, safeMathml(formula, renderToString));
	}
	const mathml = drawnFormulas.get(key);
	return mathml ? (mathml.cloneNode(true) as DocumentFragment) : null;
}

function safeMathml(
	{ tex, display }: FormulaToken,
	renderToString: RenderToString
): DocumentFragment | null {
	let katexOutput: string;
	try {
		katexOutput = renderToString(withMarkdownBoldAsTex(tex), {
			...KATEX_OPTIONS,
			displayMode: display
		});
	} catch {
		return null;
	}
	const mathml = mathmlPurifier.sanitize(withoutInvisibleCharacters(katexOutput), {
		...MATHML_CONFIG,
		RETURN_DOM_FRAGMENT: true
	});
	return mathml?.firstElementChild?.localName === 'math' ? mathml : null;
}

function withMarkdownBoldAsTex(tex: string): string {
	return tex.replace(MARKDOWN_BOLD, String.raw`\mathbf{$1}`);
}

function randomHex(byteCount: number): string {
	const bytes = crypto.getRandomValues(new Uint8Array(byteCount));
	return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}
