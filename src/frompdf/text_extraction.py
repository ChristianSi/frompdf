"""Read the text of PDF pages as blocks of lines of spans of characters.

The characters of each page are read from pdfium with their boxes, fonts,
and rotations, and grouped into spans of one font, lines, and blocks, which
are put into a rough reading order. Boxes are in points from the top left
of the page as displayed.

Adapted from pdftext 0.7.0 (https://github.com/datalab-to/pdftext),
Copyright 2024 Vikas Paruchuri, licensed under the Apache License 2.0; see
LICENSE-pdftext.txt. Changes: rewritten without numpy, reduced to the
dictionary output with characters that frompdf uses, without links, script
flags, or parallel workers, and characters outside the Basic Multilingual
Plane, which pdfium reports as the two halves of a UTF-16 surrogate pair,
are combined instead of replaced half by half.
"""

import math
import statistics
import unicodedata
from ctypes import byref, c_double, c_int, create_string_buffer
from itertools import pairwise
from pathlib import Path
from typing import Any, TypedDict

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

Bbox = list[float]
Font = dict[str, Any]


class Char(TypedDict):
    bbox: Bbox
    char: str
    rotation: float
    font: Font
    # The pdfium index of the character; a combined surrogate pair has the
    # index of its first half.
    char_idx: int


class Span(TypedDict):
    bbox: Bbox
    text: str
    font: Font
    chars: list[Char]
    rotation: float


class Line(TypedDict):
    spans: list[Span]
    bbox: Bbox


class Block(TypedDict):
    lines: list[Line]
    bbox: Bbox


class Page(TypedDict):
    page: int
    bbox: Bbox
    width: int
    height: int
    blocks: list[Block]
    rotation: int


REPLACEMENT_CHARACTER = 0xFFFD
HIGH_SURROGATES = range(0xD800, 0xDC00)
LOW_SURROGATES = range(0xDC00, 0xE000)
# pdfium reports a hyphen ending a line as code 2.
HYPHEN_CODE = 2
NEWLINE_CODE = 10
# Words end after these codes when looking for words drawn twice.
WORD_BREAK_CODES = frozenset({HYPHEN_CODE, NEWLINE_CODE, 32})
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

LIGATURES = {
    'ﬀ': 'ff',
    'ﬃ': 'ffi',
    'ﬄ': 'ffl',
    'ﬁ': 'fi',
    'ﬂ': 'fl',
    'ﬆ': 'st',
    'ﬅ': 'st',
}
TEXT_TRANSLATION = str.maketrans(
    {
        **{char: ' ' for char in (' ', '￾', '﻿', '\xa0')},
        '\r': '\n',
        **LIGATURES,
    }
)
KEPT_CONTROL_CHARS = frozenset('\x02\n\r\f\t ')


class RawChar:
    """A character as read from pdfium, with its box in display coordinates."""

    __slots__ = ('box', 'char', 'code', 'font_id', 'index', 'rotation')

    def __init__(
        self, char: str, code: int, rotation: float, box: Bbox, font_id: int, index: int
    ) -> None:
        self.char = char
        self.code = code
        self.rotation = rotation
        self.box = box
        self.font_id = font_id
        self.index = index


def font_info(text_page_raw: Any, index: int, buffer: Any, flags: c_int) -> tuple[str, int]:
    """Return the font name and flags of a character, reusing the given buffers."""
    buffer_size = len(buffer)
    length = pdfium_c.FPDFText_GetFontInfo(text_page_raw, index, buffer, buffer_size, byref(flags))
    if length > buffer_size:
        buffer = create_string_buffer(length)
        pdfium_c.FPDFText_GetFontInfo(text_page_raw, index, buffer, length, byref(flags))
    if length <= 0:
        return '', 0
    return buffer.value.decode('utf-8', errors='replace'), flags.value


def display_box(
    box: tuple[float, float, float, float],
    page_bbox: Bbox,
    page_width: int,
    page_height: int,
    page_rotation: int,
) -> Bbox:
    """Return a box from PDF coordinates in points from the top left of the displayed page."""
    left, bottom, right, top = box
    x_start, y_start = page_bbox[0], page_bbox[1]
    cx_start = left - x_start
    cx_end = right - x_start
    ty_start = page_height - (bottom - y_start)
    ty_end = page_height - (top - y_start)
    x0, x1 = min(cx_start, cx_end), max(cx_start, cx_end)
    y0, y1 = min(ty_start, ty_end), max(ty_start, ty_end)
    if page_rotation == 90:
        x0, y0, x1, y1 = page_height - y1, x0, page_height - y0, x1
    elif page_rotation == 180:
        x0, y0, x1, y1 = page_width - x1, page_height - y1, page_width - x0, page_height - y0
    elif page_rotation == 270:
        x0, y0, x1, y1 = y0, page_width - x1, y1, page_width - x0
    else:
        return [x0, y0, x1, y1]
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


