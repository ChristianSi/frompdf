import unittest
from typing import cast

from frompdf.line_typography import glyph_font_size, span_font_size
from frompdf.lines import iter_lines, line_words, second_word_x1
from frompdf.models import Word
from frompdf.page_records import Char as PdfTextChar
from frompdf.page_records import Line as PdfTextLine
from frompdf.page_records import Page
from frompdf.page_records import Span as PdfTextSpan


def page_with_lines(texts: list[str]) -> Page:
    """Build a page with one single-span pdftext line per text."""
    lines = [
        {
            'bbox': [0.0, 10.0 * index, 100.0, 10.0 * index + 8.0],
            'spans': [{'text': text, 'font': {'size': 8.0}, 'chars': []}],
        }
        for index, text in enumerate(texts)
    ]
    return cast(Page, {'blocks': [{'lines': lines}]})


class LineWhitespaceTests(unittest.TestCase):
    def test_edge_whitespace_is_recorded_without_line_ends(self) -> None:
        lines = iter_lines([page_with_lines([' I found her \n', ', permitiendo\r\n', 'word\t'])])

        self.assertEqual(
            [(line.text, line.space_before, line.space_after) for line in lines],
            [('I found her', True, True), (', permitiendo', False, False), ('word', False, True)],
        )

    def test_whitespace_only_line_has_no_edge_spaces(self) -> None:
        line = iter_lines([page_with_lines([' \n'])])[0]

        self.assertEqual((line.text, line.space_before, line.space_after), ('', False, False))


class PageNumberTests(unittest.TestCase):
    def test_pages_are_numbered_from_the_first_page_number(self) -> None:
        pages = [page_with_lines(['one\n', 'two\n']), page_with_lines(['three\n'])]

        self.assertEqual([line.page_no for line in iter_lines(pages)], [1, 1, 2])
        self.assertEqual([line.page_no for line in iter_lines(pages, first_page_no=7)], [7, 7, 8])


class SecondWordTests(unittest.TestCase):
    def test_returns_start_of_text_after_first_word_and_whitespace(self) -> None:
        chars = [
            {'char': char, 'bbox': [x1, 0.0, x1 + 4.0, 8.0]}
            for char, x1 in (('•', 36.0), (' ', 36.3), ('L', 54.0), ('i', 60.3))
        ]
        line_dict = {'bbox': [36.0, 0.0, 64.0, 8.0], 'spans': [{'text': '• Li', 'chars': chars}]}

        self.assertEqual(second_word_x1(cast(PdfTextLine, line_dict)), 54.0)

    def test_returns_none_for_a_single_word(self) -> None:
        chars = [{'char': ' ', 'bbox': [0.0, 0.0, 4.0, 8.0]}, {'char': 'a', 'bbox': [4.0, 0, 8, 8]}]
        line_dict = {'bbox': [0.0, 0.0, 8.0, 8.0], 'spans': [{'text': ' a', 'chars': chars}]}

        self.assertIsNone(second_word_x1(cast(PdfTextLine, line_dict)))


class LineWordTests(unittest.TestCase):
    def test_words_span_their_characters_across_spans_after_leading_whitespace(self) -> None:
        def chars(text: str, x1: float) -> list[dict[str, object]]:
            return [
                {'char': char, 'bbox': [x1 + 5.0 * index, 0.0, x1 + 5.0 * index + 4.0, 8.0]}
                for index, char in enumerate(text)
            ]

        line_dict = {
            'bbox': [0.0, 0.0, 200.0, 8.0],
            'spans': [
                {'text': ' CEA 0.', 'chars': chars(' CEA 0.', 95.0)},
                {'text': '9 x', 'chars': chars('9 x', 200.0)},
            ],
        }

        self.assertEqual(
            line_words(cast(PdfTextLine, line_dict), 1),
            (Word(0, 3, 100.0, 114.0), Word(4, 7, 120.0, 204.0), Word(8, 9, 210.0, 214.0)),
        )

    def test_words_without_positioned_characters_are_omitted(self) -> None:
        line_dict = {'bbox': [0.0, 0.0, 20.0, 8.0], 'spans': [{'text': 'ab', 'chars': []}]}

        self.assertEqual(line_words(cast(PdfTextLine, line_dict), 0), ())


if __name__ == '__main__':
    unittest.main()


class SizeTests(unittest.TestCase):
    def test_sizes_are_the_drawn_ones(self) -> None:
        span = cast(PdfTextSpan, {'text': 'a', 'font': {'size': 7.5}})
        char = cast(PdfTextChar, {'char': 'a', 'font': {'size': 7.5}})

        self.assertEqual(span_font_size(span), 7.5)
        self.assertEqual(glyph_font_size(char), 7.5)

    def test_unknown_sizes_are_none(self) -> None:
        self.assertIsNone(span_font_size(cast(PdfTextSpan, {'text': 'a', 'font': {}})))
        self.assertIsNone(glyph_font_size(cast(PdfTextChar, {'char': 'a', 'font': {'size': 0}})))
