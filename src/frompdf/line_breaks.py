"""Recognize deliberate line breaks within blocks from line geometry and typography."""

import re
from dataclasses import replace
from itertools import pairwise
from statistics import median

from frompdf.continuations import PageLayout, begins_lowercase, ends_open_sentence
from frompdf.line_features import (
    close_font_size,
    compatible_style,
    continues_closing_face,
    ends_word_break_hyphen,
    is_prose_line,
    is_textual_line,
    same_physical_line,
)
from frompdf.models import Line
from frompdf.page_context import (
    FIT_SLACK_EM,
    MAX_FIRST_LINE_INDENT_EM,
    MIN_FIRST_LINE_INDENT_EM,
    ColumnContext,
    PageContext,
    column_for_line,
    first_word_width,
    has_normal_advance,
    left_aligned_measure_right,
    line_is_short,
    measures_line,
    near,
    percentile_90,
)

# Lines with few letters still carry content, rather than being fragments of
# notation, when they include enough digits, as in dates or postal codes.
MIN_CONTENT_DIGITS = 4

# A line holding nothing but an e-mail address or URL, as in an address card.
LONE_ADDRESS_PATTERN = re.compile(r'^\S*(?:@|://|www\.)\S*$')

# Lines of a list item starting at least this many ems right of the item's
# text, after its marker, are set apart deliberately, as the examples under
# cc-style-guide's items on abbreviations, if the line before them leaves room
# for their first word.
MIN_LIST_ITEM_INDENT_EM = 0.5

# A shared center needs at least this many lines to be convincing.
MIN_CENTERED_LINES = 3

# Lines sharing their center are only centered, rather than justified, when
# their widths differ. Given the tolerance for centers, this also excludes
# left- and right-aligned lines.
MIN_CENTERED_WIDTH_SPREAD_EM = 1.0

# Centered prose, such as an abstract, fills most of its column. Cards, verse,
# and other text set line by line stay well short of it.
MAX_CENTERED_LINE_WIDTH_SHARE = 2 / 3

# A set-off passage, such as quoted verse, has at least this many lines.
MIN_PASSAGE_LINES = 2

# A run-in label of up to three capitalized words, possibly hyphenated, and a
# colon before the text it labels, as "Hex: #ed592f" or "Middle-left: Pearce"
# in cc-style-guide.
RUN_IN_LABEL_PATTERN = re.compile(r"^[A-Z][\w'’-]*(?: [\w'’-]+){0,2}:\s+\S")

# Lines starting with run-in labels at a shared left edge are records set
# line by line, such as colour values or image credits, once a block has at
# least this many. Each such line starts a new line, however narrow the
# measure of the block is.
MIN_LABELED_LINES = 3


def right_aligned_measure_left(line_obj: Line, layout: PageLayout, font_size: float) -> float:
    """Return the usual left edge of page lines sharing a line's right edge."""
    assert line_obj.x1 is not None
    assert line_obj.x2 is not None
    negated_lefts = [
        -other.x1
        for other in layout.lines
        if other.x1 is not None
        and near(other.x2, line_obj.x2, font_size)
        and measures_line(other, line_obj)
    ]
    return -percentile_90(negated_lefts) if negated_lefts else line_obj.x1


def has_line_content(line_obj: Line) -> bool:
    """Return whether a line holds words or numbers rather than a fragment of notation."""
    return (
        is_textual_line(line_obj)
        or sum(character.isdigit() for character in line_obj.text) >= MIN_CONTENT_DIGITS
    )


def may_break_between(
    left: Line,
    right: Line,
    lone_address_starts_line: bool = False,
    set_line_by_line: bool = False,
) -> bool:
    """Return whether nothing rules out a deliberate break between two lines.

    Hyphenated words are never broken, nor are fragments with few letters or
    digits, such as pieces of mathematical notation, nor fractions before their
    denominators, which belong to the line of the numerator. Neither are sentences
    continuing in lower case, unless the lines are known to be set line by
    line, as in verse. With lone_address_starts_line, an e-mail address or
    URL on a line of its own does not count as a continuation.
    """
    return (
        left.page_no == right.page_no
        and not same_physical_line(left, right)
        and not right.fraction_denominator
        and has_line_content(left)
        and has_line_content(right)
        and not ends_word_break_hyphen(left.text)
        and not (
            not set_line_by_line
            and ends_open_sentence(left.text)
            and begins_lowercase(right.text)
            and not (lone_address_starts_line and LONE_ADDRESS_PATTERN.match(right.text))
        )
    )


