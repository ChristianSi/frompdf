import unittest
from collections import Counter
from typing import cast

from frompdf.continuations import build_page_fragments, join_fragments
from frompdf.detached_scripts import merge_split_denominators
from frompdf.lines import iter_lines
from frompdf.models import PageNumber
from frompdf.page_records import Page
from frompdf.scripts import render_scripts


def record(text: str, x: float, top: float, size: float = 10.0, width: float = 5.0) -> dict:
    """Build a pdftext line of equally wide glyphs, starting at x with the given top edge."""
    chars = [
        {
            'char': char,
            'bbox': [x + index * width, top, x + (index + 1) * width, top + size * 0.9],
            'font': {'size': size},
            'rotation': 0,
        }
        for index, char in enumerate(text)
    ]
    return {
        'bbox': [x, top, x + len(text) * width, top + size * 0.9],
        'spans': [{'text': text, 'font': {'size': size}, 'chars': chars}],
    }


def flagged(*records: dict) -> list[tuple[str, bool]]:
    """Return the text and fraction flag of each line record of one page."""
    page = cast(Page, {'blocks': [{'lines': list(records)}]})
    return [(line.text, line.fraction_denominator) for line in iter_lines([page])]


def assembled(*records: dict) -> str:
    """Return the block text assembled from line records of one page."""
    page = cast(Page, {'blocks': [{'lines': list(records)}]})
    lines = iter_lines([page])
    fragments = build_page_fragments(lines, {1: PageNumber(1, None)}, Counter(), set(), set())
    return join_fragments(fragments).text


def fraction(numerator: str, denominator: str, following: str = 'of the samples') -> list[dict]:
    """Build text with an inline fraction of small, centered parts, then more text."""
    numerator_x = 60.0
    denominator_x = numerator_x + (len(numerator) - len(denominator)) * 2.5
    end = numerator_x + len(numerator) * 5
    return [
        record('even when <', 0, 100),
        record(numerator, numerator_x, 98, size=7.0),
        record(denominator, denominator_x, 105, size=7.0),
        record(following, end + 5, 100),
    ]


class FractionDetectionTests(unittest.TestCase):
    def test_centered_small_parts_form_a_fraction(self) -> None:
        self.assertEqual(
            [is_denominator for _, is_denominator in flagged(*fraction('1', '2'))],
            [False, False, True, False],
        )

    def test_numerator_may_end_a_record_of_larger_text(self) -> None:
        records = [
            record('n log ', 0, 100),
            record('n', 32.5, 105, size=7.0),
            record(')', 41, 100),
        ]
        # Append a small, raised numerator `ID` to the first record.
        numerator = record('ID', 30.0, 98, size=7.0)
        records[0]['spans'].extend(numerator['spans'])
        records[0]['bbox'] = [0.0, 98.0, 40.0, 109.0]

        self.assertEqual([is_denominator for _, is_denominator in flagged(*records)][1], True)

    def test_small_parts_keep_their_own_scripts(self) -> None:
        # The subscript of `ID_max` takes up more width than its base.
        base = record('ID', 60, 98, size=7.0)
        subscript = record('max', 70, 100.5, size=5.0)
        part = {
            'bbox': [60.0, 98.0, 85.0, 105.0],
            'spans': [*base['spans'], *subscript['spans']],
        }
        before = record('even when n log ', 0, 100, width=3.75)
        joined = {
            'bbox': [0.0, 98.0, 85.0, 109.0],
            'spans': [*before['spans'], *part['spans']],
        }
        below = record('n', 70, 105, size=7.0)
        after = record(') of', 86, 100)

        for name, numerator in (('separate', part), ('ending a record', joined)):
            with self.subTest(numerator=name):
                page = cast(Page, {'blocks': [{'lines': [numerator, below, after]}]})
                line = iter_lines([page])[0]
                self.assertTrue(render_scripts(line.text, line.ranges).endswith('ID<sub>max</sub>'))
                self.assertNotIn('<sup>', render_scripts(line.text, line.ranges))

    def test_small_denominator_keeps_its_own_scripts(self) -> None:
        records = fraction('1', 'IDmax')
        base = record('ID', 50, 105, size=7.0)
        subscript = record('max', 60, 107.5, size=5.0)
        records[2] = {
            'bbox': [50.0, 105.0, 75.0, 112.0],
            'spans': [*base['spans'], *subscript['spans']],
        }
        records[3] = record('of the samples', 80, 100)
        line = iter_lines([cast(Page, {'blocks': [{'lines': records}]})])[2]

        self.assertTrue(line.fraction_denominator)
        self.assertEqual(render_scripts(line.text, line.ranges), 'ID<sub>max</sub>')

    def test_left_aligned_stacked_scripts_are_no_fraction(self) -> None:
        base = record(', R', 0, 100)
        superscript = record('i', 15, 98, size=7.0, width=3.0)
        base['spans'].extend(superscript['spans'])
        base['bbox'][2] = 18.0
        subscript = record('∗', 15, 105, size=7.0, width=4.0)

        self.assertFalse(flagged(base, subscript, record(').', 19, 100))[1][1])

    def test_record_below_without_continuation_on_the_line_is_no_fraction(self) -> None:
        records = fraction('1', '2')
        records[3] = record('next line of text', 0, 112)

        self.assertFalse(flagged(*records)[2][1])

    def test_full_size_record_below_is_no_fraction(self) -> None:
        records = fraction('1', '2')
        records[2] = record('2', 60, 105)

        self.assertFalse(flagged(*records)[2][1])

    def test_full_size_parts_stacked_above_each_other_form_a_fraction(self) -> None:
        self.assertEqual(
            [is_denominator for _, is_denominator in flagged(*display_fraction())],
            [False, True, False],
        )

    def test_full_size_numerator_must_lie_above_the_denominator(self) -> None:
        self.assertFalse(flagged(*display_fraction(numerator_top=100))[1][1])


