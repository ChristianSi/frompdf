"""Flatten extracted page data into line records.

Each line gets its geometry, typography, words, and inline bold, italic,
link, and script ranges. Fraction denominators, stacked slots, and limits
are marked as the lines of a page are collected.
"""

import re
from collections.abc import Mapping, Sequence
from itertools import groupby, pairwise
from operator import itemgetter

from frompdf.line_features import line_extent, same_running_text_line
from frompdf.line_scripts import (
    fraction_font_size,
    fraction_numerator_box,
    fraction_part_scripts,
    is_small_denominator,
    is_stacked_fraction,
    line_script_ranges,
    small_numerator_ranges,
    stacked_limit_count,
    stacked_slot,
    without_space_before_numerator,
)
from frompdf.line_typography import (
    average_font_weight,
    dominant_font_name,
    dominant_font_size,
    get_bbox,
    line_emphasis_ranges,
    positioned_char_box,
    round_or_none,
    span_char_text_ranges,
    visible_chars,
)
from frompdf.links import LinkArea, link_at, runs_of_targets
from frompdf.models import InlineRange, Line, Word
from frompdf.page_records import Line as PdfTextLine
from frompdf.page_records import Page
from frompdf.script_groups import grouped_script_ranges
from frompdf.scripts import AnnotatedText


def second_word_x1(line_dict: PdfTextLine) -> float | None:
    """Return where the text following a line's first word and its whitespace starts."""
    seen_word = False
    seen_space = False
    for span in line_dict.get('spans', []):
        for char in span.get('chars', []):
            if not char.get('char', '').strip():
                seen_space = seen_word
            elif seen_space:
                return get_bbox(char)[0]
            else:
                seen_word = True
    return None


def line_words(line_dict: PdfTextLine, lead: int) -> tuple[Word, ...]:
    """Return the words of a line's text with their horizontal extents.

    Offsets refer to the line text without the lead leading whitespace
    characters. Words without any positioned characters are omitted.
    """
    extents: dict[int, tuple[float, float]] = {}
    text_parts: list[str] = []
    offset = -lead
    for span in line_dict.get('spans', []):
        ranges = span_char_text_ranges(span)
        for char in span.get('chars', []):
            x1, _, x2, _ = get_bbox(char)
            if x1 is None or x2 is None or id(char) not in ranges:
                continue
            start, end = ranges[id(char)]
            for position in range(offset + start, offset + end):
                extents[position] = (min(x1, x2), max(x1, x2))
        text_value = span.get('text', '')
        text_parts.append(text_value)
        offset += len(text_value)
    text = ''.join(text_parts)[lead:]
    words: list[Word] = []
    for match in re.finditer(r'\S+', text):
        known = [extents[position] for position in range(*match.span()) if position in extents]
        if known:
            words.append(
                Word(
                    match.start(),
                    match.end(),
                    round(min(x1 for x1, _ in known), 1),
                    round(max(x2 for _, x2 in known), 1),
                )
            )
    return tuple(words)


