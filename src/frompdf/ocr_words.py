"""Match the words of a line of OCR text with the words of its ink.

Spaces that the text layer puts within words shown as one by the scan are
spurious, and spaces where the scan shows a gap between words of text
objects run together are missing. Marks above the letters, as apostrophes
that the OCR engine read as spaces, keep their spaces.
"""

import math
from collections.abc import Iterator, Sequence, Set
from dataclasses import dataclass
from itertools import pairwise
from unicodedata import category, combining, normalize

import numpy as np
from numpy.typing import NDArray

from frompdf.line_typography import span_char_text_ranges
from frompdf.ocr_models import InkLine, OcrLine, Scan
from frompdf.ocr_scan import INK_BAND_ASCENT_EM, INK_BAND_DESCENT_EM, ink_runs, inked_columns
from frompdf.page_records import Char as PdfTextChar
from frompdf.page_records import Line as PdfTextLine
from frompdf.word_spaces import insert_space

# OCR engines insert spaces within words, as between the letters of small
# capitals. The words of a line's text are matched in order with the words of
# its ink, which are set apart by gaps at least the first many ems wide in the
# band of its letters. Pieces of ink without ink in the band of words, from
# the second to the third height above the baseline, in ems, within the
# x-height, are marks above the letters, as apostrophes and note numbers, or
# punctuation on the baseline. They belong to the nearer word beside them, and
# so do words of the text made of such marks alone. A word of the ink may take
# several words of the text, and a word of the text several words of the ink.
# The matching minimizes the differences of widths, in ems, with the fourth
# cost for each space within a word of the ink and the fifth for each gap of
# the ink within a word of the text. At most the sixth many words are matched
# together, whose widths differ by at most the seventh many ems. Lines whose
# matching costs more than the eighth many ems per match on average are left
# alone, and so are lines whose words are wider or narrower than those of their
# ink by more than the ninth ratio, where the scan shows something else. Only
# the spaces between words of the text matched with a single word of the ink
# are spurious, and only where they set apart single letters or digits, as
# OCR does with the letters of words: in tightly set text, the arm of an `f`
# or a slanting letter closes the gaps between real words, too. Spaces before
# note numbers set close to the punctuation before them are spurious, too.
MIN_INK_WORD_GAP_EM = 0.15
INK_WORD_BAND_BOTTOM_EM = 0.15
INK_WORD_BAND_TOP_EM = 0.4
SPACE_MERGE_COST = 0.15
GAP_SPLIT_COST = 0.4
MAX_MATCHED_WORDS = 12
MAX_WORD_WIDTH_DIFFERENCE_EM = 2.0
MAX_WORD_MATCH_COST = 0.75
MAX_TEXT_INK_WIDTH_RATIO = 1.5
# A space is kept where the OCR engine read a mark above the letters, as an
# apostrophe, as a space: a mark of ink within the first many ems of it, apart
# from the letters, ending between the top of the band of words and the second
# height above the baseline, in ems, and not reaching the third above it or
# the fourth beside the space, unless a character next to the space shows such
# a mark. The descenders of the line above end above the second height.
MARK_REACH_EM = 0.25
MARK_BOTTOM_MAX_EM = 0.75
MARK_SEARCH_ABOVE_EM = 1.2
MARK_SEARCH_BESIDE_EM = 0.3
# Characters set above or below the band of words, which words of the text
# made of them alone share with the word beside them, as in the ink.
APOSTROPHE_CHARS = frozenset("'’")
# Note numbers follow the punctuation ending a word, set close to it.
NOTE_REFERENCE_AFTER = frozenset('.,;:!?)"”’\'')
INK_WORD_MARK_CHARS = frozenset('.,\'"`´^°*…‘’“”¹²³')
# Characters showing a mark above their letters, besides accented ones.
RAISED_MARK_CHARS = frozenset('ij\'"`´^~¨°*%')
# Text layers may set each word as a text object of its own, without spaces
# between them, which pdfium runs together where the boxes of their
# substitute font touch, as in `isvastly`. Two adjoining characters of a word
# of the text that come from different text objects, with letters or digits
# on both sides, are set apart by a space where the ink shows a gap between
# words: a gap within the ink matched with the word of at least the first
# share of the median gap between the matched words of the line, at most the
# second many ems from where the boundary falls in the ink. Lines with fewer
# than the third many gaps between matched words give no measure of them.
MIN_MISSING_SPACE_GAP_SHARE = 0.5
MAX_MISSING_SPACE_SHIFT_EM = 0.25
MIN_MISSING_SPACE_WORD_GAPS = 2


