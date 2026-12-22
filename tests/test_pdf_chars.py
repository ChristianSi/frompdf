import unittest

from frompdf.pdf_chars import (
    REPLACEMENT_CHARACTER,
    RawChar,
    char_record,
    combine_code_units,
    display_box,
    ends_line,
    ends_word,
    record_ends_line,
)

# The UTF-16 code units of 𝑃 (U+1D443).
ITALIC_P = (0xD835, 0xDC43)


def raw_char(char: str, unmapped: bool = False) -> RawChar:
    return RawChar(char, ord(char), 0.0, [0.0, 0.0, 5.0, 10.0], 0, 7, unmapped)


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


if __name__ == '__main__':
    unittest.main()
