import ctypes
import math
import tempfile
import unittest
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast

import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageDraw, ImageFont

from frompdf.ocr_models import InkLine, OcrLine, Placement, Scan
from frompdf.ocr_scan import (
    clear_scan_borders,
    dense_band,
    ends_with_dash,
    find_scan_rules,
    ink_runs,
    letter_kind,
    line_end_hyphen,
    long_row_runs,
    measure_line,
)
from frompdf.ocr_sizes import (
    assign_sizes,
    defer_closing_capital_heights,
    estimate_size,
    group_sizes,
    has_implausible_size,
    is_misplaced,
    remeasure,
    typical_placements,
)
from frompdf.ocr_text import (
    drop_bold,
    drop_lines_beyond_edges,
    ink_right_bound,
    is_upright,
    mark_soft_hyphen,
    regular_font_name,
    repair_ocr_text_layers,
    rewrite_line,
    split_joined_lines,
    typical_char,
    visible_line_chars,
)
from frompdf.ocr_words import (
    find_missing_spaces,
    find_spurious_spaces,
    has_raised_mark,
    ink_words,
    insert_spaces,
    is_note_reference,
    match_line_words,
    match_words,
    remove_chars,
    sets_letters_apart,
    shows_raised_mark,
    text_units,
)
from frompdf.page_records import Char as PdfTextChar
from frompdf.page_records import Line as PdfTextLine
from frompdf.page_records import Page
from frompdf.page_records import Span as PdfTextSpan
from frompdf.text_extraction import extract_pages

# Synthetic scans have 4 pixels per point.
SCALE = 4.0


def blank(width: float = 300.0, height: float = 100.0) -> np.ndarray:
    """Return an empty scan of a size in points."""
    return np.zeros((round(height * SCALE), round(width * SCALE)), dtype=bool)


def ink(scan: np.ndarray, x1: float, y1: float, x2: float, y2: float) -> None:
    """Ink a box given in points."""
    scan[round(y1 * SCALE) : round(y2 * SCALE), round(x1 * SCALE) : round(x2 * SCALE)] = True


def write_word(
    scan: np.ndarray, x: float, baseline: float, letters: str, em: float = 10.0
) -> float:
    """Ink letters as blocks of a 10 pt face, returning where the word ends.

    `x` stands for a lowercase letter, `l` for one with an ascender, `p` for
    one with a descender, and `-` for a hyphen.
    """
    for letter in letters:
        if letter == '-':
            ink(scan, x, baseline - 0.3 * em, x + 0.3 * em, baseline - 0.2 * em)
            x += 0.35 * em
            continue
        top = baseline - (0.7 if letter == 'l' else 0.5) * em
        bottom = baseline + (0.2 if letter == 'p' else 0.0) * em
        ink(scan, x, top, x + 0.4 * em, bottom)
        x += 0.5 * em
    return x


class LetterKindTests(unittest.TestCase):
    def test_tells_lowercase_capitals_and_mixed_lines(self) -> None:
        self.assertEqual(letter_kind('the ancient Egyptians used'), 'x')
        self.assertEqual(letter_kind('NOTES'), 'cap')
        self.assertEqual(letter_kind('405–414.'), 'cap')
        self.assertEqual(letter_kind('GM 114 (1990):35-42, and E.'), 'mixed')
        self.assertEqual(letter_kind('—'), 'mixed')


class InkRunTests(unittest.TestCase):
    def test_joins_runs_across_small_gaps_only(self) -> None:
        columns = np.array([0, 1, 1, 0, 1, 0, 0, 0, 1, 1], dtype=bool)

        self.assertEqual(ink_runs(columns, 1), [(1, 4), (8, 9)])
        self.assertEqual(ink_runs(columns, 3), [(1, 9)])
        self.assertEqual(ink_runs(np.zeros(4, dtype=bool), 1), [])

    def test_finds_long_runs_along_rows_up_to_the_edges(self) -> None:
        ink = np.array(
            [
                [1, 1, 1, 0, 1, 1, 0, 0],
                [0, 0, 0, 0, 0, 0, 0, 0],
                [0, 1, 1, 1, 1, 0, 1, 1],
                [1, 1, 0, 1, 1, 1, 1, 1],
            ],
            dtype=bool,
        )

        self.assertEqual(long_row_runs(ink, 3), [(0, 0, 2), (2, 1, 4), (3, 3, 7)])
        self.assertEqual(long_row_runs(ink, 9), [])


class DenseBandTests(unittest.TestCase):
    def test_finds_x_height_below_frequent_ascenders(self) -> None:
        # Rows 0-9 hold ascenders only, rows 10-29 all letters, rows 30-34
        # descenders.
        profile = np.array([0.0] * 5 + [40.0] * 10 + [100.0] * 20 + [10.0] * 5 + [0.0] * 5)

        band = dense_band(profile, 25, 44, 40)

        assert band is not None
        self.assertAlmostEqual(band[0], 15.0, delta=1.0)
        self.assertAlmostEqual(band[1], 35.0, delta=1.0)

    def test_baseline_of_digits_lies_below_a_denser_dash(self) -> None:
        # A dash fills rows 20-23 more densely than the digits around it.
        profile = np.array([0.0] * 5 + [30.0] * 15 + [60.0] * 4 + [30.0] * 6 + [0.0] * 6)

        band = dense_band(profile, 15, 35, 40, capitals=True)

        assert band is not None
        self.assertAlmostEqual(band[0], 5.0, delta=1.0)
        self.assertAlmostEqual(band[1], 30.0, delta=1.0)


class ScanRuleTests(unittest.TestCase):
    def test_finds_a_printed_rule_also_where_skewed(self) -> None:
        scan = blank()
        ink(scan, 20.0, 30.0, 120.0, 30.5)
        # A skewed rule descends by a quarter point every 25 points.
        for step in range(8):
            x = 150.0 + step * 12.5
            ink(scan, x, 60.0 + step * 0.25, x + 12.5, 60.5 + step * 0.25)

        rules = find_scan_rules(Scan(scan, SCALE))

        self.assertEqual(len(rules), 2)
        self.assertTrue(all(rule.horizontal for rule in rules))
        self.assertAlmostEqual(rules[0].position, 30.25, delta=0.3)
        self.assertAlmostEqual(rules[0].start, 20.0, delta=0.3)
        self.assertAlmostEqual(rules[0].end, 120.0, delta=0.3)
        self.assertAlmostEqual(rules[1].start, 150.0, delta=0.3)
        self.assertAlmostEqual(rules[1].end, 250.0, delta=0.3)

    def test_rejects_short_rules_text_and_underlined_words(self) -> None:
        scan = blank()
        ink(scan, 10.0, 20.0, 25.0, 20.5)
        # Letters running together, as in a dark scan.
        ink(scan, 40.0, 45.0, 140.0, 50.0)
        end = write_word(scan, 160.0, 80.0, 'xlxxlxxpxlxxlxxx')
        ink(scan, 160.0, 80.5, end, 81.0)

        self.assertEqual(find_scan_rules(Scan(scan, SCALE)), [])