def text_words(line: PdfTextLine) -> tuple[list[list[PdfTextChar]], list[list[PdfTextChar]]]:
    """Return the words of a line of the text layer, and the spaces between each two.

    Words are runs of visible characters, and the spaces between two words
    the whitespace characters between them.
    """
    words: list[list[PdfTextChar]] = []
    spaces: list[list[PdfTextChar]] = []
    pending: list[PdfTextChar] = []
    for span in line.get('spans', []):
        for char in span.get('chars', []):
            if not char.get('char', '').strip():
                if words:
                    pending.append(char)
                continue
            if not words or pending:
                if words:
                    spaces.append(pending)
                words.append([])
                pending = []
            words[-1].append(char)
    return words, spaces


def ink_words(scan: Scan, ink: InkLine) -> list[tuple[float, float]]:
    """Return the left and right ends of the words of the ink of a line.

    Words are set apart by gaps in the band of the letters, of at least the
    least width of a gap between words. Pieces of ink without ink in the band
    of words, within the x-height, are marks or punctuation, which belong to
    the nearer word beside them, as the text has them within its words.
    """
    em = ink.em
    columns = inked_columns(
        scan.region(
            ink.x1,
            ink.baseline - INK_BAND_ASCENT_EM * em,
            ink.x2,
            ink.baseline + INK_BAND_DESCENT_EM * em,
        )
    )
    word_columns = inked_columns(
        scan.region(
            ink.x1,
            ink.baseline - INK_WORD_BAND_TOP_EM * em,
            ink.x2,
            ink.baseline - INK_WORD_BAND_BOTTOM_EM * em,
        )
    )
    min_gap = max(math.ceil(MIN_INK_WORD_GAP_EM * em * scan.scale), 1)
    pieces = ink_runs(columns, min_gap - 1)
    is_word = [bool(word_columns[first : last + 1].any()) for first, last in pieces]
    if not any(is_word):
        return []
    bounds: list[list[int]] = []
    index = 0
    while index < len(pieces):
        if is_word[index]:
            bounds.append(list(pieces[index]))
            index += 1
            continue
        # Consecutive marks belong together, to the nearer word beside them.
        end = index
        while end < len(pieces) and not is_word[end]:
            end += 1
        first, last = pieces[index][0], pieces[end - 1][1]
        if end < len(pieces) and (not bounds or pieces[end][0] - last < first - bounds[-1][1]):
            pieces[end] = (first, pieces[end][1])
        else:
            bounds[-1][1] = last
        index = end
    origin = scan.column(ink.x1)
    return [(scan.x(origin + first), scan.x(origin + last + 1)) for first, last in bounds]


