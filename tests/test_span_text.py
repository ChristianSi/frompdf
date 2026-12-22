import unittest

from frompdf.page_records import Char, Span
from frompdf.span_text import span_text


def span(text: str, font_name: str = 'Times-Roman', unmapped: str = '') -> Span:
    """Build a span of the characters of text; those in unmapped are font codes."""
    chars: list[Char] = []
    for index, char in enumerate(text):
        record: Char = {
            'bbox': [5.0 * index, 0.0, 5.0 * index + 5.0, 10.0],
            'char': char,
            'rotation': 0.0,
            'font': {'name': font_name},
            'char_idx': index,
        }
        if char in unmapped:
            record['code'] = ord(char)
        chars.append(record)
    return {
        'bbox': [0.0, 0.0, 5.0 * len(text), 10.0],
        'text': text,
        'font': {'name': font_name},
        'chars': chars,
        'rotation': 0.0,
    }


class SpanTextTests(unittest.TestCase):
    def test_spaces_ligatures_and_line_ends_are_normalized(self) -> None:
        self.assertEqual(span_text(span('a\xa0ﬁne\r\n')), 'a fine\n')

    def test_line_end_hyphen_becomes_hyphen_and_line_break(self) -> None:
        self.assertEqual(span_text(span('ex\x02')), 'ex-\n')

    def test_control_and_private_use_characters_are_dropped(self) -> None:
        self.assertEqual(span_text(span('a\x00b\uf0b7c\td')), 'abc\td')

    def test_characters_outside_the_basic_multilingual_plane_are_kept(self) -> None:
        self.assertEqual(span_text(span('\U0001d443')), '\U0001d443')

    def test_control_codes_of_unmapped_glyphs_are_dropped(self) -> None:
        # Font code 2 is no line-end hyphen, nor code 10 a line end.
        self.assertEqual(span_text(span('a\x02b\nc', unmapped='\x02\n')), 'abc')

    def test_printable_codes_of_unmapped_glyphs_are_kept(self) -> None:
        self.assertEqual(span_text(span('lXm', 'LMMathExtension10-Regular', unmapped='lXm')), 'lXm')


class PrivateUseBulletTests(unittest.TestCase):
    def test_bullets_of_symbol_and_wingdings_fonts_are_kept(self) -> None:
        self.assertEqual(span_text(span('\uf0b7', 'ABCDEF+SymbolMT')), '•')
        self.assertEqual(span_text(span('\uf0a7 \uf0d8', 'Wingdings-Regular')), '▪ ➢')

    def test_other_private_use_characters_and_fonts_are_dropped(self) -> None:
        self.assertEqual(span_text(span('\uf0a7x', 'SymbolMT')), 'x')
        self.assertEqual(span_text(span('\uf0b7x', 'Times-Roman')), 'x')


if __name__ == '__main__':
    unittest.main()