class LineEndHyphenTests(unittest.TestCase):
    def hyphen(self, scan: np.ndarray, x2: float) -> float | None:
        return line_end_hyphen(Scan(scan, SCALE), 0.0, x2, 50.0, 10.0)

    def test_finds_a_hyphen_ending_a_line(self) -> None:
        scan = blank()
        end = write_word(scan, 10.0, 50.0, 'xlxx-')

        self.assertAlmostEqual(self.hyphen(scan, end) or 0.0, end - 3.5, delta=0.5)

    def test_finds_a_hyphen_below_an_overhanging_letter(self) -> None:
        scan = blank()
        end = write_word(scan, 10.0, 50.0, 'xlx-')
        # The arm of an `f` reaches over the hyphen above the x-height.
        ink(scan, end - 5.0, 43.0, end - 2.0, 45.0)

        self.assertIsNotNone(self.hyphen(scan, end))

    def test_rejects_letters_periods_and_marks_above_a_hyphen(self) -> None:
        letters = blank()
        letters_end = write_word(letters, 10.0, 50.0, 'xlxp')
        period = blank()
        period_end = write_word(period, 10.0, 50.0, 'xlx')
        ink(period, period_end, 49.0, period_end + 1.0, 50.0)
        quote = blank()
        quote_end = write_word(quote, 10.0, 50.0, 'xlx-')
        ink(quote, quote_end + 0.5, 43.0, quote_end + 1.5, 45.0)

        self.assertIsNone(self.hyphen(letters, letters_end))
        self.assertIsNone(self.hyphen(period, period_end + 1.0))
        self.assertIsNone(self.hyphen(quote, quote_end + 1.5))


class MeasureLineTests(unittest.TestCase):
    def test_takes_line_ends_from_the_ink_not_the_text_layer(self) -> None:
        scan = blank()
        x = 20.0
        for word in ('xlx', 'pxxl', 'xx', 'lxpx-'):
            x = write_word(scan, x, 50.0, word) + 3.0
        # The hyphen ends half a point before the advance past it.
        end = x - 3.5
        # The text layer starts the line 2 points right of its ink and ends
        # it 40 points beyond, with its origin below the descenders.
        line = measure_line(
            Scan(scan, SCALE), 'the ancient Egyp', (22.0, 41.0, end + 40.0, 54.0), 52.0, 9.0, 300.0
        )

        assert line is not None
        self.assertAlmostEqual(line.x1, 20.0, delta=0.3)
        self.assertAlmostEqual(line.x2, end, delta=0.3)
        self.assertAlmostEqual(line.baseline, 50.0, delta=0.3)
        # Smoothing blurs the sharp edges of synthetic letters a little;
        # sizes only need to compare with those of other lines.
        self.assertAlmostEqual(line.em, 10.0, delta=1.0)

    def test_ends_before_the_next_column_and_at_a_gutter(self) -> None:
        scan = blank()
        left_end = write_word(scan, 20.0, 50.0, 'xxlxxlxx')
        write_word(scan, left_end + 4.0, 50.0, 'xxlxx')
        right_column = blank()
        write_word(right_column, 20.0, 50.0, 'xxlxxlxx')
        write_word(right_column, 120.0, 50.0, 'xxlxx')

        bounded = measure_line(
            Scan(scan, SCALE), 'the ancient', (20.0, 41.0, 200.0, 54.0), 50.0, 9.0, left_end + 2.0
        )
        gutter = measure_line(
            Scan(right_column, SCALE), 'the ancient', (20.0, 41.0, 200.0, 54.0), 50.0, 9.0, 300.0
        )

        assert bounded is not None and gutter is not None
        self.assertAlmostEqual(bounded.x2, left_end - 1.0, delta=0.3)
        self.assertAlmostEqual(gutter.x2, left_end - 1.0, delta=0.3)

    def test_ends_before_a_shifted_line_across_a_narrow_gutter(self) -> None:
        # The gutter is narrower than the gaps within a line may be, and the
        # columns are shifted against each other by more than half a line.
        scan = blank()
        left_end = write_word(scan, 20.0, 50.0, 'xxlxxlxx')
        write_word(scan, left_end + 12.0, 55.0, 'xxlxxlxx')
        box = (20.0, 41.0, left_end + 2.0, 50.0)
        next_box = (left_end + 12.0, 47.0, left_end + 52.0, 56.0)

        ends = []
        for boxes in ([box], [box, next_box]):
            bound = ink_right_bound(box, 9.0, boxes, 300.0)
            line = measure_line(Scan(scan, SCALE), 'the ancient', box, 50.0, 9.0, bound)
            assert line is not None
            ends.append(line.x2)

        self.assertGreater(ends[0], next_box[0])
        self.assertAlmostEqual(ends[1], left_end - 1.0, delta=0.3)

    def test_only_lines_beside_a_line_bound_its_ink(self) -> None:
        box = (20.0, 40.0, 100.0, 50.0)
        for name, other, expected in (
            ('same visual line within the box', (80.0, 41.0, 150.0, 51.0), 70.0),
            ('little overlap right of the box', (110.0, 49.0, 150.0, 59.0), 100.0),
            ('little overlap within the box', (80.0, 49.0, 150.0, 59.0), 300.0),
            ('below the line', (110.0, 50.0, 150.0, 60.0), 300.0),
            ('left of the line', (0.0, 40.0, 15.0, 50.0), 300.0),
        ):
            with self.subTest(name):
                self.assertEqual(ink_right_bound(box, 10.0, [box, other], 300.0), expected)

    def test_continues_across_sentence_spaces_wider_than_its_ocr_size_allows(self) -> None:
        # The text layer sets the line at the height of its letters, 7 points,
        # while the ink shows 10 point type, with a sentence space of 12 points
        # and a gap of 20 points before the next column.
        scan = blank()
        sentence_end = write_word(scan, 20.0, 50.0, 'xxlxx.')
        line_end = write_word(scan, sentence_end - 1.0 + 12.0, 50.0, 'xlxx')
        write_word(scan, line_end - 1.0 + 20.0, 50.0, 'xxlx')

        line = measure_line(
            Scan(scan, SCALE), 'than. The', (20.0, 43.0, 200.0, 52.0), 50.0, 7.0, 300.0
        )

        assert line is not None
        self.assertAlmostEqual(line.x2, line_end - 1.0, delta=0.3)

    def test_without_ink_there_is_no_measurement(self) -> None:
        self.assertIsNone(
            measure_line(Scan(blank(), SCALE), 'text', (20.0, 41.0, 80.0, 54.0), 50.0, 9.0, 300.0)
        )


