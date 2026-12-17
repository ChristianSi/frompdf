"""Regroup the lines and blocks of extracted pages where display math sets pieces apart.

pdfium reports the pieces of a display equation as lines of their own
wherever the baseline changes, and the stacked pieces of a tall delimiter
one per line. Text extraction groups them into lines and blocks as running
text, which tears an equation apart. Afterwards, the lines of each page are
taken in the order of the PDF again: the stacked pieces of a tall delimiter
become one line, an equation number set beside a line on another baseline
becomes a line of its own, and the blocks are grouped again, with pieces
set beside a block and equation numbers joining it.
"""

import re
from collections.abc import Sequence

from frompdf.text_extraction import (
    Block,
    Char,
    Line,
    Page,
    Span,
    box_center,
    boxes_overlap,
    group_blocks,
    merge_box,
    sort_blocks,
)

# A span holding nothing but an equation number, as `(1)` or `(2.3a)`.
EQUATION_NUMBER_PATTERN = re.compile(r'\(\d+(?:\.\d+)*[a-z]?\)')
# The pieces of tall delimiters, such as the upper and lower hooks and the
# middle of a brace, which TeX stacks to build a brace spanning several rows,
# and of integral and summation signs.
DELIMITER_PIECES = frozenset(chr(code) for code in range(0x239B, 0x23B4)) | {'⌠', '⌡'}
# A delimiter piece continues the one above it if its top lies at most this
# far from the other's bottom, relative to the other's height.
STACKED_PIECE_TOLERANCE = 0.1
# An equation number set at least this far beside a line, relative to its
# height, on a baseline at least this far off, relative to the larger height,
# starts a line of its own, as beside the denominator of a display fraction
# in ceur-semtab-2024-results. Other text is left alone: the boxes of glyphs
# span the ascent and descent of their fonts, which shifts them between fonts
# on one baseline.
BESIDE_LINE_MIN_GAP = 1.0
BESIDE_LINE_MIN_SHIFT = 0.4
# A line continues the block before it if it starts right of all of the
# block, at most this far from its end relative to the line's height, and
# shares some of the height of the block's last line. The first line of the
# next column lies beside the first lines of a paragraph, not its last line,
# as in jstor, where the gutter is narrower than a line's height.
BESIDE_BLOCK_MAX_GAP = 0.75
# A line may start this far left of the end of the block it continues on its
# right, relative to its height, and the numerator of a fraction this far
# below the top of its denominator.
BESIDE_TOLERANCE = 0.1
LINE_BREAK_CHARS = frozenset('\r\n')


def regroup_pages(page_list: Sequence[Page]) -> None:
    """Regroup the lines and blocks of pages where display math sets pieces apart, in place."""
    for page_dict in page_list:
        page_dict['blocks'] = regroup_blocks(page_dict['blocks'])


def regroup_blocks(blocks: list[Block]) -> list[Block]:
    """Return blocks regrouped from their lines, taken in the order of the PDF."""
    ordered = sorted(blocks, key=first_char_index)
    lines = [line for block in ordered for line in block['lines']]
    lines = split_equation_numbers(join_delimiter_pieces(lines))
    return sort_blocks(join_beside_blocks(group_blocks(lines)))


def first_char_index(block: Block) -> int:
    """Return the pdfium index of the first character of a block."""
    return min(
        (
            char['char_idx']
            for line in block['lines']
            for span in line['spans']
            for char in span['chars']
        ),
        default=0,
    )


def join_delimiter_pieces(lines: list[Line]) -> list[Line]:
    """Join the lines holding the stacked pieces of a tall delimiter into one.

    A line starting with a piece right below the piece ending the line before
    it continues that line; the line break between them is dropped, and spans
    of one font and rotation become one span.
    """
    joined: list[Line] = []
    for line in lines:
        previous = joined[-1] if joined else None
        if previous is not None and is_stacked_piece(last_char(previous), first_char(line)):
            strip_line_break(previous)
            last, first = previous['spans'][-1], line['spans'][0]
            spans = line['spans']
            if last['font'] == first['font'] and last['rotation'] == first['rotation']:
                last['text'] += first['text']
                last['chars'].extend(first['chars'])
                merge_box(last['bbox'], first['bbox'])
                spans = spans[1:]
            previous['spans'].extend(spans)
            merge_box(previous['bbox'], line['bbox'])
        else:
            joined.append(line)
    return joined


def last_char(line: Line) -> Char | None:
    """Return the last character of a line other than a line break."""
    chars = [char for span in line['spans'] for char in span['chars']]
    return next((char for char in reversed(chars) if char['char'] not in LINE_BREAK_CHARS), None)


def first_char(line: Line) -> Char | None:
    """Return the first character of a line."""
    return next((char for span in line['spans'] for char in span['chars']), None)