def decode_code_units(code: int, next_code: int | None) -> tuple[int, int]:
    """Return the character starting with a UTF-16 code unit and the number of units it takes.

    A high surrogate followed by a low one is combined with it. A surrogate
    without its other half, as from a broken Unicode mapping, becomes a
    replacement character.
    """
    if code in HIGH_SURROGATES and next_code is not None and next_code in LOW_SURROGATES:
        return 0x10000 + ((code - HIGH_SURROGATES.start) << 10) + next_code - (
            LOW_SURROGATES.start
        ), 2
    if code in HIGH_SURROGATES or code in LOW_SURROGATES:
        return REPLACEMENT_CHARACTER, 1
    return code, 1


def read_chars(
    text_page: pdfium.PdfTextPage, page_bbox: Bbox, page_rotation: int
) -> tuple[list[RawChar], list[Font]]:
    """Return the characters of a text page and the fonts they use.

    Fonts are interned per page: characters with the same font name, flags,
    size, and weight share one font dict. A character outside the Basic
    Multilingual Plane, which pdfium reports as the two halves of a UTF-16
    surrogate pair, takes the box, font, and index of its first half.
    """
    count = text_page.count_chars()
    page_width = math.ceil(abs(page_bbox[2] - page_bbox[0]))
    page_height = math.ceil(abs(page_bbox[3] - page_bbox[1]))
    raw = text_page.raw
    loose_rect = pdfium_c.FS_RECTF()
    tight_left, tight_bottom, tight_right, tight_top = (
        c_double(),
        c_double(),
        c_double(),
        c_double(),
    )
    font_buffer = create_string_buffer(256)
    font_flags = c_int()
    fonts: list[Font] = []
    font_ids: dict[tuple[str, int, float, int], int] = {}
    chars: list[RawChar] = []

    index = 0
    while index < count:
        code = pdfium_c.FPDFText_GetUnicode(raw, index)
        next_code = None
        if code in HIGH_SURROGATES and index + 1 < count:
            next_code = pdfium_c.FPDFText_GetUnicode(raw, index + 1)
        code, units = decode_code_units(code, next_code)

        rotation = pdfium_c.FPDFText_GetCharAngle(raw, index)
        if rotation == 0:
            ok = pdfium_c.FPDFText_GetLooseCharBox(raw, index, loose_rect)
            box = (loose_rect.left, loose_rect.bottom, loose_rect.right, loose_rect.top)
        else:
            ok = pdfium_c.FPDFText_GetCharBox(
                raw, index, tight_left, tight_right, tight_bottom, tight_top
            )
            box = (tight_left.value, tight_bottom.value, tight_right.value, tight_top.value)
        if not ok:
            raise pdfium.PdfiumError('Failed to get charbox.')

        font_name, flags = font_info(raw, index, font_buffer, font_flags)
        size = pdfium_c.FPDFText_GetFontSize(raw, index)
        weight = pdfium_c.FPDFText_GetFontWeight(raw, index)
        font_key = (font_name, flags, size, weight)
        font_id = font_ids.get(font_key)
        if font_id is None:
            font_id = font_ids[font_key] = len(fonts)
            fonts.append({'name': font_name, 'flags': flags, 'size': size, 'weight': weight})

        chars.append(
            RawChar(
                chr(code),
                code,
                rotation,
                display_box(box, page_bbox, page_width, page_height, page_rotation),
                font_id,
                index,
            )
        )
        index += units
    return chars, fonts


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
            or previous.code in WORD_BREAK_CODES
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
            previous_code = groups[-1][-1].code
            x0, y0, x1, y1 = boxes[-1]
            height = y1 - y0
            if not (
                char.font_id != first.font_id
                or char.rotation != first.rotation
                or previous_code in (HYPHEN_CODE, NEWLINE_CODE)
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
            'chars': [
                {
                    'bbox': list(char.box),
                    'char': char.char,
                    'rotation': char.rotation,
                    'font': fonts[char.font_id],
                    'char_idx': char.index,
                }
                for char in group
            ],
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
            if line['spans'][-1]['text'].endswith(('\n', '\x02')):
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


def keeps_char(char: str) -> bool:
    """Return whether span text keeps a character, dropping other control characters.

    Unicode's other categories, dropped here, include private-use and
    unassigned characters.
    """
    return not unicodedata.category(char).startswith('C') or char in KEPT_CONTROL_CHARS


def span_text(text: str) -> str:
    """Return the text of a span from its characters.

    Spaces are normalized, ligatures expanded, and control characters
    dropped; a line-end hyphen becomes a hyphen and a line break.
    """
    text = text.replace('\r\n', '\n').translate(TEXT_TRANSLATION)
    text = ''.join(char for char in text if keeps_char(char))
    return text.replace('\x02', '-\n')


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
                span['text'] = span_text(span['text'])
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