class GroupSizeTests(unittest.TestCase):
    def test_groups_sizes_around_the_most_common_ones(self) -> None:
        sizes = [(10.0, 5), (10.5, 3), (9.4, 2), (8.0, 2), (8.3, 2), (12.5, 1)]

        self.assertEqual(group_sizes(sizes), [10.0, 10.0, 10.0, 8.0, 8.0, 12.5])
        self.assertEqual(group_sizes([]), [])


def ocr_line(
    origin: float,
    baseline: float,
    em: float = 11.5,
    ocr_size: float = 10.0,
    kind: str = 'x',
    block_index: int = 0,
    measured: bool = True,
) -> OcrLine:
    """Return a line of a text layer from 20 to 200 points with its measurement."""
    ink_line = InkLine(20.0, 200.0, baseline, em, em * 0.5 if measured else None, kind, None)
    return OcrLine(
        0,
        block_index,
        {'bbox': [20.0, origin - ocr_size, 200.0, origin], 'spans': []},
        [],
        30,
        ink_line,
        'the ancient Egyptians used',
        (20.0, origin - ocr_size, 200.0, origin),
        origin,
        ocr_size,
        300.0,
    )


class PlacementTests(unittest.TestCase):
    def test_typical_placement_is_the_median_of_each_kind_with_enough_lines(self) -> None:
        # Lowercase lines lie 0.35 sizes above their origins, three are
        # misplaced on the next line; too few lines of capitals are known.
        lines = [ocr_line(100.0 + 20 * index, 96.5 + 20 * index) for index in range(10)]
        lines += [ocr_line(400.0 + 20 * index, 405.0 + 20 * index) for index in range(3)]
        lines += [ocr_line(500.0, 500.0, kind='cap') for _ in range(3)]

        placements = typical_placements(lines)

        self.assertEqual(set(placements), {'x'})
        self.assertAlmostEqual(placements['x'].offset, -0.35)
        self.assertAlmostEqual(placements['x'].scale or 0.0, 1.15)

    def test_finds_misplaced_baselines_and_implausible_sizes(self) -> None:
        placements = {'x': Placement(-0.35, 1.15)}

        # A baseline on the next line is misplaced, one scattered by a
        # quarter of the size is not.
        self.assertTrue(is_misplaced(ocr_line(100.0, 105.0), placements))
        self.assertFalse(is_misplaced(ocr_line(100.0, 94.0), placements))
        # A baseline above its typical placement is not the next line's.
        self.assertFalse(is_misplaced(ocr_line(100.0, 91.0), placements))
        # Lines of a kind without a typical placement are not judged.
        self.assertFalse(is_misplaced(ocr_line(100.0, 105.0, kind='cap'), placements))
        # A height misled by quotation marks is implausible, a size off by a
        # tenth or one not told by the letters is not.
        self.assertTrue(has_implausible_size(ocr_line(100.0, 96.5, em=20.4), placements))
        self.assertTrue(has_implausible_size(ocr_line(100.0, 96.5, em=5.4), placements))
        self.assertFalse(has_implausible_size(ocr_line(100.0, 96.5, em=12.6), placements))
        self.assertFalse(
            has_implausible_size(ocr_line(100.0, 96.5, em=20.4, measured=False), placements)
        )


def two_printed_lines() -> np.ndarray:
    """Return a scan of two lines of words, with baselines at 50 and 66 points."""
    scan = blank()
    x = 20.0
    for word in ('xlx', 'pxxl', 'xx', 'lxpx'):
        x = write_word(scan, x, 50.0, word) + 3.0
    x = 20.0
    for word in ('lxx', 'xxlp', 'xlx'):
        x = write_word(scan, x, 66.0, word) + 3.0
    return scan


class RemeasureTests(unittest.TestCase):
    def test_measures_a_misplaced_line_where_its_placement_expects_it(self) -> None:
        # The text layer puts the first line so low that its baseline was
        # taken from the second one.
        line = ocr_line(54.0, 66.0)

        remeasure(Scan(two_printed_lines(), SCALE), line, Placement(-0.4, 1.0))

        self.assertAlmostEqual(line.ink.baseline, 50.0, delta=0.3)
        self.assertAlmostEqual(line.ink.x1, 20.0, delta=0.3)
        self.assertFalse(line.estimated)

    def test_finds_a_line_set_far_too_low_above_its_expected_baseline(self) -> None:
        # As where pdftext joined it with the next line, the text layer puts
        # the first line 0.7 sizes lower than its typical placement.
        line = ocr_line(61.0, 66.0)

        remeasure(Scan(two_printed_lines(), SCALE), line, Placement(-0.4, 1.0))

        self.assertAlmostEqual(line.ink.baseline, 50.0, delta=0.3)
        self.assertFalse(line.estimated)

    def test_places_a_line_without_ink_where_its_placement_expects_it(self) -> None:
        line = ocr_line(54.0, 66.0)

        remeasure(Scan(blank(), SCALE), line, Placement(-0.4, 1.15))

        self.assertAlmostEqual(line.ink.baseline, 50.0)
        self.assertEqual((line.ink.x1, line.ink.x2), (20.0, 200.0))
        self.assertAlmostEqual(line.ink.em, 11.5)
        self.assertIsNone(line.ink.height)
        self.assertTrue(line.estimated)


class AssignSizeTests(unittest.TestCase):
    def test_estimated_sizes_take_the_nearest_common_size_not_their_blocks(self) -> None:
        # The last body line shares its block with notes set in a smaller size.
        body = [ocr_line(100.0 + 15 * index, 96.5 + 15 * index, em=11.3) for index in range(4)]
        notes = [
            ocr_line(200.0 + 12 * index, 197.0 + 12 * index, em=9.7, ocr_size=8.0, block_index=1)
            for index in range(4)
        ]
        estimated = ocr_line(180.0, 176.5, em=20.4, block_index=1)
        unmeasured = ocr_line(250.0, 247.0, em=9.0, ocr_size=8.0, block_index=1, measured=False)
        estimate_size(estimated, Placement(-0.35, 1.15))

        assign_sizes([*body, *notes, estimated, unmeasured])

        self.assertEqual(estimated.size, 11.3)
        self.assertEqual(unmeasured.size, 9.7)