def match_words(
    text_bounds: Sequence[tuple[float, float]],
    ink_bounds: Sequence[tuple[float, float]],
    em: float,
) -> list[tuple[int, int, int, int]] | None:
    """Match the words of a line's text in order with those of its ink, by their widths.

    Words are given by their left and right ends; the text is scaled to the
    width of the ink. Each match takes the words of the text from its first
    index to before its second, and those of the ink from its third to before
    its fourth. Return None where the words do not match closely enough.
    """
    text_width = sum(x2 - x1 for x1, x2 in text_bounds)
    ink_width = sum(x2 - x1 for x1, x2 in ink_bounds)
    if not text_bounds or not ink_bounds or text_width <= 0 or em <= 0:
        return None
    factor = ink_width / text_width
    if abs(math.log(factor)) > math.log(MAX_TEXT_INK_WIDTH_RATIO):
        return None
    count, ink_count = len(text_bounds), len(ink_bounds)
    costs = [[math.inf] * (ink_count + 1) for _ in range(count + 1)]
    previous: dict[tuple[int, int], tuple[int, int]] = {}
    costs[0][0] = 0.0
    for first in range(count):
        for ink_first in range(ink_count):
            cost = costs[first][ink_first]
            if cost == math.inf:
                continue
            ink_end = min(ink_first + MAX_MATCHED_WORDS, ink_count)
            widest = ink_bounds[ink_end - 1][1] - ink_bounds[ink_first][0]
            for last in range(first + 1, min(first + MAX_MATCHED_WORDS, count) + 1):
                width = (text_bounds[last - 1][1] - text_bounds[first][0]) * factor
                # Taking more words of the text only widens it further.
                if width - widest > MAX_WORD_WIDTH_DIFFERENCE_EM * em:
                    break
                for ink_last in range(ink_first + 1, ink_end + 1):
                    difference = (ink_bounds[ink_last - 1][1] - ink_bounds[ink_first][0]) - width
                    if difference > MAX_WORD_WIDTH_DIFFERENCE_EM * em:
                        break
                    if difference < -MAX_WORD_WIDTH_DIFFERENCE_EM * em:
                        continue
                    total = (
                        cost
                        + abs(difference) / em
                        + SPACE_MERGE_COST * (last - first - 1)
                        + GAP_SPLIT_COST * (ink_last - ink_first - 1)
                    )
                    if total < costs[last][ink_last]:
                        costs[last][ink_last] = total
                        previous[last, ink_last] = (first, ink_first)
    if costs[count][ink_count] == math.inf:
        return None
    matches: list[tuple[int, int, int, int]] = []
    last, ink_last = count, ink_count
    while (last, ink_last) != (0, 0):
        first, ink_first = previous[last, ink_last]
        matches.append((first, last, ink_first, ink_last))
        last, ink_last = first, ink_first
    matches.reverse()
    if costs[count][ink_count] > MAX_WORD_MATCH_COST * len(matches):
        return None
    return matches


def ink_components(region: NDArray[np.bool_]) -> Iterator[tuple[int, int, int, int]]:
    """Yield the boxes of the connected pieces of ink of a region.

    Each box is given by its top and bottom rows and its first and last
    columns. Pixels touching at their corners are connected.
    """
    seen = np.zeros_like(region)
    rows, columns = region.shape
    for start_row, start_column in zip(*np.nonzero(region), strict=True):
        if seen[start_row, start_column]:
            continue
        seen[start_row, start_column] = True
        stack = [(int(start_row), int(start_column))]
        top, bottom, left, right = rows, -1, columns, -1
        while stack:
            row, column = stack.pop()
            top, bottom = min(top, row), max(bottom, row)
            left, right = min(left, column), max(right, column)
            for next_row in range(max(row - 1, 0), min(row + 2, rows)):
                for next_column in range(max(column - 1, 0), min(column + 2, columns)):
                    if region[next_row, next_column] and not seen[next_row, next_column]:
                        seen[next_row, next_column] = True
                        stack.append((next_row, next_column))
        yield top, bottom, left, right