def line_link_ranges(line_dict: PdfTextLine, areas: Sequence[LinkArea]) -> tuple[InlineRange, ...]:
    """Return the link ranges of a line's raw text, from characters centered within link areas."""
    if not areas:
        return ()
    targets: dict[int, str] = {}
    text_parts: list[str] = []
    offset = 0
    for span in line_dict.get('spans', []):
        ranges = span_char_text_ranges(span)
        for char in span.get('chars', []):
            box = positioned_char_box(char)
            if box is None or id(char) not in ranges or not char.get('char', '').strip():
                continue
            target = link_at(areas, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
            if target is not None:
                start, end = ranges[id(char)]
                for position in range(offset + start, offset + end):
                    targets[position] = target
        text_value = span.get('text', '')
        text_parts.append(text_value)
        offset += len(text_value)
    return tuple(runs_of_targets(''.join(text_parts), targets))


# A tall delimiter, as the brace of cases built from stacked pieces in
# ceur-semtab-2024-results, spans several lines of text, at least this many
# times as tall as its font size.
TALL_DELIMITER_MIN_HEIGHT_RATIO = 1.5


def is_tall_delimiter(line_dict: PdfTextLine) -> bool:
    """Return whether a line record is a single glyph spanning several lines of text."""
    chars = visible_chars(line_dict)
    if len(chars) != 1:
        return False
    _, y1, _, y2 = get_bbox(chars[0])
    size = float(chars[0].get('font', {}).get('size') or 0.0)
    return y1 is not None and y2 is not None and y2 - y1 > size * TALL_DELIMITER_MIN_HEIGHT_RATIO


def has_edge_space(raw_text: str, at_end: bool) -> bool:
    """Return whether raw line text starts or ends with whitespace other than a line end."""
    text = raw_text.rstrip('\r\n') if at_end else raw_text.lstrip('\r\n')
    edge = text[-1:] if at_end else text[:1]
    return edge.isspace()


def iter_lines(
    page_list: Sequence[Page],
    heavy_fonts: frozenset[str] = frozenset(),
    links: Mapping[int, Sequence[LinkArea]] | None = None,
    first_page_no: int = 1,
) -> list[Line]:
    """Flatten pdftext dictionary output into a list of Line records.

    heavy_fonts are the names of fonts recognized as bold by their glyphs.
    links are the areas linking to URIs on each page, by page number. The
    pages are numbered from first_page_no.
    """
    links = links or {}
    line_list: list[Line] = []

    for page_index, page_dict in enumerate(page_list, start=first_page_no):
        previous_x1: float | None = None
        previous_y1: float | None = None
        line_no_on_page = 0
        page_lines: list[tuple[Line, PdfTextLine, list[PdfTextLine], str]] = []

        for block_index, block_dict in enumerate(page_dict.get('blocks', []), start=1):
            for line_dict in block_dict.get('lines', []):
                line_no_on_page += 1

                raw_text = ''.join(
                    span_dict.get('text', '') for span_dict in line_dict.get('spans', [])
                )
                text_value = raw_text.strip()
                x1, y1, x2, y2 = get_bbox(line_dict)

                rel_x = None
                rel_y = None
                if previous_x1 is not None and x1 is not None:
                    rel_x = round(x1 - previous_x1, 1)
                if previous_y1 is not None and y1 is not None:
                    rel_y = round(y1 - previous_y1, 1)

                line_obj = Line(
                    text=text_value,
                    page_no=page_index,
                    block_no=block_index,
                    line_no_on_page=line_no_on_page,
                    font_size=dominant_font_size(line_dict),
                    x1=round_or_none(x1),
                    y1=round_or_none(y1),
                    x2=round_or_none(x2),
                    y2=round_or_none(y2),
                    rel_x=rel_x,
                    rel_y=rel_y,
                    avg_weight=average_font_weight(line_dict, heavy_fonts),
                    font_name=dominant_font_name(line_dict),
                    space_before=bool(text_value) and has_edge_space(raw_text, at_end=False),
                    space_after=bool(text_value) and has_edge_space(raw_text, at_end=True),
                    second_word_x1=round_or_none(second_word_x1(line_dict)),
                    words=line_words(line_dict, len(raw_text) - len(raw_text.lstrip())),
                )
                page_lines.append((line_obj, line_dict, block_dict.get('lines', []), raw_text))

                previous_x1 = x1
                previous_y1 = y1

        # pdftext emits the pieces of a split line of running text
        # consecutively, though not necessarily within one block, nor always
        # from left to right, as in a formula in lipics-64. Scripts are judged
        # against all other pieces of the line.
        # A tall delimiter, which spans several lines, joins none of them.
        visual_lines = [0]
        for (left, left_dict, *_), (right, right_dict, *_) in pairwise(page_lines):
            joined = (
                same_running_text_line(left, right) or same_running_text_line(right, left)
            ) and not (is_tall_delimiter(left_dict) or is_tall_delimiter(right_dict))
            visual_lines.append(visual_lines[-1] + (not joined))
        script_ranges: list[tuple[InlineRange, ...]] = []
        for _, group in groupby(zip(visual_lines, page_lines, strict=False), key=itemgetter(0)):
            pieces = [(line_dict, block_lines) for _, (_, line_dict, block_lines, _) in group]
            script_ranges.extend(
                grouped_script_ranges(
                    [
                        (
                            line_dict,
                            line_script_ranges(
                                line_dict,
                                block_lines,
                                [other for other, _ in pieces if other is not line_dict],
                            ),
                        )
                        for line_dict, block_lines in pieces
                    ]
                )
            )
        for index, (line_obj, line_dict, _, raw_text) in enumerate(page_lines):
            scripts = script_ranges[index]
            emphasis = line_emphasis_ranges(line_dict, heavy_fonts) + line_link_ranges(
                line_dict, links.get(page_index, ())
            )
            annotated = AnnotatedText(raw_text, scripts + emphasis).slice(
                len(raw_text) - len(raw_text.lstrip()), len(raw_text.rstrip())
            )
            line_obj.ranges = annotated.ranges
            numerator_box = (
                fraction_numerator_box(
                    page_lines[index - 1][0],
                    page_lines[index - 1][1],
                    line_obj,
                    page_lines[index + 1][0],
                )
                if 0 < index < len(page_lines) - 1
                else None
            )
            line_obj.fraction_denominator = numerator_box is not None
            if numerator_box is not None:
                # Numerator and denominator are no scripts of the line around
                # them; their own scripts are judged within them. Scripts
                # ending a numerator in full size are its own already.
                numerator, numerator_dict, _, numerator_text = page_lines[index - 1]
                font_size = fraction_font_size(numerator, page_lines[index + 1][0])
                if is_small_denominator(line_obj, font_size):
                    numerator.ranges = small_numerator_ranges(
                        numerator,
                        numerator_dict,
                        numerator_box,
                        len(numerator_text) - len(numerator_text.lstrip()),
                    )
                    own_scripts = fraction_part_scripts(line_dict)
                else:
                    own_scripts = line_script_ranges(line_dict)
                without_space_before_numerator(numerator, numerator_box, line_obj)
                own = AnnotatedText(raw_text, own_scripts + emphasis).slice(
                    len(raw_text) - len(raw_text.lstrip()), len(raw_text.rstrip())
                )
                line_obj.ranges = own.ranges
            line_list.append(line_obj)

        page_line_objs = [line_obj for line_obj, _, _, _ in page_lines]
        for before, numerator, denominator in zip(
            page_line_objs, page_line_objs[1:], page_line_objs[2:], strict=False
        ):
            if is_stacked_fraction(before, numerator, denominator):
                _, top, _, bottom = line_extent(before)
                assert top is not None and bottom is not None
                numerator.slot = denominator.slot = stacked_slot(
                    numerator, denominator, top, bottom
                )
                denominator.fraction_denominator = True
        for index, line_obj in enumerate(page_line_objs):
            if line_obj.stacked_limit or line_obj.fraction_denominator:
                continue
            for limit in page_line_objs[
                index + 1 : index + 1 + stacked_limit_count(page_line_objs, index)
            ]:
                limit.stacked_limit = True

    return line_list
