"""Read typography and geometry from the extracted pdftext dictionaries.

The font sizes, names, weights, and faces of spans and lines become the
geometry and the bold and italic ranges of line records. The box and
character helpers here are shared by the line and glyph repair modules.
"""

import math
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from difflib import SequenceMatcher
from typing import Literal
from unicodedata import category

from frompdf.models import InlineRange, Line
from frompdf.text_extraction import Char as PdfTextChar
from frompdf.text_extraction import Line as PdfTextLine
from frompdf.text_extraction import Span as PdfTextSpan

BOLD_FONT_NAME_PATTERN = re.compile(
    r'(?:bold|black|heavy|semi[- ]?bold|demi[- ]?bold|[.+_-](?:b|bd|sb)(?:it)?$)',
    flags=re.IGNORECASE,
)

# Bold and italic text are recognized by font names. Reported weights are
# unreliable: cc-style-guide's Roboto-Medium is heavier than its
# SourceSansPro-SemiBold, and intertrans's Calibri-Italic heavier than its
# Calibri-Bold. Beyond conventional names, this covers suffixes such as `.B`
# with encoding variants (`AdvTTa351d857.B+20`), URW Nimbus fonts (`-Medi`,
# `-ReguItal`), and TeX font names (CMBX10, CMTI9).
BOLD_FACE_PATTERN = re.compile(
    r'(?i:bold|black|heavy)|[._-](?:B|Bd|SB|Sb)(?:I|It)?(?:\+\w+)?$'
    r'|(?i:nimbus)\w*-Medi|\b(?i:cmbx?|cmbxti|cmbxsl|sfbx|sfbi)\d'
)
ITALIC_FACE_PATTERN = re.compile(
    r'(?i:italic|oblique|slant|kursiv)|Ital|It(?:MT)?(?:\+\w+)?$|[._-]B?I(?:\+\w+)?$'
    r'|\b(?i:cmti|cmsl|cmbxti|cmbxsl|cmssi|cmitt|sfti|sfsl|sfbi|sfso)\d'
)
# Math italic fonts set variables in italics, as italic text fonts would. Only
# their letters look italic, not their digits and punctuation.
MATH_ITALIC_FONT_NAME_PATTERN = re.compile(
    r'math\W*italic|\b(?:cm|lm)mib?\d|\b(?:new)?(?:r?tx|px)mi', flags=re.IGNORECASE
)
# Other math fonts hold symbols, operators, and delimiters, which their PDF
# flags often mark as italic although they do not look italic.
MATH_FONT_NAME_PATTERN = re.compile(
    r'math|mth|symbol|\b(?:cm|lm)(?:mi|mib|sy|bsy|ex)\d|\b(?:new)?(?:r?tx|px)(?:mi|sy|ex)'
    r'|\bms(?:am|bm)\d|\beu(?:fm|fb|rm|rb|sm|sb|ex)\d',
    flags=re.IGNORECASE,
)
# The PDF font descriptor flag for italic fonts.
ITALIC_FONT_FLAG = 64
# A style used for most letters and digits of a document is its body style.
# Marking it would emphasize everything.
MAX_EMPHASIS_SHARE = 0.5


def round_or_none(value: float | int | None, digits: int = 1) -> float | None:
    """Round a numeric value, or return None."""
    if value is None:
        return None
    return round(float(value), digits)


def get_bbox(
    obj: PdfTextChar | PdfTextLine | PdfTextSpan,
) -> tuple[float | None, float | None, float | None, float | None]:
    """Extract a 4-value bbox tuple from an object, if present."""
    bbox = obj.get('bbox')
    if not isinstance(bbox, list | tuple) or len(bbox) != 4:
        return None, None, None, None

    try:
        x1, y1, x2, y2 = bbox
        return float(x1), float(y1), float(x2), float(y2)
    except (TypeError, ValueError):
        return None, None, None, None


