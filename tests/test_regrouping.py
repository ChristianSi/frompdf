import unittest

from frompdf.regrouping import (
    continues_beside,
    is_beside_on_other_baseline,
    join_delimiter_pieces,
    numbers_equation,
    regroup_blocks,
    split_equation_numbers,
)
from frompdf.text_extraction import Block, Char, Line, Span


def char(text: str, box: list[float], index: int = 0) -> Char:
    return {'bbox': box, 'char': text, 'rotation': 0.0, 'font': {}, 'char_idx': index}


def span(text: str, box: list[float], index: int = 0) -> Span:
    chars = [char(letter, box, index + offset) for offset, letter in enumerate(text)]
    return {'text': text, 'bbox': box, 'font': {}, 'chars': chars, 'rotation': 0.0}


def text_line(text: str, box: list[float], index: int = 0) -> Line:
    return {'spans': [span(text, box, index)], 'bbox': box}


def text_block(*lines: Line) -> Block:
    boxes = [line['bbox'] for line in lines]
    box = [min(b[0] for b in boxes), min(b[1] for b in boxes)]
    box += [max(b[2] for b in boxes), max(b[3] for b in boxes)]
    return {'lines': list(lines), 'bbox': box}


def piece_line(piece: str, box: list[float]) -> Line:
    line = text_line(piece + '\r\n', box)
    for line_end in line['spans'][0]['chars'][1:]:
        line_end['bbox'] = [box[2], box[1], box[2], box[1]]
    return line


class DelimiterPieceTests(unittest.TestCase):
    def test_stacked_pieces_become_one_span(self) -> None:
        upper, lower = piece_line('⎧', [0, 0, 8, 10]), piece_line('⎩', [0, 10, 8, 20])

        (line,) = join_delimiter_pieces([upper, lower])

        self.assertEqual([span['text'] for span in line['spans']], ['⎧⎩\r\n'])
        self.assertEqual(line['bbox'], [0, 0, 8, 20])

    def test_line_break_in_a_font_of_its_own_is_dropped(self) -> None:
        upper, lower = text_line('⎧', [0, 0, 8, 10]), text_line('⎩', [0, 10, 8, 20])
        line_end = span('\r\n', [8, 5, 8, 5])
        line_end['font'] = {'name': 'other'}
        upper['spans'].append(line_end)

        (line,) = join_delimiter_pieces([upper, lower])

        self.assertEqual([span['text'] for span in line['spans']], ['⎧⎩'])

    def test_pieces_side_by_side_or_other_characters_stay_apart(self) -> None:
        upper = piece_line('⎧', [0, 0, 8, 10])

        self.assertEqual(len(join_delimiter_pieces([upper, piece_line('⎩', [20, 0, 28, 10])])), 2)
        upper = piece_line('⎧', [0, 0, 8, 10])
        self.assertEqual(len(join_delimiter_pieces([upper, text_line('x', [0, 10, 8, 20])])), 2)


class LineSplittingTests(unittest.TestCase):
    def test_span_far_beside_a_line_on_another_baseline_starts_a_line(self) -> None:
        line = text_line('AP + AR', [0, 107, 47, 117])

        self.assertTrue(is_beside_on_other_baseline(line, span('(3)', [85, 100, 98, 110])))
        # Close beside, as a superscript, or on the same baseline, it continues the line.
        self.assertFalse(is_beside_on_other_baseline(line, span('2', [48, 100, 52, 107])))
        self.assertFalse(is_beside_on_other_baseline(line, span('(3)', [85, 107, 98, 117])))
        # Other text is left alone, as glyph boxes shift between fonts.
        self.assertFalse(is_beside_on_other_baseline(line, span('— a', [85, 100, 98, 110])))

    def test_equation_number_is_split_off(self) -> None:
        number = span('(3)', [85, 100, 98, 110])
        line = text_line('AP + AR', [0, 107, 47, 117])
        line['spans'].append(number)

        first, second = split_equation_numbers([line])

        self.assertEqual(first['bbox'], [0, 107, 47, 117])
        self.assertEqual(second['spans'], [number])


class BlockGroupingTests(unittest.TestCase):
    def test_piece_beside_the_last_line_continues_the_block(self) -> None:
        row = text_block(text_line('P =', [0, 108, 20, 118]))
        numerator = text_line('a + b', [24, 100, 49, 110])
        denominator = text_line('c', [34, 115, 39, 125])

        self.assertTrue(continues_beside(row, numerator, denominator))

    def test_narrow_numerator_starts_where_its_denominator_starts(self) -> None:
        row = text_block(text_line('P =', [0, 108, 20, 118]))
        numerator = text_line('a', [40, 100, 45, 110])
        denominator = text_line('a + b + c', [24, 115, 69, 125])

        self.assertTrue(continues_beside(row, numerator, denominator))
        self.assertFalse(continues_beside(row, numerator, None))

    def test_next_column_beside_the_first_line_of_a_paragraph_starts_a_block(self) -> None:
        paragraph = text_block(
            *(text_line('text', [0, y, 200, y + 10]) for y in range(100, 200, 12))
        )
        next_column = text_line('more text', [206, 100, 400, 110])

        self.assertFalse(continues_beside(paragraph, next_column, None))

    def test_equation_number_beside_a_block_belongs_to_it(self) -> None:
        equation = text_block(text_line('f(x) = a', [100, 100, 200, 110]))

        self.assertTrue(numbers_equation(equation, text_line('(1)', [400, 100, 412, 110])))
        self.assertFalse(numbers_equation(equation, text_line('(1)', [400, 130, 412, 140])))
        self.assertFalse(numbers_equation(equation, text_line('(a word)', [400, 100, 440, 110])))

    def test_blocks_are_regrouped_in_the_order_of_the_pdf(self) -> None:
        equation = text_block(text_line('f(x) = a', [100, 100, 200, 110], index=10))
        number = text_block(text_line('(1)', [400, 100, 412, 110], index=20))
        before = text_block(text_line('Text before', [100, 60, 300, 70], index=0))

        blocks = regroup_blocks([number, equation, before])

        self.assertEqual(len(blocks), 2)
        self.assertEqual([len(block['lines']) for block in blocks], [1, 2])


if __name__ == '__main__':
    unittest.main()
