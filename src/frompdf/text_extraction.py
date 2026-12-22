"""Read the text of PDF pages as blocks of lines of spans of characters.

The characters of each page are read from pdfium with their boxes, fonts,
and rotations, and grouped into spans of one font, lines, and blocks, which
are put into a rough reading order. Boxes are in points from the top left
of the page as displayed.

Adapted from pdftext 0.7.0 (https://github.com/datalab-to/pdftext),
Copyright 2024 Vikas Paruchuri, licensed under the Apache License 2.0; see
LICENSE-pdftext.txt. Changes: rewritten without numpy, reduced to the
dictionary output with characters that frompdf uses, without links, script
flags, or parallel workers. Reading the characters and building the text of
spans were replaced by frompdf's own code in `pdf_chars.py` and
`span_text.py`, which no longer takes glyphs without a Unicode mapping for
line ends.
"""

import math
import statistics
from itertools import pairwise
from pathlib import Path

import pypdfium2 as pdfium

from frompdf.page_records import Bbox, Block, Font, Line, Page, Span
from frompdf.pdf_chars import (
    RawChar,
    char_record,
    ends_line,
    ends_word,
    read_chars,
    record_ends_line,
    span_font,
)
from frompdf.span_text import span_text

# A character starts a new span as a superscript if its top lies above the
# span by more than this share of the span's height, its bottom within this
# share of the height from the span's top, and it follows the span.
LINE_DISTANCE_THRESHOLD = 0.1
SUPERSCRIPT_HEIGHT_THRESHOLD = 0.7
# Lines join a block if their centers lie within this factor of the median
# distances between the centers of consecutive lines of the page.
BLOCK_GAP_TOLERANCE = 1.5
# Blocks whose tops round to the same multiple of this are sorted left to right.
SORT_TOLERANCE = 1.25


def deduplicate_chars(chars: list[RawChar]) -> list[RawChar]:
    """Drop words drawn again with the same font and rotation at the same place.

    Some PDFs draw text twice to make it look bold. A word ends after a
    space, line break, or line-end hyphen, and where the font or rotation
    changes; its box is rounded to whole points.
    """
    words: list[list[RawChar]] = []
    for index, char in enumerate(chars):
        previous = chars[index - 1] if index else None
        if (
            previous is None
            or ends_word(previous)
            or char.font_id != previous.font_id
            or char.rotation != previous.rotation
        ):
            words.append([char])
        else:
            words[-1].append(char)

    seen: set[tuple[tuple[float, ...], str, float, int]] = set()
    kept: list[RawChar] = []
    for word in words:
        box = (
            round(min(char.box[0] for char in word), 0),
            round(min(char.box[1] for char in word), 0),
            round(max(char.box[2] for char in word), 0),
            round(max(char.box[3] for char in word), 0),
        )
        key = (box, ''.join(char.char for char in word), word[0].rotation, word[0].font_id)
        if key not in seen:
            seen.add(key)
            kept.extend(word)
    return kept


def group_spans(chars: list[RawChar], fonts: list[Font]) -> list[Span]:
    """Group characters into spans of one font and rotation.

    A span also ends after a line break or a line-end hyphen, and before a
    character set as a superscript after it.
    """
    groups: list[list[RawChar]] = []
    boxes: list[Bbox] = []
    for char in chars:
        if groups:
            first = groups[-1][0]
            previous = groups[-1][-1]
            x0, y0, x1, y1 = boxes[-1]
            height = y1 - y0
            if not (
                char.font_id != first.font_id
                or char.rotation != first.rotation
                or ends_line(previous)
                or (
                    char.box[1] < y0 - height * LINE_DISTANCE_THRESHOLD
                    and char.box[3] < height * SUPERSCRIPT_HEIGHT_THRESHOLD + y0
                    and char.box[0] > x1
                )
            ):
                groups[-1].append(char)
                merge_box(boxes[-1], char.box)
                continue
        groups.append([char])
        boxes.append(list(char.box))

    return [
        {
            'bbox': box,
            'text': ''.join(char.char for char in group),
            'font': fonts[group[0].font_id],
            'rotation': group[0].rotation,
            'chars': [char_record(char, fonts) for char in group],
        }
        for group, box in zip(groups, boxes, strict=True)
    ]


def merge_box(box: Bbox, other: Bbox) -> Bbox:
    """Extend a box to cover another one, in place, and return it."""
    box[0] = min(box[0], other[0])
    box[1] = min(box[1], other[1])
    box[2] = max(box[2], other[2])
    box[3] = max(box[3], other[3])
    return box


def box_center(box: Bbox) -> tuple[float, float]:
    """Return the center of a box."""
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def boxes_overlap(box: Bbox, other: Bbox) -> bool:
    """Return whether a box with an area shares some area with another box."""
    if (box[2] - box[0]) * (box[3] - box[1]) <= 0:
        return False
    overlap_x = max(0, min(box[2], other[2]) - max(box[0], other[0]))
    overlap_y = max(0, min(box[3], other[3]) - max(box[1], other[1]))
    return overlap_x * overlap_y > 0