def span_char_text_ranges(span_dict: PdfTextSpan) -> dict[int, tuple[int, int]]:
    """Map pdftext character objects to their ranges in the decoded span text."""
    char_list = span_dict.get('chars', [])
    raw_parts: list[str] = []
    raw_ranges: dict[int, tuple[int, int]] = {}
    raw_offset = 0

    for char_index, char_dict in enumerate(char_list):
        char_text = char_dict.get('char', '')
        # pdftext exposes CRLF as two characters but decodes it to one newline in
        # Span.text. Treat the CR as having no textual representation.
        if char_text == '\r' and char_index + 1 < len(char_list):
            if char_list[char_index + 1].get('char') == '\n':
                continue

        raw_parts.append(char_text)
        raw_ranges[id(char_dict)] = (raw_offset, raw_offset + len(char_text))
        raw_offset += len(char_text)

    raw_text = ''.join(raw_parts)
    decoded_text = span_dict.get('text', '')
    if raw_text == decoded_text:
        return raw_ranges
    text_ranges: dict[int, tuple[int, int]] = {}
    opcodes = SequenceMatcher(None, raw_text, decoded_text, autojunk=False).get_opcodes()

    for char_id, (raw_start, raw_end) in raw_ranges.items():
        for tag, raw_block_start, raw_block_end, text_start, text_end in opcodes:
            if raw_start < raw_block_start or raw_end > raw_block_end:
                continue

            raw_length = raw_block_end - raw_block_start
            text_length = text_end - text_start
            if tag == 'equal' or (tag == 'replace' and raw_length == text_length):
                mapped_start = text_start + raw_start - raw_block_start
                text_ranges[char_id] = (mapped_start, mapped_start + raw_end - raw_start)
            break

    return text_ranges


# Text turned by a quarter turn either way, within this tolerance in radians,
# runs vertically, so that its height shows as the width of its bbox, as in the
# axis labels of nature's figures.
QUARTER_TURN_TOLERANCE = 0.1


def is_quarter_turned(obj: PdfTextChar | PdfTextSpan) -> bool:
    """Return whether text runs vertically, turned by a quarter turn either way."""
    try:
        rotation = float(obj.get('rotation', 0) or 0) % math.pi
    except (TypeError, ValueError):
        return False
    return abs(rotation - math.pi / 2) <= QUARTER_TURN_TOLERANCE


def text_height(obj: PdfTextChar | PdfTextSpan) -> float | None:
    """Return the extent of a bbox across the direction of its text, if present."""
    x1, y1, x2, y2 = get_bbox(obj)
    if is_quarter_turned(obj):
        return None if x1 is None or x2 is None else abs(x2 - x1)
    return None if y1 is None or y2 is None else abs(y2 - y1)


def bbox_height(obj: PdfTextSpan) -> float | None:
    """Return a usable height of a span's bbox across its text, if present."""
    height = text_height(obj)
    if height is None or height <= 1.0:
        return None

    return height


def effective_span_font_size(span_dict: PdfTextSpan) -> float | None:
    """Return reported font size, falling back to bbox height for placeholder size 1.0."""
    font_dict = span_dict.get('font', {})
    size_value = font_dict.get('size')
    if size_value is None:
        return None

    try:
        size_float = float(size_value)
    except (TypeError, ValueError):
        return None

    # Some PDFs report every readable font as size 1.0. Their real sizes are
    # restored from the text matrices beforehand where pdfium knows them;
    # otherwise box heights are the better available proxy for the visually
    # rendered size, although they vary between fonts of the same size. The
    # tallest glyph box stands for the span, as the span's own box also
    # stretches over glyphs raised or lowered against the others, such as the
    # subscripts in `GaV₄S₈` in nature, while a large glyph keeps its size, as
    # the number of graf's "CHAPTER 10".
    if size_float <= 1.0:
        glyph_heights = [
            height
            for char in span_dict.get('chars', [])
            if char.get('char', '').strip()
            and (height := text_height(char)) is not None
            and height > 1.0
        ]
        return max(glyph_heights, default=None) or bbox_height(span_dict)

    return size_float