def leaves_room_for_next_word(
    left: Line, right: Line, layout: PageLayout, min_measure_right: float | None = None
) -> bool:
    """Return whether the first word of right would have fit at the end of left-aligned left.

    The measure is the usual right edge of the page's lines sharing left's
    left edge; min_measure_right is its least right edge, if known.
    """
    if left.x1 is None or left.x2 is None:
        return False
    font_size = left.font_size or layout.context.font_size
    word_width = first_word_width(right)
    if word_width is None:
        return False
    measure_right = left_aligned_measure_right(left, layout.lines, layout.context, font_size)
    if min_measure_right is not None:
        measure_right = max(measure_right, min_measure_right)
    return measure_right - left.x2 >= word_width + font_size * FIT_SLACK_EM


def next_word_fits(
    left: Line, right: Line, layout: PageLayout, min_measure_right: float | None = None
) -> bool:
    """Return whether the first word of right would have fit on the open side of left.

    Wrapped text breaks only when the next word does not fit, so room for it
    is the clearest evidence of a deliberate break. This is tested on the
    open side of left- and right-aligned lines. min_measure_right is the
    least right edge of the measure of left-aligned lines, if known.
    """
    if left.x1 is None or left.x2 is None or right.x1 is None or right.x2 is None:
        return False

    font_size = left.font_size or layout.context.font_size
    word_width = first_word_width(right)
    if word_width is None:
        return False
    needed_room = word_width + font_size * FIT_SLACK_EM
    if near(right.x1, left.x1, font_size):
        return leaves_room_for_next_word(left, right, layout, min_measure_right)
    if near(right.x2, left.x2, font_size):
        # Both lines must be clearly inset, so the indented first line of a
        # justified paragraph never counts as right-aligned.
        measure_left = right_aligned_measure_left(left, layout, font_size)
        return (
            min(left.x1, right.x1) - measure_left > font_size * MAX_FIRST_LINE_INDENT_EM
            and left.x1 - measure_left >= needed_room
        )
    return False


def is_hard_line_break(left: Line, right: Line, layout: PageLayout) -> bool:
    """Return whether right starts a new line by design rather than by wrapping.

    The clearest evidence is room left on the line for the next word.
    Otherwise, a change of font face, weight, or size after a clearly short
    line also marks a deliberate break, unless the next line keeps the face
    that the short line ends in.
    """
    if (
        left.x1 is None
        or left.x2 is None
        or right.x1 is None
        or right.x2 is None
        or not may_break_between(left, right)
    ):
        return False
    if next_word_fits(left, right, layout):
        return True

    font_size = left.font_size or layout.context.font_size
    column = column_for_line(left, layout.context)
    return (
        column is not None
        and not compatible_style(left, right)
        and not continues_closing_face(left, right)
        and line_is_short(left, column, font_size)
    )


def physical_line_extents(line_list: list[Line]) -> list[tuple[float, float]] | None:
    """Return the left and right edges of each visual line, if all are positioned."""
    extents: list[tuple[float, float]] = []
    for previous, line_obj in zip([None, *line_list], line_list, strict=False):
        if line_obj.x1 is None or line_obj.x2 is None:
            return None
        if previous is not None and same_physical_line(previous, line_obj):
            extents[-1] = (extents[-1][0], line_obj.x2)
        else:
            extents.append((line_obj.x1, line_obj.x2))
    return extents


def centered_layout_column(
    extents: list[tuple[float, float]], context: PageContext
) -> ColumnContext | None:
    """Return the widest established column spanning centered lines.

    Short centered lines can establish a narrow column from their own left
    edges. Their width has to be judged against the body column holding them,
    or they look like prose filling that narrow column.
    """
    left = min(extent[0] for extent in extents)
    right = max(extent[1] for extent in extents)
    return max(
        (column for column in context.columns if column.left <= left and column.right >= right),
        key=lambda column: column.width,
        default=None,
    )


def is_centered_line_layout(line_list: list[Line], layout: PageLayout) -> bool:
    """Return whether a block consists of short lines centered on a common axis.

    Without an open side, the measure of centered text is unknown, so the room
    left on a line says nothing about wrapping. Lines of differing widths
    sharing a center, all staying well short of their column, suggest text set
    line by line instead, as in address cards.
    """
    if len({line_obj.page_no for line_obj in line_list}) != 1:
        return False
    extents = physical_line_extents(line_list)
    if extents is None or len(extents) < MIN_CENTERED_LINES:
        return False
    column = centered_layout_column(extents, layout.context)
    if column is None:
        # Centered front matter can straddle two body columns, where no single
        # column spans all its lines. Fall back to the column of its first line.
        column = column_for_line(line_list[0], layout.context)
    if column is None:
        return False

    font_size = max(line_obj.font_size or layout.context.font_size for line_obj in line_list)
    centers = [(left + right) / 2 for left, right in extents]
    center = median(centers)
    widths = [right - left for left, right in extents]
    return (
        all(near(line_center, center, font_size) for line_center in centers)
        and max(widths) - min(widths) >= font_size * MIN_CENTERED_WIDTH_SPREAD_EM
        and max(widths) <= column.width * MAX_CENTERED_LINE_WIDTH_SHARE
    )


