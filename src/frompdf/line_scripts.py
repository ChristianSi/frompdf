"""Recognize scripts, stacked fractions, and limits in extracted lines.

Small shifted glyphs are annotated as superscripts and subscripts, taking
the other pieces of their visual line as the ordinary reference text.
Denominators stacked below a line's last word, fractions stacked within a
line of a display equation, and limits below its last word are marked, too.
"""

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import replace
from itertools import pairwise
from typing import Literal, cast
from unicodedata import name

from frompdf.line_features import (
    RUNNING_TEXT_MAX_GAP_EM,
    SAME_LINE_SPACE_GAP_EM,
    line_extent,
    same_physical_line,
)
from frompdf.line_typography import (
    Box,
    get_bbox,
    glyph_font_size,
    positioned_box,
    positioned_char_box,
    span_char_text_ranges,
    union_box,
)
from frompdf.models import InlineRange, Line
from frompdf.page_records import Char as PdfTextChar
from frompdf.page_records import Line as PdfTextLine
from frompdf.scripts import AnnotatedText, shifted

# Require at least a 15% size reduction and a center shift of 15% of the
# neighboring ordinary glyph height. Graf's raised markers shift by only 17%;
# Nature's lowered formula digits have a size ratio of about two-thirds.
SCRIPT_MAX_SIZE_RATIO = 0.85
SCRIPT_MIN_CENTER_SHIFT = 0.15
SCRIPT_PUNCTUATION = frozenset('.*∗,;:+−–-=()[]<>/†‡')

# A glyph that can be part of a script: its decoded text offsets, its pdftext
# character, its bbox, and its reported font size.
ScriptGlyph = tuple[int, int, PdfTextChar, Box, float]
ScriptKind = Literal['sup', 'sub']


def positioned_glyphs(line_dict: PdfTextLine) -> list[ScriptGlyph]:
    """Return the visible upright glyphs of a line whose place and size are known."""
    # Entries retain decoded offsets, not raw character indices: ligatures and
    # CRLF normalization can make those differ. Detached accents are repaired
    # before this function is called.
    glyphs: list[ScriptGlyph] = []
    offset = 0
    for span in line_dict.get('spans', []):
        ranges = span_char_text_ranges(span)
        for char in span.get('chars', []):
            if not char.get('char', '').strip() or id(char) not in ranges:
                continue
            if abs(float(char.get('rotation', 0))) > 0.1:
                continue
            box = positioned_char_box(char)
            size = glyph_font_size(char)
            if box is None or box[2] <= box[0] or size is None:
                continue
            start, end = ranges[id(char)]
            glyphs.append((offset + start, offset + end, char, box, size))
        offset += len(span.get('text', ''))
    return glyphs


def script_glyphs(line_dict: PdfTextLine) -> list[ScriptGlyph]:
    """Return the positioned glyphs of a line that could belong to a script."""
    return [
        glyph
        for glyph in positioned_glyphs(line_dict)
        if all(c.isalnum() or c in SCRIPT_PUNCTUATION for c in glyph[2]['char'])
    ]


def script_kind(box: Box, ref_box: Box) -> ScriptKind | None:
    """Return whether a small glyph is raised or lowered relative to an ordinary one."""
    height = ref_box[3] - ref_box[1]
    shift = ((box[1] + box[3]) - (ref_box[1] + ref_box[3])) / (2 * height)
    # A smaller character sitting on the ordinary baseline (e.g. small
    # caps) is not a subscript. Validate direction independently of pdftext
    # flags, which sometimes mislabel lowered C/j as superscripts.
    if (
        -0.8 <= shift <= -SCRIPT_MIN_CENTER_SHIFT
        and box[1] <= ref_box[1] + height * 0.08
        and box[3] < ref_box[3] - height * 0.15
    ):
        return 'sup'
    if (
        SCRIPT_MIN_CENTER_SHIFT <= shift <= 0.8
        and box[3] > ref_box[3] + height * 0.04
        and box[1] > ref_box[1] + height * 0.15
    ):
        return 'sub'
    return None