class ClosingCapitalTests(unittest.TestCase):
    def test_a_closing_line_of_digits_takes_the_size_of_its_block(self) -> None:
        entry = [ocr_line(100.0 + 12 * index, 97.0 + 12 * index) for index in range(3)]
        year = ocr_line(136.0, 133.0, em=12.9, kind='cap')
        table = [
            ocr_line(200.0, 197.0, block_index=1),
            ocr_line(212.0, 209.0, em=12.9, kind='cap', block_index=1),
            ocr_line(224.0, 221.0, em=12.9, kind='cap', block_index=1),
        ]
        smaller = ocr_line(300.0, 297.0, block_index=2)
        note = ocr_line(312.0, 309.0, em=12.9, ocr_size=7.0, kind='cap', block_index=2)

        defer_closing_capital_heights([*entry, year, *table, smaller, note])
        assign_sizes([*entry, year])

        self.assertIsNone(year.ink.height)
        self.assertEqual(year.size, 11.5)
        # Lines of capitals below other capitals, or in another OCR size, keep
        # their heights.
        self.assertIsNotNone(table[2].ink.height)
        self.assertIsNotNone(note.ink.height)


def chars_line(*words: tuple[str, float], size: float = 10.0) -> PdfTextLine:
    """Return a line of a text layer with words starting at x, 0.5 em per character."""
    chars: list[dict[str, object]] = []
    text = ''
    for index, (word, x) in enumerate(words):
        if index:
            previous = chars[-1]['bbox']
            assert isinstance(previous, list)
            chars.append({'char': ' ', 'bbox': [previous[2], 40.0, x, 50.0]})
            text += ' '
        for char in word:
            chars.append({'char': char, 'bbox': [x, 40.0, x + 0.5 * size, 50.0]})
            x += 0.5 * size
        text += word
    return cast(PdfTextLine, {'spans': [{'text': text, 'chars': chars}]})


def ink_line(x1: float, x2: float, em: float = 10.0) -> InkLine:
    """Return the measurement of a lowercase line with its baseline at 50 points."""
    return InkLine(x1, x2, 50.0, em, em * 0.5, 'x', None)


class ScanBorderTests(unittest.TestCase):
    def test_clears_a_dark_band_along_the_edge_and_the_ink_running_on_from_it(self) -> None:
        scan = blank()
        line_end = write_word(scan, 20.0, 50.0, 'xxlxxlxx')
        # A band along the right edge, a point wider at its foot.
        ink(scan, 298.0, 0.0, 300.0, 100.0)
        ink(scan, 297.0, 97.0, 298.0, 100.0)

        clear_scan_borders(scan, SCALE)

        self.assertFalse(scan[:, round(296.0 * SCALE) :].any())
        self.assertTrue(scan[:, : round(line_end * SCALE)].any())

    def test_clears_a_shadow_along_part_of_the_edge(self) -> None:
        scan = blank()
        ink(scan, 0.0, 10.0, 1.5, 25.0)

        clear_scan_borders(scan, SCALE)

        self.assertFalse(scan.any())

    def test_keeps_text_near_the_edge_without_a_band(self) -> None:
        scan = blank()
        write_word(scan, 2.0, 50.0, 'xxlxx')
        expected = scan.copy()

        clear_scan_borders(scan, SCALE)

        np.testing.assert_array_equal(scan, expected)

    def test_keeps_a_band_running_into_the_text_without_a_margin(self) -> None:
        # A picture reaching the edge, as a column of dark pixels as wide as
        # a border may be, is no band.
        scan = blank()
        ink(scan, 0.0, 0.0, 40.0, 100.0)
        expected = scan.copy()

        clear_scan_borders(scan, SCALE)

        np.testing.assert_array_equal(scan, expected)


class EdgeLineTests(unittest.TestCase):
    def test_drops_lines_beyond_the_top_bottom_or_left_edge(self) -> None:
        def text_line(text: str, bbox: list[float]) -> PdfTextLine:
            return cast(PdfTextLine, {'bbox': bbox, 'spans': [{'text': text, 'chars': []}]})

        lines = [
            text_line('—', [290.0, -15.0, 370.0, 4.0]),
            text_line('!', [160.0, -1.0, 170.0, 1.0]),
            text_line('I', [0.0, 580.0, 4.0, 590.0]),
            text_line(':', [-2.0, 300.0, 3.0, 310.0]),
            text_line('substitute font running past the right edge', [20.0, 100.0, 380.0, 110.0]),
            text_line('ordinary text', [20.0, 120.0, 300.0, 130.0]),
        ]
        page = cast(Page, {'width': 357, 'height': 584, 'blocks': [{'lines': lines}]})

        drop_lines_beyond_edges(page)

        self.assertEqual(
            [line['spans'][0]['text'] for line in page['blocks'][0]['lines']],
            ['substitute font running past the right edge', 'ordinary text'],
        )


class RewriteLineTests(unittest.TestCase):
    def test_keeps_spaces_and_line_ends_within_the_ink(self) -> None:
        # The text layer sets two words from 20 to 80 points, with a space
        # and a line end far beyond them, while the ink spans 20 to 140.
        line = chars_line(('ancient', 20.0), ('Egypt', 50.0))
        chars = line['spans'][0]['chars']
        chars.append(cast(PdfTextChar, {'char': ' ', 'bbox': [80.0, 40.0, 95.0, 50.0]}))
        chars.append(cast(PdfTextChar, {'char': '\n', 'bbox': [95.0, 40.0, 95.0, 50.0]}))
        visible = [char for char in chars if char['char'].strip()]
        ocr = replace(ocr_line(50.0, 50.0, em=10.0), line=line, chars=visible)
        ocr.ink = ink_line(20.0, 140.0)

        rewrite_line(ocr)

        self.assertAlmostEqual(visible[0]['bbox'][0], 20.0)
        self.assertAlmostEqual(visible[-1]['bbox'][2], 140.0)
        # The space between the words keeps its place between them.
        self.assertAlmostEqual(chars[7]['bbox'][0], visible[6]['bbox'][2])
        self.assertEqual([char['bbox'][0] for char in chars[-2:]], [140.0, 140.0])
        self.assertAlmostEqual(line['bbox'][2], 140.0)