def stacked_fraction(numerator: str, denominator: str, numerator_x: float = 20.0) -> list[dict]:
    """Build `F =` in a line at the top 100, then a fraction of records above and below it.

    The denominator starts right after `F =`; the line continues after the fraction.
    """
    end = 20.0 + len(denominator) * 5
    return [
        record('F =', 0, 100),
        record(numerator, numerator_x, 92),
        record(denominator, 20, 108),
        record(', G = 1', max(end, numerator_x + len(numerator) * 5), 100),
    ]


def point_record(x: float, y: float) -> dict:
    """Build a whitespace record with a box of no size, as pdfium reports between words."""
    return {'bbox': [x, y, x, y], 'spans': [{'text': ' ', 'font': {'size': 1.0}, 'chars': []}]}


class StackedFractionTests(unittest.TestCase):
    def test_records_stacked_around_a_line_form_a_fraction_within_it(self) -> None:
        self.assertEqual(assembled(*stacked_fraction('|a b|', '|c d|')), 'F = |a b|/|c d|, G = 1')

    def test_compound_parts_are_parenthesized(self) -> None:
        self.assertEqual(
            assembled(*stacked_fraction('2 × p', 'p + q')), 'F = (2 × p)/(p + q), G = 1'
        )

    def test_narrow_numerator_centered_over_a_wide_denominator_joins_the_line(self) -> None:
        self.assertEqual(assembled(*stacked_fraction('x', 'abcde', 30.0)), 'F = x/abcde, G = 1')

    def test_records_not_centered_on_each_other_are_no_fraction(self) -> None:
        self.assertEqual(
            [flag for _, flag in flagged(*stacked_fraction('x', 'abcde', 20.0))],
            [False, False, False, False],
        )

    def test_words_between_whitespace_records_are_no_fraction(self) -> None:
        # The whitespace pdfium reports between words has boxes of no size.
        records = [point_record(10, 251), record('To', 12, 242), point_record(17, 254)]

        self.assertEqual([flag for _, flag in flagged(*records)], [False, False, False])


def display_fraction(numerator_top: float = 94) -> list[dict]:
    """Build `log(p/(1 − p))= x` in full size, the numerator raised above the denominator.

    The tall parenthesis before the numerator reaches below the denominator's top.
    """
    first = record('log(', 0, 100)
    first['spans'].extend(record('p', 25, numerator_top)['spans'])
    first['bbox'] = [0.0, numerator_top, 30.0, 109.0]
    return [first, record('1 − p', 15, 103), record(')= x', 41, 100)]


def positioned_span(
    text: str, x: float, top: float, size: float, height: float | None = None
) -> dict:
    """Build a span of glyphs 4 units wide, with a bbox, starting at x with the given top edge."""
    height = size * 0.9 if height is None else height
    chars = [
        {
            'char': char,
            'bbox': [x + index * 4, top, x + (index + 1) * 4, top + height],
            'font': {'size': size},
            'rotation': 0,
        }
        for index, char in enumerate(text)
    ]
    return {
        'text': text,
        'bbox': [x, top, x + len(text) * 4, top + height],
        'font': {'size': size},
        'chars': chars,
    }