def glyph_font_name(glyph: ScriptGlyph) -> str | None:
    """Return the name of a glyph's font, if known."""
    return glyph[2].get('font', {}).get('name')


def horizontal_gap(box: Box, other: Box) -> float:
    """Return the horizontal distance between two boxes, zero if they overlap."""
    return max(0.0, other[0] - box[2], box[0] - other[2])


# A script lies within this many heights of an ordinary reference glyph in
# another font.
SCRIPT_MAX_REFERENCE_GAP = 6


def script_runs(glyphs: list[ScriptGlyph], ordinary: list[ScriptGlyph]) -> list[InlineRange]:
    """Return the glyphs that are small and shifted relative to the dominant ordinary ones.

    The dominant size is the one in which most of the width of the ordinary
    glyphs is set, so a short piece such as `1 − p` followed by the subscript
    `ijk` is not judged by its scripts. Each small glyph is compared with the
    nearest ordinary glyph in the same font, anywhere on the line, as glyph
    boxes span the ascent and descent of their font, which differ between
    fonts, as for `γ` from a symbol font before a subscript `species`, or for
    `β` before the subscript `4` in a list of coefficients. Lacking one, the
    nearest ordinary glyph within reach counts.
    """
    sizes: defaultdict[float, float] = defaultdict(float)
    for g in ordinary:
        sizes[round(g[4], 1)] += g[3][2] - g[3][0]
    dominant = max(sizes, key=lambda size: (sizes[size], size))
    if dominant <= 0:
        return []
    references = [g for g in ordinary if abs(g[4] - dominant) <= dominant * 0.08]
    runs: list[InlineRange] = []
    for glyph in glyphs:
        start, end, char, box, _ = glyph
        if glyph[4] > dominant * SCRIPT_MAX_SIZE_RATIO:
            continue

        def distance(reference: ScriptGlyph, box: Box = box) -> float:
            return abs((reference[3][0] + reference[3][2]) / 2 - (box[0] + box[2]) / 2)

        def within_reach(reference: ScriptGlyph, box: Box = box) -> bool:
            ref_box = reference[3]
            return (
                horizontal_gap(box, ref_box) <= (ref_box[3] - ref_box[1]) * SCRIPT_MAX_REFERENCE_GAP
            )

        font_name = glyph_font_name(glyph)
        same_font = [g for g in references if glyph_font_name(g) == font_name]
        reference = min(same_font or references, key=distance)
        if not same_font and not within_reach(reference):
            continue
        ref_box = reference[3]
        kind = script_kind(box, ref_box)
        if kind is None:
            continue
        # Do not apply another script level to an already encoded script glyph.
        if any('SUPERSCRIPT' in name(c, '') or 'SUBSCRIPT' in name(c, '') for c in char['char']):
            continue
        runs.append(InlineRange(start, end, kind))
    return runs


# A fragment is a script of the rest of its visual line if its glyphs are at
# least this size relative to that line's largest ordinary glyphs, as TeX's
# 7 pt scripts of 10 pt text. Drop caps two lines tall or more are larger.
SCRIPT_FRAGMENT_MIN_SIZE_RATIO = 0.6


def plain_glyphs(line_dict: PdfTextLine) -> list[ScriptGlyph]:
    """Return the alphanumeric glyphs of a line that are no scripts within the line itself."""
    glyphs = script_glyphs(line_dict)
    ordinary = [g for g in glyphs if g[2].get('char', '').isalnum()]
    if not ordinary:
        return []
    script_starts = {run.start for run in script_runs(glyphs, ordinary)}
    return [g for g in ordinary if g[0] not in script_starts]