class SpuriousSpaceTests(unittest.TestCase):
    def test_marks_join_the_nearer_word_of_the_ink(self) -> None:
        scan = blank()
        first_end = write_word(scan, 20.0, 50.0, 'xxx')
        # A note number above the x-height, closer to the first word.
        ink(scan, first_end, 43.0, first_end + 2.0, 46.0)
        second = first_end + 6.0
        second_end = write_word(scan, second, 50.0, 'xx')

        words = ink_words(Scan(scan, SCALE), ink_line(20.0, second_end - 1.0))

        self.assertEqual(len(words), 2)
        self.assertAlmostEqual(words[0][1], first_end + 2.0, delta=0.3)
        self.assertAlmostEqual(words[1][0], second, delta=0.3)

    def test_matches_spaced_letters_with_a_single_word_of_the_ink(self) -> None:
        text = [(20.0, 24.0), (25.5, 29.5), (31.0, 35.0), (40.0, 60.0)]
        ink_bounds = [(20.0, 34.0), (40.0, 60.0)]

        self.assertEqual(match_words(text, ink_bounds, 10.0), [(0, 3, 0, 1), (3, 4, 1, 2)])
        self.assertEqual(
            match_words([(20.0, 34.0), (40.0, 60.0)], ink_bounds, 10.0),
            [(0, 1, 0, 1), (1, 2, 1, 2)],
        )
        # Text twice as wide as the ink describes something else.
        self.assertIsNone(match_words([(20.0, 48.0), (60.0, 100.0)], ink_bounds, 10.0))

    def test_marks_of_the_text_join_the_nearer_word(self) -> None:
        words = [
            [{'char': 'f', 'bbox': [0.0, 0.0, 4.0, 1.0]}],
            [{'char': ';', 'bbox': [5.0, 0.0, 6.0, 1.0]}],
            [{'char': '.', 'bbox': [9.0, 0.0, 10.0, 1.0]}],
            [{'char': 'd', 'bbox': [10.5, 0.0, 14.0, 1.0]}],
        ]

        self.assertEqual(text_units(cast(list[list[PdfTextChar]], words)), [(0, 1), (1, 2), (2, 4)])

    def test_finds_spaces_within_words_of_the_ink(self) -> None:
        scan = blank()
        end = write_word(scan, 20.0, 50.0, 'xxx')
        write_word(scan, end + 3.0, 50.0, 'xxxx')
        line = chars_line(('x', 20.0), ('x', 25.0), ('x', 30.0), ('xxxx', end + 3.0))

        spurious = find_spurious_spaces(Scan(scan, SCALE), line, ink_line(20.0, end + 22.0))

        spaces = [char for char in line['spans'][0]['chars'] if char['char'] == ' ']
        self.assertEqual([id(char) for char in spurious], [id(char) for char in spaces[:2]])

    def test_finds_spaces_setting_letters_apart(self) -> None:
        # `I t`, and `n u de`: a run of letters and the rest of their word.
        self.assertTrue(sets_letters_apart([True, True], 0, 'It'))
        self.assertTrue(sets_letters_apart([False, True, True, False], 2, 'ud'))
        self.assertTrue(sets_letters_apart([False, True, True, False], 0, 'tn'))
        self.assertTrue(sets_letters_apart([True, False], 0, 'd’'))
        # `of a`, `of a man` and `of the` hold words of their own.
        self.assertFalse(sets_letters_apart([False, True], 0, 'fa'))
        self.assertFalse(sets_letters_apart([False, True, False], 1, 'am'))
        self.assertFalse(sets_letters_apart([False, False], 0, 'ft'))

    def test_tells_note_numbers_after_punctuation(self) -> None:
        def word(text: str) -> list[PdfTextChar]:
            return [cast(PdfTextChar, {'char': char}) for char in text]

        self.assertTrue(is_note_reference(word('favorites.'), word('6')))
        self.assertTrue(is_note_reference(word('Egypt,"'), word('12')))
        self.assertFalse(is_note_reference(word('page'), word('6')))
        self.assertFalse(is_note_reference(word('favorites.'), word('6a')))

    def test_keeps_spaces_between_words_that_the_ink_runs_together(self) -> None:
        scan = blank()
        # Tightly set text, where `of the` shows no gap between the words.
        end = write_word(scan, 20.0, 50.0, 'xlxxl')
        write_word(scan, end + 3.0, 50.0, 'xxx')
        line = chars_line(('of', 20.0), ('the', 30.0), ('end', end + 3.0))

        self.assertEqual(
            find_spurious_spaces(Scan(scan, SCALE), line, ink_line(20.0, end + 17.0)), []
        )

    def test_keeps_a_space_that_the_ink_shows_as_an_apostrophe(self) -> None:
        scan = blank()
        end = write_word(scan, 20.0, 50.0, 'x')
        # The apostrophe of `d'un`, set apart from the letters above them.
        ink(scan, end - 0.5, 42.0, end + 0.5, 44.0)
        end = write_word(scan, end, 50.0, 'xx')
        write_word(scan, end + 3.0, 50.0, 'xxxx')
        line = chars_line(('d', 20.0), ('un', 25.0), ('autre', end + 3.0))
        quoted = chars_line(('d', 20.0), ('’un', 25.0), ('autre', end + 3.0))

        measured = ink_line(20.0, end + 22.0)
        self.assertTrue(has_raised_mark(Scan(scan, SCALE), measured, 23.0, 27.0))
        self.assertEqual(find_spurious_spaces(Scan(scan, SCALE), line, measured), [])
        # Where the text has the apostrophe, the space before it is spurious.
        self.assertEqual(len(find_spurious_spaces(Scan(scan, SCALE), quoted, measured)), 1)

    def test_arms_of_letters_are_no_marks(self) -> None:
        scan = blank()
        end = write_word(scan, 20.0, 50.0, 'x')
        # The arm of an `r`, joined to its stem, reaches over the next letter.
        ink(scan, end - 1.0, 45.0, end + 1.5, 46.0)
        write_word(scan, end, 50.0, 'x')

        self.assertFalse(has_raised_mark(Scan(scan, SCALE), ink_line(20.0, 30.0), 22.0, 28.0))

    def test_tells_characters_showing_marks_above_their_letters(self) -> None:
        for text in ['é', 'â', '’', "'", 'i', '«']:
            self.assertTrue(shows_raised_mark(text), text)
        for text in ['n', 'x', ',', '-']:
            self.assertFalse(shows_raised_mark(text), text)

    def test_removes_characters_from_spans_and_their_text(self) -> None:
        line = chars_line(('u', 20.0), ('n', 26.0), ('s', 32.0))
        lone_space = {'text': ' ', 'chars': [{'char': ' ', 'bbox': [40.0, 40.0, 42.0, 50.0]}]}
        line['spans'].append(cast(PdfTextSpan, lone_space))
        spaces = [char for span in line['spans'] for char in span['chars'] if char['char'] == ' ']

        remove_chars(line, spaces)

        self.assertEqual(line_text(line), 'uns')
        self.assertEqual(char_text(line), 'uns')
        self.assertEqual(len(line['spans']), 1)


