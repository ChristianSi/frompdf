import unittest

from frompdf.pdf_chars import (
    REPLACEMENT_CHARACTER,
    CharStyle,
    RawChar,
    StyleReader,
    alternative_mapping,
    char_record,
    combine_code_units,
    display_box,
    ends_line,
    ends_word,
    join_glyphs,
    record_ends_line,
)

# The UTF-16 code units of 𝑃 (U+1D443).
ITALIC_P = (0xD835, 0xDC43)


def raw_char(char: str, unmapped: bool = False) -> RawChar:
    return RawChar(char, ord(char), 0.0, [0.0, 0.0, 5.0, 10.0], 0, 7, unmapped)


def glyph_chars(glyphs: list[str]) -> list[RawChar]:
    """Return the characters of glyphs set side by side, as pdfium reports them.

    The characters of a glyph share its text object, origin, and box.
    """
    chars: list[RawChar] = []
    for number, glyph in enumerate(glyphs):
        box = [5.0 * number, 0.0, 5.0 * number + 5.0, 10.0]
        for char in glyph:
            key = (1, box[0], 8.0)
            chars.append(RawChar(char, ord(char), 0.0, list(box), 0, len(chars), glyph=key))
    return chars


class CountingStyleReader(StyleReader):
    """Gives each character it reads a size of its own and records which ones it read."""

    def __init__(self) -> None:
        super().__init__(None)
        self.read: list[int] = []

    def read_style(self, index: int) -> CharStyle:
        self.read.append(index)
        return CharStyle(0, float(index), 0.0)


class StyleReaderTests(unittest.TestCase):
    def test_glyphs_of_a_text_object_share_the_style_read_first(self) -> None:
        reader = CountingStyleReader()
        glyphs = [(1, 0.0, 8.0), (1, 5.0, 8.0), (2, 10.0, 8.0), (1, 15.0, 8.0)]

        styles = [reader.style(index, glyph) for index, glyph in enumerate(glyphs)]

        self.assertEqual([style.size for style in styles], [0.0, 0.0, 2.0, 0.0])
        self.assertEqual(reader.read, [0, 2])

    def test_characters_added_by_pdfium_are_read_one_by_one(self) -> None:
        reader = CountingStyleReader()
        glyphs = [(1, 0.0, 8.0), None, None, (1, 5.0, 8.0)]

        styles = [reader.style(index, glyph) for index, glyph in enumerate(glyphs)]

        self.assertEqual([style.size for style in styles], [0.0, 1.0, 2.0, 0.0])


class CombineCodeUnitsTests(unittest.TestCase):
    def test_surrogate_pair_is_combined(self) -> None:
        self.assertEqual(combine_code_units(*ITALIC_P), (0x1D443, 2))

    def test_lone_surrogates_are_replaced(self) -> None:
        # A broken Unicode mapping can report halves without their partner.
        self.assertEqual(combine_code_units(ITALIC_P[0], ord('a')), (REPLACEMENT_CHARACTER, 1))
        self.assertEqual(combine_code_units(ITALIC_P[0], None), (REPLACEMENT_CHARACTER, 1))
        self.assertEqual(combine_code_units(ITALIC_P[1], ITALIC_P[0]), (REPLACEMENT_CHARACTER, 1))

    def test_other_characters_are_kept(self) -> None:
        self.assertEqual(combine_code_units(ord('a'), None), (ord('a'), 1))
        self.assertEqual(combine_code_units(ord('a'), ITALIC_P[1]), (ord('a'), 1))


class DisplayBoxTests(unittest.TestCase):
    def test_box_is_measured_from_the_top_left_of_the_shown_page(self) -> None:
        page_bbox = [10.0, 20.0, 110.0, 220.0]
        box = (30.0, 50.0, 40.0, 60.0)

        self.assertEqual(display_box(box, page_bbox, 100, 200, 0), [20.0, 160.0, 30.0, 170.0])
        self.assertEqual(display_box(box, page_bbox, 100, 200, 90), [30.0, 20.0, 40.0, 30.0])
        self.assertEqual(display_box(box, page_bbox, 100, 200, 180), [70.0, 30.0, 80.0, 40.0])
        self.assertEqual(display_box(box, page_bbox, 100, 200, 270), [160.0, 70.0, 170.0, 80.0])