def fragment_references(
    ordinary: list[ScriptGlyph], others: list[ScriptGlyph]
) -> list[ScriptGlyph]:
    """Return the glyphs of the rest of a visual line that a line's glyphs are small next to.

    others holds the glyphs of the rest of the line that are no scripts there,
    so subscripts as in lipics-64's `‖m_Q − m_R‖₂ ≤ C` do not make the
    script size seem ordinary. Glyphs of a script's size next to the largest
    ones are small, as a formula fragment `(s,f)` after `C`. Otherwise the
    dominant size of the rest of the line counts, whose glyphs of that size
    must outnumber those of the fragment. A large initial, such as a drop cap,
    therefore never makes the following text small. An empty list means that
    the glyphs are not small.
    """
    largest = max(g[4] for g in others)
    if largest > 0 and all(
        largest * SCRIPT_FRAGMENT_MIN_SIZE_RATIO <= g[4] <= largest * SCRIPT_MAX_SIZE_RATIO
        for g in ordinary
    ):
        return [g for g in others if abs(g[4] - largest) <= largest * 0.08]

    sizes = Counter(round(g[4], 1) for g in others)
    dominant = max(sizes, key=lambda value: (sizes[value], value))
    references = [g for g in others if abs(g[4] - dominant) <= dominant * 0.08]
    if len(references) > len(ordinary) and all(
        g[4] <= dominant * SCRIPT_MAX_SIZE_RATIO for g in ordinary
    ):
        return references
    return []


def line_script_ranges(
    line_dict: PdfTextLine,
    neighbors: Sequence[PdfTextLine] = (),
    same_line: Sequence[PdfTextLine] = (),
) -> tuple[InlineRange, ...]:
    """Recognize small shifted glyphs, including those inside ordinary spans.

    pdftext sometimes puts scripts into line records of their own. The other
    pieces of the same visual line, given as same_line, then provide the
    ordinary glyphs instead.
    """
    glyphs = script_glyphs(line_dict)
    ordinary = [g for g in glyphs if g[2].get('char', '').isalnum()]
    others = [g for other in same_line for g in plain_glyphs(other)]
    runs = {run.start: run for run in script_runs(glyphs, ordinary)} if ordinary else {}
    line_box = positioned_box(line_dict)
    references = fragment_references(ordinary, others) if others else []
    if references:
        # Judge the fragment against the surrounding text. Scripts of its own,
        # such as the subscript in a superscript `2−c₁`, keep their own level
        # unless they are scripts of the surrounding text too.
        runs.update((run.start, run) for run in script_runs(glyphs, references))
        # A fraction is stacked relative to the complete visual line.
        boxes = [positioned_box(own_line) for own_line in (line_dict, *same_line)]
        known_boxes = [box for box in boxes if box is not None]
        line_box = union_box(known_boxes) if len(known_boxes) == len(boxes) else None
    # A small numerator can look like an inline superscript. Reject only the
    # touching script group when another extraction line is stacked immediately
    # above/below it, preserving unrelated scripts elsewhere on the same line.
    groups: list[list[InlineRange]] = []
    for run in sorted(runs.values(), key=lambda run: run.start):
        if not groups or groups[-1][-1].end != run.start or groups[-1][-1].kind != run.kind:
            groups.append([])
        groups[-1].append(run)
    kept: list[InlineRange] = []
    for group in groups:
        script_box = union_box([g[3] for g in glyphs if group[0].start <= g[0] < group[-1].end])
        if not has_stacked_text(line_box, [line_dict, *same_line], neighbors, script_box, group[0]):
            kept.extend(group)
    return tuple(kept)


def has_stacked_text(
    line_box: Box | None,
    own_lines: Sequence[PdfTextLine],
    neighbors: Sequence[PdfTextLine],
    script_box: Box,
    run: InlineRange,
) -> bool:
    """Avoid interpreting the numerator of a vertically stacked fraction as a script.

    line_box covers the visual line of the script, which consists of own_lines.
    """
    if line_box is None:
        return False
    _, y1, _, y2 = line_box
    for neighbor in neighbors:
        if any(neighbor is own_line for own_line in own_lines):
            continue
        nx1, ny1, nx2, ny2 = get_bbox(neighbor)
        if nx1 is None or ny1 is None or nx2 is None or ny2 is None:
            continue
        if min(script_box[2], nx2) <= max(script_box[0], nx1):
            continue
        gap = ny1 - script_box[3] if run.kind == 'sup' else script_box[1] - ny2
        if not 0 <= gap <= (y2 - y1) * 0.3:
            continue
        # Numerator/denominator centers are much closer than consecutive prose
        # lines. Ignore nearly identical baselines, which can be split blocks.
        distance = abs((y1 + y2 - ny1 - ny2) / 2)
        if min(y2 - y1, ny2 - ny1) * 0.1 < distance < max(y2 - y1, ny2 - ny1) * 0.6:
            return True
    return False