def has_raised_mark(scan: Scan, ink: InkLine, x1: float, x2: float) -> bool:
    """Return whether a mark of ink lies above the letters of a line between x1 and x2.

    The mark is a piece of ink apart from the letters, as an apostrophe.
    """
    em = ink.em
    top = ink.baseline - MARK_SEARCH_ABOVE_EM * em
    left = x1 - MARK_SEARCH_BESIDE_EM * em
    region = scan.region(left, top, x2 + MARK_SEARCH_BESIDE_EM * em, ink.baseline)
    rows, columns = region.shape
    # Rows of pixels count from the top, so the lowest bottom has the highest row.
    lowest_bottom = scan.row(ink.baseline - INK_WORD_BAND_TOP_EM * em) - scan.row(top)
    highest_bottom = scan.row(ink.baseline - MARK_BOTTOM_MAX_EM * em) - scan.row(top)
    first = scan.column(x1) - scan.column(left)
    last = scan.column(x2) - scan.column(left)
    return any(
        mark_top > 0
        and highest_bottom <= bottom < lowest_bottom
        and mark_left > 0
        and mark_right < columns - 1
        and mark_left < last
        and mark_right >= first
        for mark_top, bottom, mark_left, mark_right in ink_components(region)
    )


def shows_raised_mark(text: str) -> bool:
    """Return whether characters show a mark above their letters, as accents and apostrophes."""
    return any(
        char in RAISED_MARK_CHARS
        or category(char) in {'Pi', 'Pf'}
        or any(combining(part) for part in normalize('NFD', char))
        for char in text
    )


def word_bounds(word: Sequence[PdfTextChar]) -> tuple[float, float]:
    """Return the left and right ends of a word of the text."""
    return min(char['bbox'][0] for char in word), max(char['bbox'][2] for char in word)


def text_units(words: Sequence[Sequence[PdfTextChar]]) -> list[tuple[int, int]]:
    """Return the words of a line's text as matched with the ink, as ranges of word indices.

    Words of marks or punctuation alone, which show no ink in the band of
    words, belong to the nearer word beside them, as in the ink, together
    with the marks next to them.
    """
    is_mark = [
        all(char in INK_WORD_MARK_CHARS for item in word for char in item.get('char', ''))
        for word in words
    ]
    if all(is_mark):
        return [(0, len(words))]
    units: list[list[int]] = []
    index = 0
    while index < len(words):
        if not is_mark[index]:
            units.append([index, index + 1])
            index += 1
            continue
        end = index
        while end < len(words) and is_mark[end]:
            end += 1
        left_gap = word_bounds(words[index])[0] - word_bounds(words[index - 1])[1] if units else 0.0
        right_gap = (
            word_bounds(words[end])[0] - word_bounds(words[end - 1])[1] if end < len(words) else 0.0
        )
        if units and (end == len(words) or left_gap <= right_gap):
            units[-1][1] = end
        else:
            units.append([index, end + 1])
            end += 1
        index = end
    return [(first, last) for first, last in units]


@dataclass(frozen=True)
class WordMatch:
    """The words of a line's text matched with those of its ink.

    units are the words of the text as matched, as ranges of word indices,
    text_bounds and ink_bounds the left and right ends of the units and of
    the words of the ink, and matches those of match_words.
    """

    words: list[list[PdfTextChar]]
    spaces: list[list[PdfTextChar]]
    units: list[tuple[int, int]]
    text_bounds: list[tuple[float, float]]
    ink_bounds: list[tuple[float, float]]
    matches: list[tuple[int, int, int, int]]


def match_line_words(scan: Scan, line: PdfTextLine, ink: InkLine) -> WordMatch | None:
    """Match the words of a line's text with those of its ink, if they match closely."""
    words, spaces = text_words(line)
    if not words:
        return None
    units = text_units(words)
    text_bounds = [
        (word_bounds(words[first])[0], word_bounds(words[last - 1])[1]) for first, last in units
    ]
    ink_bounds = ink_words(scan, ink)
    matches = match_words(text_bounds, ink_bounds, ink.em)
    if matches is None:
        return None
    return WordMatch(words, spaces, units, text_bounds, ink_bounds, matches)