def dominant_font_size(line_dict: PdfTextLine) -> float | None:
    """Return the dominant font size for a line, weighted by text length."""
    size_weights: dict[float, int] = defaultdict(int)

    for span_dict in line_dict.get('spans', []):
        text_value = span_dict.get('text', '')
        weight = len(text_value.strip())
        if not weight:
            continue

        size_float = effective_span_font_size(span_dict)
        if size_float is None:
            continue

        size_weights[round(size_float, 1)] += weight

    if not size_weights:
        return None

    return max(size_weights.items(), key=lambda item: (item[1], item[0]))[0]


def dominant_font_name(line_dict: PdfTextLine) -> str | None:
    """Return the font name used for most of the visible text in a line."""
    name_weights: dict[str, int] = defaultdict(int)

    for span_dict in line_dict.get('spans', []):
        text_value = span_dict.get('text', '')
        weight = len(text_value.strip())
        font_name = span_dict.get('font', {}).get('name')
        if not weight or not isinstance(font_name, str) or not font_name:
            continue
        name_weights[font_name] += weight

    if not name_weights:
        return None

    return max(name_weights.items(), key=lambda item: (item[1], item[0]))[0]


def average_font_weight(
    line_dict: PdfTextLine, heavy_fonts: frozenset[str] = frozenset()
) -> float | None:
    """Return the length-weighted average font weight for visible text in a line.

    heavy_fonts are the names of fonts recognized as bold by their glyphs.
    """
    weighted_sum = 0.0
    total_weight = 0

    for span_dict in line_dict.get('spans', []):
        text_value = span_dict.get('text', '')
        weight = len(text_value.strip())
        if not weight:
            continue

        font_dict = span_dict.get('font', {})
        font_weight = font_dict.get('weight')
        if not isinstance(font_weight, int | float) or font_weight < 0:
            continue

        # Some embedded fonts report weight 0 for every span even though their
        # names retain a conventional bold marker such as `.B` or `-Bold`, or
        # their glyphs show them to be bold.
        font_name = font_dict.get('name')
        if font_weight == 0 and isinstance(font_name, str):
            if BOLD_FONT_NAME_PATTERN.search(font_name) or font_name in heavy_fonts:
                font_weight = 700

        weighted_sum += float(font_weight) * weight
        total_weight += weight

    if not total_weight:
        return None

    return round(weighted_sum / total_weight, 1)


def span_font_name(span_dict: PdfTextSpan) -> str:
    """Return a span's font name, or an empty string."""
    font_name = span_dict.get('font', {}).get('name')
    return font_name if isinstance(font_name, str) else ''


def is_math_italic_span(span_dict: PdfTextSpan) -> bool:
    """Return whether a span uses a math italic font, such as CMMI10."""
    return bool(MATH_ITALIC_FONT_NAME_PATTERN.search(span_font_name(span_dict)))


def span_emphasis_kinds(
    span_dict: PdfTextSpan, heavy_fonts: frozenset[str] = frozenset()
) -> tuple[Literal['bold', 'italic'], ...]:
    """Return whether a span's font is bold and whether it is italic.

    Math italic fonts are italic; other math fonts are ignored. heavy_fonts
    are the names of fonts recognized as bold by their glyphs.
    """
    font_name = span_font_name(span_dict)
    math_italic = is_math_italic_span(span_dict)
    if MATH_FONT_NAME_PATTERN.search(font_name) and not math_italic:
        return ()
    kinds: list[Literal['bold', 'italic']] = []
    if BOLD_FACE_PATTERN.search(font_name) or font_name in heavy_fonts:
        kinds.append('bold')
    flags = span_dict.get('font', {}).get('flags')
    if (
        math_italic
        or ITALIC_FACE_PATTERN.search(font_name)
        or isinstance(flags, int)
        and flags & ITALIC_FONT_FLAG
    ):
        kinds.append('italic')
    return tuple(kinds)