# The denominator of an inline fraction is centered under the numerator, while
# a subscript below a superscript of another width is left-aligned with it, as
# in lipics-64's `R` with `i` above `∗`. Fractions in lipics-51 and lipics-64
# are centered within 0.03 em; the stacked scripts there are off by 0.055 em
# or more. The tolerance is relative to the size of the surrounding text.
STACKED_ALIGNMENT_TOLERANCE_EM = 0.05


def trailing_small_glyph_box(line_dict: PdfTextLine, font_size: float) -> Box | None:
    """Return the box of the visible glyphs ending a line that are small for font_size."""
    boxes: list[Box] = []
    for span in reversed(line_dict.get('spans', [])):
        for char in reversed(span.get('chars', [])):
            if not char.get('char', '').strip():
                continue
            x1, y1, x2, y2 = get_bbox(char)
            if x1 is None or y1 is None or x2 is None or y2 is None:
                return None
            size = float(char.get('font', {}).get('size') or 0.0)
            if size > font_size * SCRIPT_MAX_SIZE_RATIO:
                return union_box(boxes) if boxes else None
            boxes.append((x1, y1, x2, y2))
    return union_box(boxes) if boxes else None


def trailing_stacked_glyph_box(line_dict: PdfTextLine, top: float, font_size: float) -> Box | None:
    """Return the box of the visible glyphs ending a line that lie entirely above top.

    These are the numerator of a fraction set in full size, raised above the
    line's baseline, as `p` over `1 − p` in a display equation. A glyph
    reaching below top, such as a tall parenthesis before the fraction, ends
    the numerator. At least one of its glyphs must not be small for
    font_size, though it may have scripts of its own.
    """
    boxes: list[Box] = []
    full_size = False
    for span in reversed(line_dict.get('spans', [])):
        for char in reversed(span.get('chars', [])):
            if not char.get('char', '').strip():
                continue
            x1, y1, x2, y2 = get_bbox(char)
            if x1 is None or y1 is None or x2 is None or y2 is None:
                return None
            if y2 > top:
                return union_box(boxes) if boxes and full_size else None
            size = glyph_font_size(char)
            full_size = full_size or (size is not None and size > font_size * SCRIPT_MAX_SIZE_RATIO)
            boxes.append((x1, y1, x2, y2))
    return union_box(boxes) if boxes and full_size else None


def stacked_limit_count(page_lines: Sequence[Line], index: int) -> int:
    """Return the number of line records after index that form limits below its last word.

    Limits, as under `argmax` in lipics-64, are records of small text below
    the middle of the line, centered as a whole below its last word, which
    has letters in it. The record after them continues the line after the
    wider of the word and the limits.
    """
    operator = page_lines[index]
    if (
        not operator.words
        or operator.font_size is None
        or operator.x2 is None
        or operator.y1 is None
        or operator.y2 is None
    ):
        return 0
    word = operator.words[-1]
    if not any(char.isalpha() for char in operator.text[word.start : word.end]):
        return 0
    font_size = operator.font_size
    middle = (operator.y1 + operator.y2) / 2
    boxes: list[Box] = []
    end = index + 1
    while end < len(page_lines):
        piece = page_lines[end]
        if (
            piece.page_no != operator.page_no
            or piece.fraction_denominator
            or piece.font_size is None
            or piece.font_size > font_size * SCRIPT_MAX_SIZE_RATIO
            or piece.x1 is None
            or piece.x2 is None
            or piece.y1 is None
            or piece.y2 is None
            or piece.y1 < middle
        ):
            break
        boxes.append((piece.x1, piece.y1, piece.x2, piece.y2))
        end += 1
    if not boxes or end >= len(page_lines):
        return 0
    following = page_lines[end]
    limits = union_box(boxes)
    tolerance = font_size * STACKED_ALIGNMENT_TOLERANCE_EM
    if (
        abs((limits[0] + limits[2]) - (word.x1 + word.x2)) / 2 > tolerance
        or following.x1 is None
        or not same_physical_line(operator, following)
        or not 0 <= following.x1 - max(operator.x2, limits[2]) < font_size * RUNNING_TEXT_MAX_GAP_EM
    ):
        return 0
    return len(boxes)


