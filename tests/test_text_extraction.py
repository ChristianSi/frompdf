import unittest
from typing import cast

from frompdf.text_extraction import (
    REPLACEMENT_CHARACTER,
    Block,
    RawChar,
    decode_code_units,
    deduplicate_chars,
    sort_blocks,
    span_text,
)

# The UTF-16 code units of 𝑃 (U+1D443).
ITALIC_P = (0xD835, 0xDC43)


def raw_chars(text: str, x: float = 0.0, font_id: int = 0) -> list[RawChar]:
    """Return characters set side by side, 5 points wide, with consecutive indices."""
    return [
        RawChar(
            char,
            ord(char),
            0.0,
            [x + 5.0 * index, 10.0, x + 5.0 * index + 5.0, 20.0],
            font_id,
            index,
        )
        for index, char in enumerate(text)
    ]


def block(x: float, y: float) -> Block:
    return cast(Block, {'lines': [], 'bbox': [x, y, x + 10.0, y + 10.0]})


class DecodeCodeUnitsTests(unittest.TestCase):
    def test_surrogate_pair_is_combined(self) -> None:
        self.assertEqual(decode_code_units(*ITALIC_P), (0x1D443, 2))

    def test_lone_surrogates_are_replaced(self) -> None:
        # A broken Unicode mapping can report halves without their partner.
        self.assertEqual(decode_code_units(ITALIC_P[0], ord('a')), (REPLACEMENT_CHARACTER, 1))
        self.assertEqual(decode_code_units(ITALIC_P[0], None), (REPLACEMENT_CHARACTER, 1))
        self.assertEqual(decode_code_units(ITALIC_P[1], ITALIC_P[0]), (REPLACEMENT_CHARACTER, 1))

    def test_other_characters_are_kept(self) -> None:
        self.assertEqual(decode_code_units(ord('a'), None), (ord('a'), 1))
        self.assertEqual(decode_code_units(ord('a'), ITALIC_P[1]), (ord('a'), 1))


class SpanTextTests(unittest.TestCase):
    def test_spaces_ligatures_and_line_ends_are_normalized(self) -> None:
        self.assertEqual(span_text('a\xa0ﬁne\r\n'), 'a fine\n')

    def test_line_end_hyphen_becomes_hyphen_and_line_break(self) -> None:
        self.assertEqual(span_text('ex\x02'), 'ex-\n')

    def test_control_and_private_use_characters_are_dropped(self) -> None:
        self.assertEqual(span_text('a\x00bc\td'), 'abc\td')

    def test_characters_outside_the_basic_multilingual_plane_are_kept(self) -> None:
        self.assertEqual(span_text('\U0001d443'), '\U0001d443')


class DeduplicateCharsTests(unittest.TestCase):
    def test_word_drawn_twice_at_the_same_place_is_dropped(self) -> None:
        chars = [*raw_chars('bold '), *raw_chars('bold ')]

        self.assertEqual(''.join(char.char for char in deduplicate_chars(chars)), 'bold ')

    def test_same_word_elsewhere_or_in_another_font_is_kept(self) -> None:
        chars = [*raw_chars('word '), *raw_chars('word ', x=50.0), *raw_chars('word ', font_id=1)]

        self.assertEqual(len(deduplicate_chars(chars)), 15)


class SortBlocksTests(unittest.TestCase):
    def test_blocks_are_sorted_top_to_bottom_then_left_to_right(self) -> None:
        right, left, below = block(100.0, 10.0), block(0.0, 10.2), block(0.0, 30.0)

        self.assertEqual(sort_blocks([below, right, left]), [left, right, below])


if __name__ == '__main__':
    unittest.main()