class UnmappedGlyphTests(unittest.TestCase):
    def test_hyphen_marks_and_line_feeds_end_lines_and_words(self) -> None:
        for char in ('\x02', '\n'):
            self.assertTrue(ends_line(raw_char(char)))
            self.assertTrue(ends_word(raw_char(char)))
            self.assertTrue(record_ends_line(char_record(raw_char(char), [{}])))
        self.assertFalse(ends_line(raw_char(' ')))
        self.assertTrue(ends_word(raw_char(' ')))

    def test_unmapped_glyphs_end_neither_lines_nor_words(self) -> None:
        for char in ('\x02', '\n', ' '):
            self.assertFalse(ends_line(raw_char(char, unmapped=True)))
            self.assertFalse(ends_word(raw_char(char, unmapped=True)))
            self.assertFalse(record_ends_line(char_record(raw_char(char, unmapped=True), [{}])))

    def test_records_of_unmapped_glyphs_keep_their_font_code(self) -> None:
        self.assertEqual(char_record(raw_char('\x03', unmapped=True), [{}]).get('code'), 3)
        self.assertNotIn('code', char_record(raw_char('a'), [{}]))


class AlternativeMappingTests(unittest.TestCase):
    def test_alternative_whitespace_stands_for_a_space(self) -> None:
        self.assertEqual(alternative_mapping(list('\t\r \xa0')), ' ')

    def test_alternative_dashes_stand_for_the_first_dash(self) -> None:
        self.assertEqual(alternative_mapping(list('-\xad‐')), '-')

    def test_math_symbol_with_variation_selector_stands_for_the_symbol(self) -> None:
        self.assertEqual(alternative_mapping(['∑', '\ufe00']), '∑')
        self.assertIsNone(alternative_mapping(['a', '\ufe00']))

    def test_ligature_letters_are_text(self) -> None:
        self.assertIsNone(alternative_mapping(list('ffi')))

    def test_repeated_dashes_are_text(self) -> None:
        self.assertIsNone(alternative_mapping(list('--')))

    def test_single_characters_are_text(self) -> None:
        self.assertIsNone(alternative_mapping([' ']))
        self.assertIsNone(alternative_mapping(['\xad']))


class JoinGlyphsTests(unittest.TestCase):
    def test_alternative_spaces_and_hyphens_become_one_character(self) -> None:
        chars = join_glyphs(glyph_chars(['n', 'o', 'n', '-\xad‐', 'c', '\t\r \xa0', 'o', 'k']))

        self.assertEqual(''.join(char.char for char in chars), 'non-c ok')
        self.assertEqual([char.box[0] for char in chars], [5.0 * n for n in range(8)])
        self.assertTrue(all(char.glyph_index is None for char in chars))

    def test_characters_of_ligatures_share_the_index_of_the_first(self) -> None:
        chars = join_glyphs(glyph_chars(['ffi', 'x']))

        self.assertEqual(''.join(char.char for char in chars), 'ffix')
        self.assertEqual([char.glyph_index for char in chars], [0, 0, 0, None])

    def test_characters_of_other_glyphs_or_added_by_pdfium_stay_apart(self) -> None:
        chars = glyph_chars([' ', '1'])
        # A space of no width at the origin of the next glyph.
        chars[1].glyph = chars[0].glyph
        chars.extend(RawChar(char, ord(char), 0.0, [10.0, 0.0, 10.0, 0.0], 0, 2) for char in '\r\n')

        joined = join_glyphs(chars)

        self.assertEqual(''.join(char.char for char in joined), ' 1\r\n')
        self.assertTrue(all(char.glyph_index is None for char in joined))


if __name__ == '__main__':
    unittest.main()