class MissingSpaceTests(unittest.TestCase):
    def joined_line(
        self, left: str, right: str, gap: float = 3.0, word_gap: float = 3.0
    ) -> tuple[Scan, PdfTextLine, InkLine]:
        """Return a scan and a text line joining two of its words into one.

        The ink sets words apart by word_gap, and the two joined words by gap,
        a point more each as the ink of letters leaves a point after them.
        """
        scan = blank()
        end = write_word(scan, 20.0, 50.0, 'xx')
        joined = end + word_gap
        end = write_word(scan, joined, 50.0, 'x' * len(left))
        end = write_word(scan, end + gap, 50.0, 'x' * len(right))
        last = end + word_gap
        end = write_word(scan, last, 50.0, 'xx')
        line = chars_line(('ab', 20.0), (left + right, joined), ('cd', last))
        return Scan(scan, SCALE), line, ink_line(20.0, end - 1.0)

    def find(self, scan: Scan, line: PdfTextLine, ink: InkLine, start: int) -> list[str]:
        """Return the text around the spaces found, with a text object from start."""
        word = [char for char in line['spans'][0]['chars'] if char['char'] != ' '][2:-2]
        matched = match_line_words(scan, line, ink)
        assert matched is not None
        missing = find_missing_spaces(matched, frozenset({id(word[start])}), ink.em)
        return [left['char'] + right['char'] for left, right in missing]

    def test_finds_a_space_between_text_objects_that_the_ink_shows(self) -> None:
        scan, line, ink = self.joined_line('is', 'mine')

        self.assertEqual(self.find(scan, line, ink, 2), ['sm'])

    def test_needs_a_text_object_starting_where_the_ink_shows_a_space(self) -> None:
        scan, line, ink = self.joined_line('is', 'mine')

        self.assertEqual(self.find(scan, line, ink, 0), [])
        # A text object starting a letter farther on is too far from the gap.
        self.assertEqual(self.find(scan, line, ink, 3), [])

    def test_needs_letters_or_digits_on_both_sides(self) -> None:
        scan, line, ink = self.joined_line('..', 'mine')

        self.assertEqual(self.find(scan, line, ink, 2), [])

    def test_needs_a_gap_as_wide_as_half_the_spaces_between_words(self) -> None:
        scan, line, ink = self.joined_line('is', 'mine', gap=1.5, word_gap=5.0)

        self.assertEqual(self.find(scan, line, ink, 2), [])
        scan, line, ink = self.joined_line('is', 'mine', gap=3.0, word_gap=5.0)
        self.assertEqual(self.find(scan, line, ink, 2), ['sm'])

    def test_inserts_spaces_into_spans_and_their_text(self) -> None:
        line = chars_line(('ab', 20.0), ('ismine', 35.0))
        chars = line['spans'][0]['chars']
        left, right = chars[4], chars[5]

        insert_spaces(line, [(left, right), (left, right)])

        self.assertEqual(line_text(line), 'ab is mine')
        self.assertEqual(char_text(line), 'ab is mine')
        space = line['spans'][0]['chars'][5]
        self.assertEqual(space['bbox'][0], left['bbox'][2])
        self.assertEqual(space['bbox'][2], right['bbox'][0])


def text_line(*words: str) -> PdfTextLine:
    """Return a line of a text layer with a span per word, followed by a space."""
    spans = [
        {'text': word + ' ', 'chars': [{'char': char} for char in word + ' ']} for word in words
    ]
    return cast(PdfTextLine, {'spans': spans})


def line_text(line: PdfTextLine) -> str:
    """Return the text of a line from its spans."""
    return ''.join(span['text'] for span in line['spans']).strip()


def char_text(line: PdfTextLine) -> str:
    """Return the text of a line from its characters."""
    return ''.join(char['char'] for span in line['spans'] for char in span['chars']).strip()


class UprightTests(unittest.TestCase):
    def test_tells_skewed_lines_from_turned_ones(self) -> None:
        def char(rotation: float) -> PdfTextChar:
            return cast(PdfTextChar, {'char': 'a', 'rotation': rotation})

        self.assertTrue(is_upright(char(0.0)))
        self.assertTrue(is_upright(char(math.radians(0.6))))
        # A slight clockwise skew comes as nearly a full turn.
        self.assertTrue(is_upright(char(math.tau - math.radians(0.6))))
        self.assertFalse(is_upright(char(math.radians(10.0))))
        self.assertFalse(is_upright(char(math.pi / 2)))
        self.assertFalse(is_upright(char(math.pi)))


class TextLayerFontTests(unittest.TestCase):
    def test_names_the_regular_faces_of_bold_fonts(self) -> None:
        self.assertEqual(regular_font_name('TimesNewRomanPS-BoldMT'), 'TimesNewRomanPSMT')
        self.assertEqual(
            regular_font_name('TimesNewRomanPS-BoldItalicMT'), 'TimesNewRomanPS-ItalicMT'
        )
        self.assertEqual(regular_font_name('Arial,Bold'), 'Arial')
        self.assertEqual(regular_font_name('Times-Bold'), 'Times')
        self.assertEqual(regular_font_name('TimesNewRomanPSMT'), 'TimesNewRomanPSMT')

    def test_sets_spans_and_characters_in_regular_faces(self) -> None:
        bold = {'name': 'TimesNewRomanPS-BoldMT', 'weight': 700, 'size': 7.5}
        line = cast(
            PdfTextLine,
            {'spans': [{'text': 'a', 'font': bold, 'chars': [{'char': 'a', 'font': bold}]}]},
        )

        drop_bold(line)

        span = line['spans'][0]
        for font in (span['font'], span['chars'][0]['font']):
            self.assertEqual(font.get('name'), 'TimesNewRomanPSMT')
            self.assertEqual(font.get('weight'), 400)
            self.assertEqual(font.get('size'), 7.5)

    def test_takes_the_most_common_size_of_a_line(self) -> None:
        chars = [
            cast(PdfTextChar, {'char': char, 'font': {'size': size}})
            for char, size in [('-', 4.0), ('Y', 10.0), ('a', 10.0), ('1', 7.0)]
        ]

        self.assertEqual(typical_char(chars)['char'], 'Y')

    def test_dashes_of_any_script_end_lines(self) -> None:
        for text in ['ex-', 'ex\u00ad', 'infli\u05be ', 'with\u2014']:
            self.assertTrue(ends_with_dash(text), text)
        for text in ['ex', 'ex.', '']:
            self.assertFalse(ends_with_dash(text), text)