def find_spurious_spaces(
    scan: Scan, line: PdfTextLine, ink: InkLine, matched: WordMatch | None = None
) -> list[PdfTextChar]:
    """Return the space characters of a line's text where its ink shows no space.

    A space is spurious between words that are matched with a single word of
    the ink where it sets letters of a word apart, see sets_letters_apart,
    or a note number apart from the punctuation before it, unless the ink shows a mark above the
    letters there that the OCR engine read as a space. The words of the line
    are matched with its ink unless matched gives that.
    """
    if len(text_words(line)[0]) < 2:
        return []
    if matched is None:
        matched = match_line_words(scan, line, ink)
    if matched is None:
        return []
    words, spaces, units = matched.words, matched.spaces, matched.units
    text_bounds, ink_bounds = matched.text_bounds, matched.ink_bounds
    reach = MARK_REACH_EM * ink.em
    unit_chars = [[char for word in words[slice(*unit)] for char in word] for unit in units]
    spurious: list[PdfTextChar] = []
    for first, last, ink_first, ink_last in matched.matches:
        text_x1, text_x2 = text_bounds[first][0], text_bounds[last - 1][1]
        if last - first < 2 or ink_last - ink_first > 1 or text_x2 <= text_x1:
            continue
        ink_x1, ink_x2 = ink_bounds[ink_first]
        factor = (ink_x2 - ink_x1) / (text_x2 - text_x1)
        single = [is_single_letter(unit_chars[unit]) for unit in range(first, last)]
        for unit in range(first, last - 1):
            if not has_alphanumeric(unit_chars[unit]) or not has_alphanumeric(unit_chars[unit + 1]):
                continue
            # The space between two units follows the last word of the first.
            index = units[unit][1] - 1
            before, after = words[index], words[index + 1]
            if not sets_letters_apart(
                single, unit - first, before[-1]['char'] + after[0]['char']
            ) and not is_note_reference(unit_chars[unit], unit_chars[unit + 1]):
                continue
            x = ink_x1 + ((before[-1]['bbox'][2] + after[0]['bbox'][0]) / 2 - text_x1) * factor
            if not shows_raised_mark(before[-1]['char'] + after[0]['char']) and has_raised_mark(
                scan, ink, x - reach, x + reach
            ):
                continue
            spurious.extend(spaces[index])
    return spurious


def find_missing_spaces(
    matched: WordMatch, object_starts: Set[int], em: float
) -> list[tuple[PdfTextChar, PdfTextChar]]:
    """Return the adjoining characters of words of a line's text where its ink shows a space.

    The characters come from different text objects, where object_starts
    holds the ids of characters starting a text object, and the word of the
    text that they are in is matched with several words of the ink, a gap
    between which lies where the boundary between them falls.
    """
    ink_bounds = matched.ink_bounds
    word_gaps = [
        ink_bounds[after[2]][0] - ink_bounds[before[3] - 1][1]
        for before, after in pairwise(matched.matches)
    ]
    if len(word_gaps) < MIN_MISSING_SPACE_WORD_GAPS:
        return []
    min_gap = MIN_MISSING_SPACE_GAP_SHARE * float(np.median(word_gaps))
    missing: list[tuple[PdfTextChar, PdfTextChar]] = []
    for first, last, ink_first, ink_last in matched.matches:
        text_x1, text_x2 = matched.text_bounds[first][0], matched.text_bounds[last - 1][1]
        if ink_last - ink_first < 2 or text_x2 <= text_x1:
            continue
        ink_x1 = ink_bounds[ink_first][0]
        factor = (ink_bounds[ink_last - 1][1] - ink_x1) / (text_x2 - text_x1)
        boundaries = [
            (ink_x1 + ((left['bbox'][2] + right['bbox'][0]) / 2 - text_x1) * factor, left, right)
            for unit in matched.units[first:last]
            for word in matched.words[slice(*unit)]
            for index, (left, right) in enumerate(pairwise(word))
            if id(right) in object_starts
            and has_alphanumeric(word[: index + 1])
            and has_alphanumeric(word[index + 1 :])
        ]
        for before, after in pairwise(ink_bounds[ink_first:ink_last]):
            if after[0] - before[1] < min_gap:
                continue
            center = (before[1] + after[0]) / 2
            nearest = min(boundaries, key=lambda item: abs(item[0] - center), default=None)
            if nearest is not None and abs(nearest[0] - center) <= MAX_MISSING_SPACE_SHIFT_EM * em:
                missing.append((nearest[1], nearest[2]))
    return missing