def fraction_part_scripts(
    line_dict: PdfTextLine, left: float | None = None
) -> tuple[InlineRange, ...]:
    """Return the scripts within a fraction's part in small type, from left on if given.

    They are judged against the largest letters and digits of that part.
    These can take up less width than their scripts, as the `ID` of `ID_max`
    in lipics-51, so the dominant size does not tell them.
    """
    glyphs = [g for g in script_glyphs(line_dict) if left is None or g[3][0] >= left]
    letters = [g for g in glyphs if g[2]['char'].isalnum()]
    largest = max((g[4] for g in letters), default=0.0)
    ordinary = [g for g in letters if g[4] > largest * SCRIPT_MAX_SIZE_RATIO]
    return tuple(script_runs(glyphs, ordinary)) if ordinary else ()


def small_numerator_ranges(
    line_obj: Line, line_dict: PdfTextLine, box: Box, lead: int
) -> tuple[InlineRange, ...]:
    """Return a line's ranges with the numerator in box ending it being no script itself.

    The numerator keeps the scripts within it. lead is the number of
    whitespace characters before the text of the line in its raw text.
    """
    start = min(
        (g[0] - lead for g in positioned_glyphs(line_dict) if g[3][0] >= box[0]),
        default=len(line_obj.text),
    )
    before = tuple(
        replace(run, end=min(run.end, start)) if run.is_script else run
        for run in line_obj.ranges
        if not run.is_script or run.start < start
    )
    return before + tuple(shifted(run, -lead) for run in fraction_part_scripts(line_dict, box[0]))


def fraction_font_size(numerator: Line, following: Line) -> float:
    """Return the font size of the text around a fraction."""
    return max(numerator.font_size or 0.0, following.font_size or 0.0)


def is_small_denominator(denominator: Line, font_size: float) -> bool:
    """Return whether a fraction's denominator is set small for the surrounding font_size."""
    return (denominator.font_size or font_size) <= font_size * SCRIPT_MAX_SIZE_RATIO


def fraction_numerator_box(
    numerator: Line, numerator_dict: PdfTextLine, denominator: Line, following: Line
) -> Box | None:
    """Return the box of a fraction's numerator ending a line if one is centered below it.

    A denominator in small type is centered below small text ending the line
    of its numerator. A denominator in full size is centered below text ending
    that line that lies entirely above it, as in display equations. The text
    following it must continue the line of the numerator after the wider of
    numerator and denominator, so text on the next line never counts as a
    denominator.
    """
    if (
        numerator.y1 is None
        or numerator.y2 is None
        or denominator.x1 is None
        or denominator.x2 is None
        or denominator.y1 is None
        or denominator.y2 is None
        or following.y2 is None
        or numerator.x2 is None
        or following.x1 is None
        or same_physical_line(numerator, denominator)
        or not same_physical_line(numerator, following)
    ):
        return None
    font_size = fraction_font_size(numerator, following)
    fraction_end = max(numerator.x2, denominator.x2)
    if following.x1 - fraction_end >= max(font_size, 1.0) * RUNNING_TEXT_MAX_GAP_EM:
        return None
    if font_size <= 0 or not numerator.y1 < denominator.y1 < max(numerator.y2, following.y2):
        return None
    if is_small_denominator(denominator, font_size):
        box = trailing_small_glyph_box(numerator_dict, font_size)
    else:
        box = trailing_stacked_glyph_box(numerator_dict, denominator.y1, font_size)
    if box is None or box[3] > denominator.y2:
        return None
    tolerance = font_size * STACKED_ALIGNMENT_TOLERANCE_EM
    centered = abs((box[0] + box[2]) - (denominator.x1 + denominator.x2)) / 2 <= tolerance
    left_aligned_scripts = (
        abs(box[0] - denominator.x1) <= tolerance
        and abs((box[2] - box[0]) - (denominator.x2 - denominator.x1)) > tolerance
    )
    return box if centered and not left_aligned_scripts else None