def write_text_layer(
    path: Path, lines: Sequence[tuple[str, float, float]], invisible: bool = True
) -> None:
    """Write a page with lines of 12 point text, given with their origins."""
    pdf = pdfium.PdfDocument.new()
    page = pdf.new_page(300, 200)
    for text, x, y in lines:
        add_invisible_text(pdf, page, text, 12.0, x, y, invisible=invisible)
    pdfium_c.FPDFPage_GenerateContent(page.raw)
    pdf.save(path)
    pdf.close()


def split_text_layer(
    lines: Sequence[tuple[str, float, float]], invisible: bool = True
) -> list[PdfTextLine]:
    """Return the lines of a text layer read by pdftext, after splitting joined ones."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'layer.pdf'
        write_text_layer(path, lines, invisible)
        page = extract_pages(path)[0]
        pdf = pdfium.PdfDocument(path)
        try:
            text_page = pdf[0].get_textpage()
            split_joined_lines(text_page, page)
        finally:
            pdf.close()
    return [line for block in page['blocks'] for line in block['lines']]


class JoinedLineTests(unittest.TestCase):
    def test_splits_printed_lines_that_pdftext_joined(self) -> None:
        # The second line lies two thirds of a size below the first, so
        # that their boxes overlap and pdftext joins them.
        lines = split_text_layer(
            [('the nude human figure ex', 21.0, 147.0), ('pressed more than status', 21.0, 139.0)]
        )

        self.assertEqual(
            [line_text(line) for line in lines],
            ['the nude human figure ex', 'pressed more than status'],
        )
        self.assertEqual(
            [char_text(line) for line in lines],
            ['the nude human figure ex', 'pressed more than status'],
        )
        first, second = lines
        self.assertLess(first['bbox'][1], second['bbox'][1])
        self.assertLess(second['bbox'][0], first['bbox'][2] - 12.0)

    def test_splits_joined_lines_of_visible_text(self) -> None:
        lines = split_text_layer(
            [('Genova, Italy. 5Dipartimento', 21.0, 147.0), ('email: pvl', 21.0, 139.0)],
            invisible=False,
        )

        self.assertEqual(
            [line_text(line) for line in lines],
            ['Genova, Italy. 5Dipartimento', 'email: pvl'],
        )

    def test_keeps_lines_that_continue_rightwards_or_barely_drop(self) -> None:
        # Text continuing to the right below the line, as a subscript does,
        # and a next line only a third of a size lower are not split.
        rightwards = split_text_layer([('the nude', 21.0, 147.0), ('human figure', 80.0, 139.0)])
        barely = split_text_layer(
            [('the nude human figure ex', 21.0, 147.0), ('pressed more than status', 21.0, 143.0)]
        )

        self.assertEqual(len(rightwards), 1)
        self.assertEqual(len(barely), 1)


class SoftHyphenTests(unittest.TestCase):
    def test_turns_a_not_sign_breaking_a_word_into_a_soft_hyphen(self) -> None:
        line = text_line('the', 'East', 'India', 'Com\u00ac')

        mark_soft_hyphen(line, visible_line_chars(line))

        self.assertEqual(line_text(line), 'the East India Com\u00ad')
        self.assertEqual(char_text(line), 'the East India Com\u00ad')

    def test_leaves_negations_and_not_signs_within_lines_alone(self) -> None:
        negation = text_line('p', '\u2227', '\u00ac')
        within = text_line('de\u00ac', 'sire', 'to')

        mark_soft_hyphen(negation, visible_line_chars(negation))
        mark_soft_hyphen(within, visible_line_chars(within))

        self.assertEqual(line_text(negation), 'p \u2227 \u00ac')
        self.assertEqual(line_text(within), 'de\u00ac sire to')


def add_invisible_text(
    pdf: pdfium.PdfDocument,
    page: pdfium.PdfPage,
    text: str,
    size: float,
    x: float,
    y: float,
    skew: float = 0.0,
    invisible: bool = True,
    font_name: bytes = b'Helvetica',
) -> None:
    """Add a line of invisible text, as OCR text layers are, at a baseline position.

    skew turns the line counterclockwise on the page by that many degrees, which
    pdftext reports as a clockwise rotation. Unless invisible, the text is
    printed, as in other PDFs. font_name is that of a standard font.
    """
    font = pdfium_c.FPDFText_LoadStandardFont(pdf.raw, font_name)
    text_object = pdfium_c.FPDFPageObj_CreateTextObj(pdf.raw, font, size)
    encoded = ctypes.create_string_buffer(text.encode('utf-16-le') + b'\0\0')
    pdfium_c.FPDFText_SetText(
        text_object, ctypes.cast(encoded, ctypes.POINTER(pdfium_c.FPDF_WCHAR))
    )
    if invisible:
        pdfium_c.FPDFTextObj_SetTextRenderMode(text_object, pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE)
    cos, sin = math.cos(math.radians(skew)), math.sin(math.radians(skew))
    pdfium_c.FPDFPageObj_Transform(text_object, cos, sin, -sin, cos, x, y)
    pdfium_c.FPDFPage_InsertObject(page.raw, text_object)


def write_scanned_pdf(
    path: Path,
    first_text: str = 'the nude human figure ex',
    extra_text: str | None = None,
    skew: float = 0.0,
    font_name: bytes = b'Helvetica',
    covered: bool = False,
) -> None:
    """Write a page whose image shows two lines, under an inaccurate invisible text layer.

    The text layer omits the hyphen ending the first line and sets the
    second one, which has no descenders, in a smaller size. extra_text is
    set near the bottom of the page, where the image shows no print. The
    text layer is skewed by skew degrees, as for a slightly skewed scan, and
    set in the standard font of font_name. Where covered, it is printed
    before the image, which covers it, instead of invisibly over it.
    """
    resolution = 4
    image = Image.new('L', (300 * resolution, 200 * resolution), 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=10 * resolution)
    draw.text((20 * resolution, 40 * resolution), 'the nude human figure ex-', font=font, fill=0)
    draw.text((20 * resolution, 56 * resolution), 'pressed more than status', font=font, fill=0)
    pdf = pdfium.PdfDocument.new()
    page = pdf.new_page(300, 200)
    pdf_image = pdfium.PdfImage.new(pdf)
    pdf_image.set_bitmap(pdfium.PdfBitmap.from_pil(image))
    pdf_image.set_matrix(pdfium.PdfMatrix().scale(300, 200))
    if not covered:
        page.insert_obj(pdf_image)
    invisible = not covered
    add_invisible_text(pdf, page, first_text, 12.0, 21.0, 147.0, skew, invisible, font_name)
    add_invisible_text(
        pdf, page, 'pressed more than status', 9.0, 21.0, 131.0, skew, invisible, font_name
    )
    if extra_text is not None:
        add_invisible_text(pdf, page, extra_text, 9.0, 21.0, 20.0, invisible=invisible)
    if covered:
        page.insert_obj(pdf_image)
    pdfium_c.FPDFPage_GenerateContent(page.raw)
    pdf.save(path)
    pdf.close()


def write_blank_scan_pdf(path: Path) -> None:
    """Write a page whose image shows no print, under the text layer of show-through."""
    pdf = pdfium.PdfDocument.new()
    page = pdf.new_page(300, 200)
    pdf_image = pdfium.PdfImage.new(pdf)
    image = Image.new('L', (1200, 800), 160)
    pdf_image.set_bitmap(pdfium.PdfBitmap.from_pil(image))
    pdf_image.set_matrix(pdfium.PdfMatrix().scale(300, 200))
    page.insert_obj(pdf_image)
    add_invisible_text(pdf, page, 'MISSION TO THE', 12.0, 21.0, 147.0)
    pdfium_c.FPDFPage_GenerateContent(page.raw)
    pdf.save(path)
    pdf.close()


class RepairTests(unittest.TestCase):
    def test_repairs_line_ends_sizes_and_hyphens_of_a_text_layer(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'scan.pdf'
            write_scanned_pdf(path)
            pages = extract_pages(path)
            repair_ocr_text_layers(path, pages)

        lines = [line for block in pages[0]['blocks'] for line in block['lines']]
        texts = [''.join(span['text'] for span in line['spans']).strip() for line in lines]
        sizes = {span['font']['size'] for line in lines for span in line['spans']}
        rights = [line['bbox'][2] for line in lines]
        self.assertEqual(texts, ['the nude human figure ex-', 'pressed more than status'])
        self.assertEqual(len(sizes), 1)
        # Both lines end within the ink of the image, short of the page.
        for right in rights:
            self.assertLess(right, 200.0)

    def test_measures_a_skewed_text_layer_as_upright_lines(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'scan.pdf'
            write_scanned_pdf(path, skew=0.6)
            pages = extract_pages(path)
            skewed = [
                char.get('rotation')
                for block in pages[0]['blocks']
                for line in block['lines']
                for span in line['spans']
                for char in span['chars']
            ]
            repair_ocr_text_layers(path, pages)

        lines = [line for block in pages[0]['blocks'] for line in block['lines']]
        rotations = {
            char.get('rotation')
            for line in lines
            for span in line['spans']
            for char in span['chars']
        }
        texts = [''.join(span['text'] for span in line['spans']).strip() for line in lines]
        # pdftext reports the skew as nearly a full turn.
        self.assertTrue(any(rotation and rotation > 6.0 for rotation in skewed))
        self.assertEqual(texts, ['the nude human figure ex-', 'pressed more than status'])
        self.assertEqual(rotations, {0.0})
        for line in lines:
            self.assertLess(line['bbox'][2], 200.0)

    def test_keeps_a_single_hyphen_where_the_text_layer_has_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'scan.pdf'
            write_scanned_pdf(path, 'the nude human figure ex-')
            pages = extract_pages(path)
            repair_ocr_text_layers(path, pages)

        first = pages[0]['blocks'][0]['lines'][0]
        self.assertEqual(
            ''.join(span['text'] for span in first['spans']).strip(), 'the nude human figure ex-'
        )

    def test_leaves_visible_text_alone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'plain.pdf'
            pdf = pdfium.PdfDocument.new()
            page = pdf.new_page(300, 200)
            font = pdfium_c.FPDFText_LoadStandardFont(pdf.raw, b'Helvetica')
            text_object = pdfium_c.FPDFPageObj_CreateTextObj(pdf.raw, font, 10.0)
            encoded = ctypes.create_string_buffer('Visible text'.encode('utf-16-le') + b'\0\0')
            pdfium_c.FPDFText_SetText(
                text_object, ctypes.cast(encoded, ctypes.POINTER(pdfium_c.FPDF_WCHAR))
            )
            pdfium_c.FPDFPageObj_Transform(text_object, 1, 0, 0, 1, 20, 100)
            pdfium_c.FPDFPage_InsertObject(page.raw, text_object)
            pdfium_c.FPDFPage_GenerateContent(page.raw)
            pdf.save(path)
            pdf.close()
            pages = extract_pages(path)
            before = repr(pages)
            repair_ocr_text_layers(path, pages)

        self.assertEqual(repr(pages), before)

    def test_repairs_a_text_layer_covered_by_its_scan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'scan.pdf'
            write_scanned_pdf(path, covered=True)
            pages = extract_pages(path)
            layout = repair_ocr_text_layers(path, pages)

        lines = [line for block in pages[0]['blocks'] for line in block['lines']]
        texts = [''.join(span['text'] for span in line['spans']).strip() for line in lines]
        self.assertEqual(layout.pages, {1})
        self.assertEqual(texts, ['the nude human figure ex-', 'pressed more than status'])

    def test_sets_the_text_layer_in_regular_faces(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'scan.pdf'
            write_scanned_pdf(path, font_name=b'Helvetica-Bold')
            pages = extract_pages(path)
            repair_ocr_text_layers(path, pages)

        names = {
            span['font'].get('name')
            for block in pages[0]['blocks']
            for line in block['lines']
            for span in line['spans']
            if span['text'].strip()
        }
        self.assertEqual(names, {'Helvetica'})

    def test_drops_spaces_within_words_of_the_scan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'scan.pdf'
            write_scanned_pdf(path, 'the n u de human figure ex')
            pages = extract_pages(path)
            repair_ocr_text_layers(path, pages)

        first = pages[0]['blocks'][0]['lines'][0]
        self.assertEqual(
            ''.join(span['text'] for span in first['spans']).strip(), 'the nude human figure ex-'
        )

    def test_drops_the_text_layer_of_a_blank_page(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'blank.pdf'
            write_blank_scan_pdf(path)
            pages = extract_pages(path)
            repair_ocr_text_layers(path, pages)

        self.assertEqual(pages[0]['blocks'], [])

    def test_keeps_a_line_off_the_ink_of_a_printed_page(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'scan.pdf'
            write_scanned_pdf(path, extra_text='far below the print')
            pages = extract_pages(path)
            repair_ocr_text_layers(path, pages)

        texts = [
            ''.join(span['text'] for span in line['spans']).strip()
            for block in pages[0]['blocks']
            for line in block['lines']
        ]
        self.assertIn('far below the print', texts)


if __name__ == '__main__':
    unittest.main()