def starts_right_of_item_text(right: Line, first: Line, item_text_x1: float) -> bool:
    """Return whether a line of a list item starts clearly right of the item's text."""
    font_size = first.font_size or 0.0
    return (
        right.page_no == first.page_no
        and right.x1 is not None
        and right.x1 >= item_text_x1 + font_size * MIN_LIST_ITEM_INDENT_EM
    )


def labeled_record_break_ids(line_list: list[Line], context: PageContext) -> set[int]:
    """Return the IDs of lines followed by a line starting with a run-in label of a record.

    Only blocks with several such lines at one left edge on one page count,
    so a label at the start of a wrapped line of prose does not. The label is
    the evidence, so the line before it may be short, as the "BY." ending a
    wrapped credit in cc-style-guide, unless it ends in a word-break hyphen.
    """
    starts = [pieces[0] for pieces in visual_lines(line_list)]
    labeled = [
        index for index, line_obj in enumerate(starts) if RUN_IN_LABEL_PATTERN.match(line_obj.text)
    ]
    if len(labeled) < MIN_LABELED_LINES:
        return set()
    first = starts[labeled[0]]
    font_size = first.font_size or context.font_size
    if not all(
        starts[index].page_no == first.page_no
        and near(starts[index].x1, first.x1 or 0.0, font_size)
        for index in labeled
    ):
        return set()
    previous_of = {id(right): left for left, right in pairwise(line_list)}
    return {
        id(left)
        for index in labeled
        if (left := previous_of.get(id(starts[index]))) is not None
        and not ends_word_break_hyphen(left.text)
    }


def hard_line_break_ids(
    line_list: list[Line],
    layouts: dict[int, PageLayout],
    item_text_x1: float | None = None,
    passage: bool = False,
) -> set[int]:
    """Return the IDs of a block's lines that are followed by a deliberate line break.

    A block of short centered lines is set line by line: once that layout is
    recognized, every line end is deliberate unless it is ruled out.
    item_text_x1 is where the text of a list item starts after its marker.
    Lines starting right of it follow a break if the line before them left
    room for their first word, as wrapped lines never do; the continuation
    lines of some lists, such as bibliographies, are indented past the item's
    text. The first line of an item is also measured from there, where the
    lines continuing the item show how far its text reaches; lines starting at
    the marker may all be short, as in ceur-semtab's list of datasets.
    In a passage set off line by line, such as quoted verse, every line
    leaving room for the next word ends deliberately, even where a sentence
    continues in lower case.
    The last piece of a visual line that pdftext split is measured from where
    the visual line starts, as after the superscript opening an affiliation.
    Lines of records starting with run-in labels each start a new line.
    """
    line_starts = {
        id(piece): pieces[0].x1 for pieces in visual_lines(line_list) for piece in pieces
    }
    whole_lefts = {
        id(line_obj): replace(line_obj, x1=line_starts[id(line_obj)]) for line_obj in line_list
    }
    hard_break_ids = {
        id(left)
        for left, right in pairwise(line_list)
        if is_hard_line_break(whole_lefts[id(left)], right, layouts[left.page_no])
        or (
            item_text_x1 is not None
            and left is line_list[0]
            and is_hard_line_break(replace(left, x1=item_text_x1), right, layouts[left.page_no])
        )
        or (
            item_text_x1 is not None
            and starts_right_of_item_text(right, line_list[0], item_text_x1)
            and may_break_between(left, right)
            and leaves_room_for_next_word(whole_lefts[id(left)], right, layouts[left.page_no])
        )
    }
    if line_list:
        hard_break_ids |= labeled_record_break_ids(line_list, layouts[line_list[0].page_no].context)
    if line_list and is_centered_line_layout(line_list, layouts[line_list[0].page_no]):
        hard_break_ids.update(
            id(left)
            for left, right in pairwise(line_list)
            if may_break_between(left, right, lone_address_starts_line=True)
        )
    if passage:
        for left_pieces, right_pieces in pairwise(visual_lines(line_list)):
            left, right = left_pieces[-1], right_pieces[0]
            layout = layouts[left.page_no]
            if may_break_between(left, right, set_line_by_line=True) and next_word_fits(
                whole_visual_line(left_pieces),
                whole_visual_line(right_pieces),
                layout,
                passage_measure_right(left_pieces[0], layout.context),
            ):
                hard_break_ids.add(id(left))
    return hard_break_ids


