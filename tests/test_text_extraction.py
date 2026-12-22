import unittest
from typing import cast

from frompdf.page_records import Block
from frompdf.pdf_chars import RawChar
from frompdf.text_extraction import deduplicate_chars, group_lines, group_spans, sort_blocks


def raw_chars(text: str, x: float = 0.0, font_id: int = 0) -> list[RawChar]:
    """Return characters set side by side, 5 points wide, with consecutive indices."""
    return [
        RawChar(char, ord(char), 0.0, [x + 5.0 * i, 10.0, x + 5.0 * i + 5.0, 20.0], font_id, i)
        for i, char in enumerate(text)
    ]


def block(x: float, y: float) -> Block:
    return cast(Block, {'lines': [], 'bbox': [x, y, x + 10.0, y + 10.0]})


class LineEndTests(unittest.TestCase):
    def lines(self, chars: list[RawChar]) -> list[str]:
        spans = group_spans(chars, [{'name': 'Times-Roman'}])
        return [''.join(span['text'] for span in line['spans']) for line in group_lines(spans)]

    def test_line_ends_after_line_end_hyphen(self) -> None:
        self.assertEqual(self.lines(raw_chars('ex\x02ample')), ['ex\x02', 'ample'])

    def test_unmapped_glyph_with_font_code_2_continues_the_line(self) -> None:
        chars = raw_chars('a\x02b')
        chars[1].unmapped = True

        self.assertEqual(self.lines(chars), ['a\x02b'])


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