def insert_spaces(line: PdfTextLine, pairs: Sequence[tuple[PdfTextChar, PdfTextChar]]) -> None:
    """Insert a space between each pair of adjoining characters of a line, in place."""
    spans_of = {id(char): span for span in line.get('spans', []) for char in span.get('chars', [])}
    done: set[int] = set()
    for left, right in pairs:
        if id(left) in done or id(left) not in spans_of:
            continue
        done.add(id(left))
        insert_space(spans_of[id(left)], left, right)


def sets_letters_apart(single: Sequence[bool], index: int, chars: str) -> bool:
    """Return whether a space sets apart letters of a word, as OCR does.

    single tells for the words around the space whether they are single
    letters or digits, the space following the one at index, and chars are
    the characters beside it. Such a space lies between single letters, or
    between a run of them and the rest of their word, or beside a single
    letter at an apostrophe, as in `d ’un`. A single letter between longer
    words, as in `of a`, is a word of its own.
    """
    before, after = single[index], single[index + 1]
    if before and after:
        return True
    if before and index > 0 and single[index - 1]:
        return True
    if after and index + 2 < len(single) and single[index + 2]:
        return True
    return (before or after) and any(char in APOSTROPHE_CHARS for char in chars)


def is_note_reference(before: Sequence[PdfTextChar], after: Sequence[PdfTextChar]) -> bool:
    """Return whether a word of digits right after punctuation ending a word is a note number."""
    text = ''.join(char.get('char', '') for char in after)
    last = before[-1].get('char', '') if before else ''
    return text.isdigit() and last in NOTE_REFERENCE_AFTER


def is_single_letter(word: Sequence[PdfTextChar]) -> bool:
    """Return whether a word of the text holds a single letter or digit, besides marks."""
    return sum(char.isalnum() for item in word for char in item.get('char', '')) == 1


def has_alphanumeric(word: Sequence[PdfTextChar]) -> bool:
    """Return whether a word of the text holds a letter or digit."""
    return any(char.isalnum() for item in word for char in item.get('char', ''))


def remove_chars(line: PdfTextLine, chars: Sequence[PdfTextChar]) -> None:
    """Remove characters from the spans of a line and from their text, in place.

    Characters whose place in the text of their span is unknown are kept.
    Spans left without characters are dropped.
    """
    removed = {id(char) for char in chars}
    emptied: set[int] = set()
    for span in line.get('spans', []):
        span_chars = span.get('chars', [])
        if not any(id(char) in removed for char in span_chars):
            continue
        ranges = span_char_text_ranges(span)
        text = span.get('text', '')
        dropped: set[int] = set()
        for char in reversed(span_chars):
            text_range = ranges.get(id(char))
            if id(char) in removed and text_range is not None:
                text = text[: text_range[0]] + text[text_range[1] :]
                dropped.add(id(char))
        span['text'] = text
        span['chars'] = [char for char in span_chars if id(char) not in dropped]
        if not span['chars']:
            emptied.add(id(span))
    line['spans'] = [span for span in line.get('spans', []) if id(span) not in emptied]


def find_space_changes(scan: Scan, line: OcrLine) -> None:
    """Find the spaces of a line's text that its measured ink does not show, and those it lacks."""
    matched = match_line_words(scan, line.line, line.ink)
    line.spurious_spaces = find_spurious_spaces(scan, line.line, line.ink, matched)
    line.missing_spaces = (
        find_missing_spaces(
            matched, {id(line.chars[index]) for index in line.object_starts}, line.ink.em
        )
        if matched
        else []
    )