def visual_lines(line_list: list[Line]) -> list[list[Line]]:
    """Group consecutive pieces of the same visual line."""
    grouped: list[list[Line]] = []
    for line_obj in line_list:
        if grouped and same_physical_line(grouped[-1][-1], line_obj):
            grouped[-1].append(line_obj)
        else:
            grouped.append([line_obj])
    return grouped


def whole_visual_line(pieces: list[Line]) -> Line:
    """Return a line record spanning all pieces of a visual line."""
    return replace(pieces[0], text=' '.join(piece.text for piece in pieces), x2=pieces[-1].x2)


def passage_measure_right(line_obj: Line, context: PageContext) -> float | None:
    """Return the least right edge of the measure of a passage set off from its column.

    Quotations are inset on the left and at most as far on the right, which
    matters where no line at their left edge shows how far the measure reaches.
    """
    column = column_for_line(line_obj, context)
    if column is None or line_obj.x1 is None:
        return None
    return column.right - (line_obj.x1 - column.left)


def is_passage_line(line_obj: Line, context: PageContext) -> bool:
    """Return whether a visual line is set off from the body in smaller, inset type."""
    if line_obj.x1 is None or line_obj.font_size is None or not is_prose_line(line_obj):
        return False
    column = column_for_line(line_obj, context)
    return (
        column is not None
        and line_obj.font_size < context.font_size
        and not close_font_size(line_obj.font_size, context.font_size)
        and line_obj.x1 - column.left >= line_obj.font_size * MIN_FIRST_LINE_INDENT_EM
    )


def continues_passage(previous: Line, current: Line, context: PageContext) -> bool:
    """Return whether current continues a set-off passage on the next line."""
    font_size = current.font_size or context.font_size
    return (
        previous.page_no == current.page_no
        and near(current.x1, previous.x1 or 0.0, font_size)
        and compatible_style(previous, current)
        and has_normal_advance(previous, current, context)
    )


def text_resumes_after(whole_lines: list[Line], run: list[int], context: PageContext) -> bool:
    """Return whether body text follows a passage in its column on the same page.

    Quotations are embedded in the text, so it resumes after them, possibly
    after further stanzas at the same left edge. Small inset print ending a
    page, such as unrecognized notes, or above a title, such as a letterhead,
    is not.
    """
    first = whole_lines[run[0]]
    font_size = first.font_size or context.font_size
    for following in whole_lines[run[-1] + 1 :]:
        if is_passage_line(following, context) and near(following.x1, first.x1 or 0.0, font_size):
            continue
        return close_font_size(following.font_size, context.font_size) and column_for_line(
            following, context
        ) == column_for_line(first, context)
    return False


def line_by_line_passages(layouts: dict[int, PageLayout]) -> dict[int, int]:
    """Map the IDs of lines in passages set off line by line to the ID of their first line.

    Such passages, as verse quoted in prose, are set in smaller type, inset
    from the column margin, and evenly spaced at a shared left edge. Most of
    their lines end where the next line's first word would still have fit,
    unlike quoted prose, which wraps, and body text resumes after them.
    pdftext tends to split them into blocks of a line or two, and they need
    not have spacing or indents to separate them from the text around them
    otherwise. A gap, as between stanzas, ends a passage.
    """
    passage_of_line: dict[int, int] = {}
    for layout in layouts.values():
        context = layout.context
        page_lines = visual_lines(list(layout.lines))
        whole_lines = [whole_visual_line(pieces) for pieces in page_lines]
        runs: list[list[int]] = []
        for index, current in enumerate(whole_lines):
            if not is_passage_line(current, context):
                continue
            if not (
                runs
                and runs[-1][-1] == index - 1
                and continues_passage(whole_lines[index - 1], current, context)
            ):
                runs.append([])
            runs[-1].append(index)
        for run in runs:
            measure_right = passage_measure_right(whole_lines[run[0]], context)
            fitting = sum(
                next_word_fits(whole_lines[left], whole_lines[right], layout, measure_right)
                for left, right in pairwise(run)
            )
            if (
                len(run) >= MIN_PASSAGE_LINES
                and fitting * 2 > len(run) - 1
                and text_resumes_after(whole_lines, run, context)
            ):
                passage_of_line.update(
                    (id(piece), id(page_lines[run[0]][0]))
                    for index in run
                    for piece in page_lines[index]
                )
    return passage_of_line
