import unittest

from tug.markup import has_markup, without_markup


class MarkupTests(unittest.TestCase):
    def test_finds_html_svg_comments_and_images(self) -> None:
        for text in (
            "<b>40</b> bars",
            "<table><tr><td>40</td></tr></table>",
            '<svg viewBox="0 0 10 10"><path d="M0 0"/></svg>',
            "Line<br/>break",
            "<!-- hidden -->",
            "![chart](https://example.com/chart.png)",
        ):
            with self.subTest(text=text):
                self.assertTrue(has_markup(text))

    def test_leaves_markdown_and_comparisons_alone(self) -> None:
        for text in (
            "| ticker | P/E |\n|---|---|\n| MSFT | 22.24 |",
            "**Revenue** grew where P/E < 20 and margin <= 5%.",
            "See <https://example.com> and [the source](https://example.com).",
            "```sql\nSELECT 1 WHERE close < 100\n```",
        ):
            with self.subTest(text=text):
                self.assertFalse(has_markup(text))

    def test_keeps_the_text_without_the_tags(self) -> None:
        self.assertEqual(
            without_markup("<b>40</b> bars<br/> ![a chart of bars](https://example.com/c.png)"),
            "40 bars a chart of bars",
        )