def is_stacked_fraction(before: Line, numerator: Line, denominator: Line) -> bool:
    """Return whether two records form a fraction stacked within the line of the record before.

    In display equations, as `P = |Correct Annotations| / |System Annotations|`
    in ceur-semtab-2024-results, the numerator is a record of its own, raised
    above the line, and the denominator one lowered below it, centered on each
    other. The wider of them starts right after the record before. Both are
    set larger than scripts of the line, which can be stacked alike, as a
    superscript above a subscript of the same width.
    """
    _, top, before_x2, bottom = line_extent(before)
    if (
        top is None
        or bottom is None
        or top >= bottom
        or before_x2 is None
        or not (before.text and numerator.text and denominator.text)
        or numerator.fraction_denominator
        or denominator.fraction_denominator
        or not before.page_no == numerator.page_no == denominator.page_no
    ):
        return False
    boxes = [(line.x1, line.y1, line.x2, line.y2) for line in (numerator, denominator)]
    if any(value is None for box in boxes for value in box):
        return False
    (nx1, ny1, nx2, ny2), (dx1, dy1, dx2, dy2) = cast(list[Box], boxes)
    if before.font_size is None or any(
        part.font_size is None or part.font_size <= before.font_size * SCRIPT_MAX_SIZE_RATIO
        for part in (numerator, denominator)
    ):
        return False
    font_size = max(before.font_size, 1.0)
    middle = (top + bottom) / 2
    start = min(nx1, dx1)
    return (
        ny1 < top
        and (ny1 + ny2) / 2 < middle < (dy1 + dy2) / 2
        and dy2 > bottom
        and ny2 <= dy1 + font_size * STACKED_ALIGNMENT_TOLERANCE_EM
        and abs((nx1 + nx2) - (dx1 + dx2)) / 2 <= font_size * STACKED_ALIGNMENT_TOLERANCE_EM
        and -font_size * 0.25 <= start - before_x2 < font_size * RUNNING_TEXT_MAX_GAP_EM
    )


def stacked_slot(
    numerator: Line, denominator: Line, top: float, bottom: float
) -> tuple[float, float, float, float]:
    """Return the box a fraction stacked within a line takes up in it."""
    lefts = [value for value in (numerator.x1, denominator.x1) if value is not None]
    rights = [value for value in (numerator.x2, denominator.x2) if value is not None]
    return min(lefts), top, max(rights), bottom


def without_space_before_numerator(numerator: Line, box: Box, denominator: Line) -> None:
    """Drop whitespace a PDF puts before a fraction's numerator to center it.

    A numerator narrower than its denominator is centered above it, apart from
    the text before the fraction, as `log( p` in `log(p/(1 − p))`, though the
    denominator starts right after that text. Whitespace before a numerator
    starting the fraction, as in `< 1/2`, separates real words.
    """
    if denominator.x1 is None or numerator.font_size is None:
        return
    font_size = numerator.font_size
    tolerance = font_size * STACKED_ALIGNMENT_TOLERANCE_EM
    if box[0] <= denominator.x1 + tolerance:
        return
    for before, first in pairwise(numerator.words):
        if (
            first.x1 >= box[0] - tolerance
            and before.x2 <= box[0]
            and denominator.x1 - before.x2 < font_size * SAME_LINE_SPACE_GAP_EM
        ):
            text = AnnotatedText(numerator.text, numerator.ranges)
            joined = text.slice(0, before.end) + text.slice(first.start)
            removed = first.start - before.end
            numerator.text, numerator.ranges = joined.text, joined.ranges
            numerator.words = tuple(
                word
                if word.start < first.start
                else replace(word, start=word.start - removed, end=word.end - removed)
                for word in numerator.words
            )
            return
