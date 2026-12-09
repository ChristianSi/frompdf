import unittest
from typing import cast

from frompdf.glyph_repairs import plain_math_italic_letters
from frompdf.text_extraction import Page, Span


def span(font_name: str, text: str) -> Span:
    return cast(
        Span,
        {
            'bbox': [0.0, 10.0, 6.0 * len(text), 20.0],
            'text': text,
            'font': {'name': font_name, 'size': 10.0},
            'chars': [
                {
                    'char': char,
                    'char_idx': index,
                    'bbox': [6.0 * index, 10.0, 6.0 * index + 6.0, 20.0],
                }
                for index, char in enumerate(text)
            ],
            'rotation': 0.0,
        },
    )


def page(*spans: Span) -> Page:
    bbox = [0.0, 10.0, 100.0, 20.0]
    return cast(
        Page,
        {
            'page': 0,
            'bbox': [0.0, 0.0, 100.0, 100.0],
            'width': 100,
            'height': 100,
            'blocks': [{'bbox': bbox, 'lines': [{'bbox': bbox, 'spans': list(spans)}]}],
            'rotation': 0,
        },
    )


class PlainMathItalicLettersTests(unittest.TestCase):
    def test_math_italic_letters_of_math_italic_fonts_become_plain_letters(self) -> None:
        span_dict = span('CMMI10', '\U0001d443 \U0001d6fc ℎ')

        plain_math_italic_letters([page(span_dict)])

        self.assertEqual(span_dict['text'], 'P α h')
        self.assertEqual([char['char'] for char in span_dict['chars']], list('P α h'))

    def test_math_italic_letters_of_other_fonts_are_kept(self) -> None:
        # Without a math italic font, no italic emphasis would stand in for them.
        span_dict = span('LatinModernMath-Regular', '\U0001d443')

        plain_math_italic_letters([page(span_dict)])

        self.assertEqual(span_dict['text'], '\U0001d443')

    def test_bold_italic_letters_are_kept(self) -> None:
        span_dict = span('CMMIB10', '\U0001d477')

        plain_math_italic_letters([page(span_dict)])

        self.assertEqual(span_dict['text'], '\U0001d477')


if __name__ == '__main__':
    unittest.main()
