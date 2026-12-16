"""HTML, SVG and images in an answer that should be Markdown only."""

import re

# CommonMark's raw HTML: an opening or closing tag, or a comment. Not "a < b" or <https://...>.
_ATTRIBUTE = r"""\s+[A-Za-z_:][\w.:-]*(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?"""
_TAG = re.compile(
    rf"<[A-Za-z][A-Za-z0-9-]*(?:{_ATTRIBUTE})*\s*/?>|</[A-Za-z][A-Za-z0-9-]*\s*>|<!--.*?-->",
    re.DOTALL,
)
# A Markdown image, which a browser would load from wherever it points: ![description](url)
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")


def has_markup(text: str) -> bool:
    return bool(_TAG.search(text) or _IMAGE.search(text))


def without_markup(text: str) -> str:
    """Drops the tags but keeps the text between them. An image becomes its description."""
    return _TAG.sub("", _IMAGE.sub(r"\1", text))