def group_lines(spans: list[Span]) -> list[Line]:
    """Group spans into lines.

    A line ends after a span ending in a line break or a line-end hyphen,
    before a span set roughly perpendicular to it, and before a span starting
    below it.
    """
    lines: list[Line] = []
    line_rotations: list[float] = []
    for span in spans:
        if lines:
            line = lines[-1]
            rotation = line_rotations[-1]
            if record_ends_line(line['spans'][-1]['chars'][-1]):
                pass
            elif span['rotation'] != rotation and is_perpendicular(span['rotation'], rotation):
                pass
            elif span['bbox'][1] > line['bbox'][3]:
                pass
            else:
                line['spans'].append(span)
                merge_box(line['bbox'], span['bbox'])
                continue
        lines.append({'spans': [span], 'bbox': list(span['bbox'])})
        line_rotations.append(span['rotation'])
    return lines


def is_perpendicular(rotation: float, other: float) -> bool:
    """Return whether two rotations in radians differ by 45 to 135 degrees.

    pdfium reports text drawn with a negative scale as turned by 180 degrees,
    which still continues the line.
    """
    difference = abs(rotation - other) % (2 * math.pi)
    difference = min(difference, 2 * math.pi - difference)
    return math.radians(45) <= difference <= math.radians(135)


def group_blocks(lines: list[Line]) -> list[Block]:
    """Group lines into blocks by the distances between their centers."""
    if not lines:
        return []
    centers = [box_center(line['bbox']) for line in lines]
    x_diffs = [abs(after[0] - before[0]) for before, after in pairwise(centers)]
    y_diffs = [abs(after[1] - before[1]) for before, after in pairwise(centers)]
    allowed_x_gap = ((statistics.median(x_diffs) if x_diffs else 0) or 0.1) * BLOCK_GAP_TOLERANCE
    allowed_y_gap = ((statistics.median(y_diffs) if y_diffs else 0) or 0.1) * BLOCK_GAP_TOLERANCE

    blocks: list[Block] = []
    for line in lines:
        if blocks and joins_block(blocks[-1], line, allowed_x_gap, allowed_y_gap):
            blocks[-1]['lines'].append(line)
            merge_box(blocks[-1]['bbox'], line['bbox'])
        else:
            blocks.append({'lines': [line], 'bbox': list(line['bbox'])})

    # Overlapping blocks are merged in the order of the PDF.
    merged: list[Block] = []
    for block in blocks:
        if merged and boxes_overlap(merged[-1]['bbox'], block['bbox']):
            previous = merged[-1]
            merged[-1] = {
                'lines': previous['lines'] + block['lines'],
                'bbox': merge_box(previous['bbox'], block['bbox']),
            }
        else:
            merged.append(block)
    return merged


def joins_block(block: Block, line: Line, allowed_x_gap: float, allowed_y_gap: float) -> bool:
    """Return whether a line continues a block."""
    last_box = block['lines'][-1]['bbox']
    box = line['bbox']
    last_center, center = box_center(last_box), box_center(box)
    x_diff = abs(center[0] - last_center[0])
    y_diff = abs(center[1] - last_center[1])
    if x_diff <= allowed_x_gap and y_diff <= allowed_y_gap:
        return True
    # A first line is often indented, and a last line may end short.
    if len(block['lines']) == 1 and last_box[0] > box[0] and y_diff <= allowed_y_gap:
        return True
    if last_box[2] > box[2] and y_diff <= allowed_y_gap:
        return True
    # Inline math can split a line into lines following each other closely.
    if y_diff < allowed_y_gap * 0.2 and last_box[2] > box[0]:
        return True
    return boxes_overlap(block['bbox'], box)


def sort_blocks(blocks: list[Block]) -> list[Block]:
    """Sort blocks top to bottom, and left to right where their tops are close."""
    groups: dict[float, list[Block]] = {}
    for block in blocks:
        groups.setdefault(round(block['bbox'][1] / SORT_TOLERANCE) * SORT_TOLERANCE, []).append(
            block
        )
    return [
        block
        for _, group in sorted(groups.items())
        for block in sorted(group, key=lambda block: block['bbox'][0])
    ]


def read_page(pdf: pdfium.PdfDocument, page_no: int) -> Page:
    """Return the text of a page as blocks in a rough reading order."""
    pdf_page = pdf[page_no]
    text_page = None
    try:
        text_page = pdf_page.get_textpage()
        page_bbox = list(pdf_page.get_bbox())
        try:
            rotation = pdf_page.get_rotation()
        except pdfium.PdfiumError:
            rotation = 0
        chars, fonts = read_chars(text_page, page_bbox, rotation)
        spans = group_spans(deduplicate_chars(chars), fonts)
        blocks = group_blocks(group_lines(spans))
    finally:
        if text_page is not None:
            text_page.close()
        pdf_page.close()

    for block in blocks:
        for line in block['lines']:
            for span in line['spans']:
                span['text'] = span_text(span)
                span['font'] = span_font(span)
    width = math.ceil(abs(page_bbox[2] - page_bbox[0]))
    height = math.ceil(abs(page_bbox[1] - page_bbox[3]))
    if rotation in (90, 270):
        width, height = height, width
        page_bbox = [page_bbox[1], page_bbox[0], page_bbox[3], page_bbox[2]]
    return {
        'page': page_no,
        'bbox': page_bbox,
        'width': width,
        'height': height,
        'blocks': sort_blocks(blocks),
        'rotation': rotation,
    }


def extract_pages(input_path: str | Path) -> list[Page]:
    """Return the text of all pages of a PDF."""
    pdf = pdfium.PdfDocument(input_path)
    try:
        return [read_page(pdf, page_no) for page_no in range(len(pdf))]
    finally:
        pdf.close()