def line_emphasis_ranges(
    line_dict: PdfTextLine, heavy_fonts: frozenset[str] = frozenset()
) -> tuple[InlineRange, ...]:
    """Return the bold and italic ranges of a line's text, merging those of adjacent spans.

    Only the letters of math italic fonts are styled, with combining marks
    following them. heavy_fonts are the names of fonts recognized as bold by
    their glyphs.
    """
    ranges: list[InlineRange] = []
    open_runs: dict[str, InlineRange] = {}
    offset = 0
    for span_dict in line_dict.get('spans', []):
        text_value = span_dict.get('text', '')
        kinds = span_emphasis_kinds(span_dict, heavy_fonts) if text_value.strip() else ()
        pieces = (
            [(char, kinds if char.isalpha() else ()) for char in text_value]
            if kinds and is_math_italic_span(span_dict)
            else [(text_value, kinds)]
        )
        for piece, piece_kinds in pieces:
            end = offset + len(piece)
            if piece and all(category(char).startswith('M') for char in piece):
                # Combining marks belong to the styled letter they follow, as
                # the hat of a decoded wide accent in lipics-64's `P̂`.
                for kind, run in open_runs.items():
                    open_runs[kind] = InlineRange(run.start, end, run.kind)
                offset = end
                continue
            for kind in ('bold', 'italic'):
                run = open_runs.get(kind)
                if kind in piece_kinds:
                    open_runs[kind] = InlineRange(run.start if run else offset, end, kind)
                elif run is not None:
                    ranges.append(run)
                    del open_runs[kind]
            offset = end
    ranges.extend(open_runs.values())
    return tuple(sorted(ranges, key=lambda run: run.start))


def drop_dominant_emphasis(line_list: Sequence[Line]) -> None:
    """Remove bold or italic ranges, in place, where that style is the document's body style."""
    total = sum(char.isalnum() for line_obj in line_list for char in line_obj.text)
    shares: Counter[str] = Counter()
    for line_obj in line_list:
        for run in line_obj.ranges:
            if run.is_emphasis:
                shares[run.kind] += sum(
                    char.isalnum() for char in line_obj.text[run.start : run.end]
                )
    dominant = {kind for kind, count in shares.items() if count > total * MAX_EMPHASIS_SHARE}
    if not dominant:
        return
    for line_obj in line_list:
        line_obj.ranges = tuple(run for run in line_obj.ranges if run.kind not in dominant)


Box = tuple[float, float, float, float]


def positioned_box(line_dict: PdfTextLine | PdfTextSpan) -> Box | None:
    """Return a line's or span's bbox if all of its coordinates are known."""
    x1, y1, x2, y2 = get_bbox(line_dict)
    if x1 is None or y1 is None or x2 is None or y2 is None:
        return None
    return x1, y1, x2, y2


def union_box(boxes: Sequence[Box]) -> Box:
    """Return the smallest box enclosing all given boxes."""
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def glyph_font_size(char: PdfTextChar) -> float | None:
    """Return a glyph's font size, or its bbox height for placeholder sizes."""
    size = float(char.get('font', {}).get('size', 1) or 1)
    if size > 1:
        return size
    return text_height(char)


def visible_chars(line_dict: PdfTextLine) -> list[PdfTextChar]:
    """Return the characters of a line other than whitespace."""
    return [
        char
        for span in line_dict.get('spans', [])
        for char in span.get('chars', [])
        if char.get('char', '').strip()
    ]


def positioned_char_box(char: PdfTextChar) -> Box | None:
    """Return a character's bbox if all of its coordinates are known."""
    x1, y1, x2, y2 = get_bbox(char)
    if x1 is None or y1 is None or x2 is None or y2 is None or y2 <= y1:
        return None
    return x1, y1, x2, y2