def strip_line_break(line: Line) -> None:
    """Drop the line break ending a line, in place, with spans left empty.

    pdfium may set the line break in a font of its own.
    """
    spans = line['spans']
    while spans:
        span = spans[-1]
        while span['chars'] and span['chars'][-1]['char'] in LINE_BREAK_CHARS:
            span['chars'].pop()
        span['text'] = span['text'].rstrip('\r\n')
        if span['chars'] or len(spans) == 1:
            break
        spans.pop()


def is_stacked_piece(upper: Char | None, lower: Char | None) -> bool:
    """Return whether a delimiter piece lies right below another one."""
    if upper is None or lower is None:
        return False
    if upper['char'] not in DELIMITER_PIECES or lower['char'] not in DELIMITER_PIECES:
        return False
    upper_box, lower_box = upper['bbox'], lower['bbox']
    height = upper_box[3] - upper_box[1]
    return (
        min(upper_box[2], lower_box[2]) > max(upper_box[0], lower_box[0])
        and abs(lower_box[1] - upper_box[3]) <= height * STACKED_PIECE_TOLERANCE
    )


def split_equation_numbers(lines: list[Line]) -> list[Line]:
    """Split lines before equation numbers set well beside them on another baseline."""
    result: list[Line] = []
    for line in lines:
        current: Line = {'spans': [], 'bbox': list(line['bbox'])}
        parts = [current]
        for span in line['spans']:
            if current['spans'] and is_beside_on_other_baseline(current, span):
                current = {'spans': [], 'bbox': list(span['bbox'])}
                parts.append(current)
            if current['spans']:
                merge_box(current['bbox'], span['bbox'])
            else:
                current['bbox'] = list(span['bbox'])
            current['spans'].append(span)
        result.extend(parts if len(parts) > 1 else [line])
    return result


def is_beside_on_other_baseline(line: Line, span: Span) -> bool:
    """Return whether a span is an equation number well right of a line's text, shifted.

    It is compared with the last span of the line with visible text. Spans
    of whitespace that pdfium adds have no height.
    """
    if not EQUATION_NUMBER_PATTERN.fullmatch(span['text'].strip()):
        return False
    last = next((other for other in reversed(line['spans']) if other['text'].strip()), None)
    if last is None:
        return False
    box, last_box = span['bbox'], last['bbox']
    height = box[3] - box[1]
    larger = max(height, last_box[3] - last_box[1])
    shift = abs(box_center(box)[1] - box_center(last_box)[1])
    return box[0] - last_box[2] >= height * BESIDE_LINE_MIN_GAP > 0 and (
        shift >= larger * BESIDE_LINE_MIN_SHIFT
    )


def join_beside_blocks(blocks: list[Block]) -> list[Block]:
    """Join blocks continuing the block before them on its right, or numbering its equation.

    Text extraction has joined overlapping blocks already; a block that
    overlaps a block grown that way is joined to it as well.
    """
    joined: list[Block] = []
    # Whether the last joined block has grown by a block joined to it.
    grown = False
    for index, block in enumerate(blocks):
        if joined:
            previous = joined[-1]
            first = block['lines'][0]
            if len(block['lines']) > 1:
                following = block['lines'][1]
            elif index + 1 < len(blocks):
                following = blocks[index + 1]['lines'][0]
            else:
                following = None
            if (
                numbers_equation(previous, first)
                or continues_beside(previous, first, following)
                or (grown and boxes_overlap(previous['bbox'], block['bbox']))
            ):
                previous['lines'].extend(block['lines'])
                merge_box(previous['bbox'], block['bbox'])
                grown = True
                continue
        joined.append({'lines': list(block['lines']), 'bbox': list(block['bbox'])})
        grown = False
    return joined


def continues_beside(block: Block, line: Line, next_line: Line | None) -> bool:
    """Return whether a line continues a block on its right, beside its last line.

    A line stacked above the next one, as the numerator of a fraction above
    its denominator, starts where the wider of the two starts.
    """
    box = list(line['bbox'])
    height = box[3] - box[1]
    if next_line is not None:
        below = next_line['bbox']
        if (
            min(box[2], below[2]) > max(box[0], below[0])
            and 0 <= below[1] - box[3] + height * BESIDE_TOLERANCE < height
        ):
            merge_box(box, below)
    block_box = block['bbox']
    last_box = block['lines'][-1]['bbox']
    return (
        height > 0
        and -height * BESIDE_TOLERANCE <= box[0] - block_box[2] <= height * BESIDE_BLOCK_MAX_GAP
        and min(box[3], last_box[3]) > max(box[1], last_box[1])
    )


def numbers_equation(block: Block, line: Line) -> bool:
    """Return whether a line is the number of an equation in a block, set beside it."""
    text = ''.join(span['text'] for span in line['spans']).strip()
    box, block_box = line['bbox'], block['bbox']
    return (
        bool(EQUATION_NUMBER_PATTERN.fullmatch(text))
        and box[0] >= block_box[2]
        and min(box[3], block_box[3]) > max(box[1], block_box[1])
    )