def spans_record(*spans: dict) -> dict:
    """Build a pdftext line from positioned spans."""
    boxes = [span['bbox'] for span in spans]
    return {
        'bbox': [
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        ],
        'spans': list(spans),
    }


def rendered(*records: dict) -> str:
    """Return the block text, with scripts, assembled from line records of one page."""
    page = cast(Page, {'blocks': [{'lines': list(records)}]})
    merge_split_denominators([page])
    lines = iter_lines([page])
    fragments = build_page_fragments(lines, {1: PageNumber(1, None)}, Counter(), set(), set())
    value = join_fragments(fragments)
    return render_scripts(value.text, value.ranges)


def radical_fraction(gap: float = 0.0) -> list[dict]:
    """Build `= s/√(s²−f²). Then` as in lipics-64, with the denominator in three records."""
    return [
        spans_record(
            positioned_span('=', 0, 100, 10),
            positioned_span(' ', 4, 100, 10),
            positioned_span('√', 8, 100, 10, height=17),
            positioned_span(' ', 12, 100, 10),
            positioned_span('s', 18, 97, 7),
        ),
        spans_record(positioned_span('s', 12, 107, 7)),
        spans_record(
            positioned_span('2', 16 + gap, 106, 5), positioned_span('−f', 20 + gap, 107, 7)
        ),
        spans_record(positioned_span('2', 28 + gap, 106, 5)),
        spans_record(positioned_span('. Then', 33 + gap, 100, 10)),
    ]


def limits(shift: float = 0.0) -> list[dict]:
    """Build `PBA ≜ argmax` with two rows of limits centered below `argmax`, then its argument."""
    return [
        spans_record(positioned_span('PBA ≜ argmax', 0, 100, 10)),
        spans_record(
            positioned_span('r∈R', 28 + shift, 110, 7), positioned_span('s', 40 + shift, 109, 5)
        ),
        spans_record(
            positioned_span('x∈X', 28 + shift, 117, 7), positioned_span('n', 40 + shift, 116, 5)
        ),
        spans_record(positioned_span('P(x)', 50, 100, 10)),
    ]


class StackedMathTextTests(unittest.TestCase):
    def test_denominator_split_into_records_follows_its_radical(self) -> None:
        self.assertEqual(rendered(*radical_fraction()), '= s/√(s<sup>2</sup>−f<sup>2</sup>). Then')

    def test_denominator_pieces_apart_are_not_merged(self) -> None:
        self.assertIn('\n', rendered(*radical_fraction(gap=3.0)))

    def test_limits_below_the_last_word_become_its_subscript(self) -> None:
        self.assertEqual(
            rendered(*limits()), 'PBA ≜ argmax<sub>r∈R<sup>s</sup>, x∈X<sup>n</sup></sub> P(x)'
        )

    def test_records_off_center_below_the_last_word_are_no_limits(self) -> None:
        self.assertNotIn('<sub>', rendered(*limits(shift=4.0)))


class FractionTextTests(unittest.TestCase):
    def test_fraction_is_joined_with_a_slash_on_the_numerator_line(self) -> None:
        self.assertEqual(assembled(*fraction('1', '2')), 'even when < 1/2 of the samples')

    def test_compound_denominator_is_parenthesized(self) -> None:
        self.assertEqual(
            assembled(*fraction('s', '2s − f')), 'even when < s/(2s − f) of the samples'
        )

    def test_text_after_a_full_size_fraction_is_spaced_from_its_end(self) -> None:
        self.assertEqual(assembled(*display_fraction()), 'log(p/(1 − p))= x')

    def test_space_centering_a_narrow_numerator_is_dropped(self) -> None:
        records = display_fraction()
        # A space glyph between `(` and the numerator `p`, centered over `1 − p`.
        records[0]['spans'][1:] = record(' p', 20, 94)['spans']

        self.assertEqual(assembled(*records), 'log(p/(1 − p))= x')

    def test_space_before_a_fraction_apart_from_the_text_is_kept(self) -> None:
        first = record('f = ', 0, 100)
        first['spans'].extend(record('p', 30, 94)['spans'])
        first['bbox'] = [0.0, 94.0, 35.0, 109.0]
        records = [first, record('1 − p', 20, 103), record(' + x', 46, 100)]

        self.assertEqual(assembled(*records), 'f = p/(1 − p) + x')


if __name__ == '__main__':
    unittest.main()
