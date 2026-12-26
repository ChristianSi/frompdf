"""Read the characters of PDF pages from pdfium.

Each character comes with its box in points from the top left of the page as
displayed, its rotation, its font, and its pdfium index. Glyphs without a
Unicode mapping are marked, as pdfium reports their font codes in place of
characters. pdfium reports each character of a glyph mapped to several, as
`ffi`, on its own; these are marked as one glyph, or reduced to one character
where they are alternatives.

Font sizes are the sizes text is drawn at. Some PDFs, as those typeset by
Advent 3B2, set all text at font size 1 and scale it up by the text matrix;
others, as OCR text layers, set it far larger or smaller than drawn. The
size a glyph is drawn at is its font size times the vertical scale of its
matrix, which includes the matrices of the form XObjects drawing it. Spans
are still formed by the font sizes set, so that a span may hold glyphs drawn
at several sizes, and takes the largest of them.
"""

import math
from collections.abc import Sequence
from ctypes import byref, c_double, c_int, c_void_p, cast, create_string_buffer
from typing import Any, NamedTuple
from unicodedata import category

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from frompdf.page_records import Bbox, Char, Font, Span

REPLACEMENT_CHARACTER = 0xFFFD
HIGH_SURROGATES = range(0xD800, 0xDC00)
LOW_SURROGATES = range(0xDC00, 0xE000)
# pdfium marks a hyphen ending a line by code 2, and ends a line by a line
# feed, after a carriage return of its own.
HYPHEN_MARK = 2
LINE_FEED = 10
SPACE = 32
# pdfium reports code 0 without a mapping error, though no mapping yields it,
# as for the left parenthesis of lipics-51's math extension font.
NULL = 0

# Some producers map a glyph to a list of alternative characters, of which
# only one is meant, as a space glyph to `\t\r \xa0` or a hyphen to `-\xad‐`.
SOFT_HYPHEN = '\xad'
# TeX's math extension fonts map their big operators to the operator followed
# by VARIATION SELECTOR-1, as `∑︀` in ceur-semtab-2024-results, which adds
# nothing to the text.
VARIATION_SELECTOR_1 = '\ufe00'

# Matrices that scale font sizes by less than this ratio leave them unchanged,
# as their scale is rounding. Scaled sizes are rounded to this many digits, so
# that text drawn at one size reads as one size.
SAME_SIZE_RATIO = 1.02
SIZE_DIGITS = 2

# The text object and origin of a glyph, which the characters it is mapped to
# share.
GlyphKey = tuple[int, float, float]


class RawChar:
    """A character as read from pdfium, with its box in display coordinates.

    code is the Unicode code point, or the font code of an unmapped glyph.
    glyph identifies the glyph of a character drawn from a text object, and
    glyph_index is the index of the first character of a glyph mapped to
    several. font_id numbers the font with the size it is set at, size is the
    size the character is drawn at.
    """

    __slots__ = (
        'box',
        'char',
        'code',
        'font_id',
        'glyph',
        'glyph_index',
        'index',
        'rotation',
        'size',
        'unmapped',
    )

    def __init__(
        self,
        char: str,
        code: int,
        rotation: float,
        box: Bbox,
        font_id: int,
        index: int,
        unmapped: bool = False,
        glyph: GlyphKey | None = None,
        size: float | None = None,
    ) -> None:
        self.char = char
        self.code = code
        self.rotation = rotation
        self.box = box
        self.font_id = font_id
        self.index = index
        self.unmapped = unmapped
        self.glyph = glyph
        self.size = size
        self.glyph_index: int | None = None


def ends_line(char: RawChar) -> bool:
    """Return whether a character is pdfium's line feed or line-end hyphen mark.

    Glyphs without a Unicode mapping never are, whatever their font code.
    """
    return not char.unmapped and char.code in (HYPHEN_MARK, LINE_FEED)


def ends_word(char: RawChar) -> bool:
    """Return whether a character is a space or ends a line."""
    return ends_line(char) or (not char.unmapped and char.code == SPACE)


def record_ends_line(char: Char) -> bool:
    """Return whether a character record is pdfium's line feed or line-end hyphen mark."""
    return 'code' not in char and char['char'] in (chr(HYPHEN_MARK), chr(LINE_FEED))


def char_record(char: RawChar, fonts: list[Font]) -> Char:
    """Return the record of a character, with the font code of an unmapped glyph.

    Its font has the size the character is drawn at.
    """
    font = fonts[char.font_id]
    if char.size is not None and char.size != font.get('size'):
        font = {**font, 'size': char.size}
    record: Char = {
        'bbox': list(char.box),
        'char': char.char,
        'rotation': char.rotation,
        'font': font,
        'char_idx': char.index,
    }
    if char.unmapped:
        record['code'] = char.code
    if char.glyph_index is not None:
        record['glyph_idx'] = char.glyph_index
    return record


def span_font(span: Span) -> Font:
    """Return the font of a span at the largest size its visible characters are drawn at.

    A span set at one size may hold glyphs drawn at several, as the large
    number of a chapter label, or subscripts. Spans are not split by drawn
    size, as a line's size would then follow its most frequent glyphs, as
    the word of graf's "CHAPTER 10" or the subscripts of a formula in wiley,
    and spaces drawn at other scales would split the spans of words.
    """
    sizes = [
        float(char['font'].get('size') or 0.0) for char in span['chars'] if char['char'].strip()
    ]
    size = max(sizes, default=None)
    if size is None or size == span['font'].get('size'):
        return span['font']
    return {**span['font'], 'size': size}


def alternative_mapping(chars: Sequence[str]) -> str | None:
    """Return the character a glyph's alternative Unicode mappings stand for, if they are.

    Distinct whitespace characters stand for a space, distinct dashes, among
    which a soft hyphen may be listed, for the first of them. A math symbol
    followed by VARIATION SELECTOR-1 stands for the symbol. Other sequences,
    such as the letters of ligatures, are real text.
    """
    if len(chars) < 2 or len(set(chars)) != len(chars):
        return None
    if len(chars) == 2 and chars[1] == VARIATION_SELECTOR_1 and category(chars[0]) == 'Sm':
        return chars[0]
    if all(char.isspace() for char in chars):
        return ' '
    dashes = [char for char in chars if char != SOFT_HYPHEN]
    if dashes and all(category(char) == 'Pd' for char in dashes):
        return dashes[0]
    return None


def continues_glyph(char: RawChar, first: RawChar) -> bool:
    """Return whether a character belongs to the glyph of an earlier one.

    The characters of a glyph share its text object, origin, and box. A
    character set at the same origin with a box of its own, as a space of no
    width, is another glyph.
    """
    return char.glyph is not None and char.glyph == first.glyph and char.box == first.box


def join_glyphs(chars: list[RawChar]) -> list[RawChar]:
    """Return characters with those of each glyph mapped to several joined.

    Alternative mappings are reduced to the character they stand for. The
    characters of other glyphs mapped to several, as `ffi`, are kept and
    given the index of the glyph's first character.
    """
    joined: list[RawChar] = []
    start = 0
    while start < len(chars):
        first = chars[start]
        end = start + 1
        while end < len(chars) and continues_glyph(chars[end], first):
            end += 1
        glyph = chars[start:end]
        start = end
        if len(glyph) == 1:
            joined.append(first)
            continue
        replacement = alternative_mapping([char.char for char in glyph])
        if replacement is not None:
            first.char = replacement
            first.code = ord(replacement)
            joined.append(first)
            continue
        for char in glyph:
            char.glyph_index = first.index
        joined.extend(glyph)
    return joined


def combine_code_units(code: int, next_code: int | None) -> tuple[int, int]:
    """Return the code point starting with a UTF-16 code unit and how many units it takes.

    A high surrogate takes the low surrogate after it along. A surrogate
    without its other half, as from a broken Unicode mapping, stands for a
    replacement character.
    """
    if code in HIGH_SURROGATES and next_code is not None and next_code in LOW_SURROGATES:
        high = code - HIGH_SURROGATES.start
        low = next_code - LOW_SURROGATES.start
        return 0x10000 + (high << 10) + low, 2
    if code in HIGH_SURROGATES or code in LOW_SURROGATES:
        return REPLACEMENT_CHARACTER, 1
    return code, 1


def display_box(
    pdf_box: tuple[float, float, float, float],
    page_bbox: Bbox,
    page_width: int,
    page_height: int,
    page_rotation: int,
) -> Bbox:
    """Return a box given in PDF coordinates in points from the top left of the shown page.

    pdf_box is given as left, bottom, right, top, with y growing upwards from
    the page's origin; page_rotation turns the page clockwise in degrees.
    """
    left, bottom, right, top = pdf_box
    x1 = min(left, right) - page_bbox[0]
    x2 = max(left, right) - page_bbox[0]
    y1 = page_height - (max(bottom, top) - page_bbox[1])
    y2 = page_height - (min(bottom, top) - page_bbox[1])
    if page_rotation == 90:
        return [page_height - y2, x1, page_height - y1, x2]
    if page_rotation == 180:
        return [page_width - x2, page_height - y2, page_width - x1, page_height - y1]
    if page_rotation == 270:
        return [y1, page_width - x2, y2, page_width - x1]
    return [x1, y1, x2, y2]


class CharStyle(NamedTuple):
    """The number of a character's font, the size it is drawn at, and its rotation."""

    font_id: int
    size: float
    rotation: float


class StyleReader:
    """Reads the styles of a text page's characters and numbers their fonts as they appear.

    Characters with the same font name, flags, size, and weight share a font.
    The glyphs of a text object share its font and matrix, and so their style,
    which is read once per object, as calling pdfium for each character is
    slow. The characters that pdfium adds are read one by one, as their matrix
    differs from that of the text object they are assigned to.
    """

    def __init__(self, text_page_raw: Any) -> None:
        self.text_page_raw = text_page_raw
        self.fonts: list[Font] = []
        self.ids: dict[tuple[str, int, float, int], int] = {}
        self.object_styles: dict[int, CharStyle] = {}
        self.name_buffer = create_string_buffer(256)
        self.flags = c_int()

    def name_and_flags(self, index: int) -> tuple[str, int]:
        """Return the font name and flags of a character."""
        size = len(self.name_buffer)
        length = pdfium_c.FPDFText_GetFontInfo(
            self.text_page_raw, index, self.name_buffer, size, byref(self.flags)
        )
        if length <= 0:
            return '', 0
        if length > size:
            self.name_buffer = create_string_buffer(length)
            pdfium_c.FPDFText_GetFontInfo(
                self.text_page_raw, index, self.name_buffer, length, byref(self.flags)
            )
        return self.name_buffer.value.decode('utf-8', errors='replace'), self.flags.value

    def drawn_size(self, index: int, size: float) -> float:
        """Return the size a character set at a font size is drawn at."""
        matrix = pdfium_c.FS_MATRIX()
        if size <= 0 or not pdfium_c.FPDFText_GetMatrix(self.text_page_raw, index, matrix):
            return size
        scale = math.hypot(matrix.c, matrix.d)
        if scale <= 0 or abs(math.log(scale)) <= math.log(SAME_SIZE_RATIO):
            return size
        return round(size * scale, SIZE_DIGITS)

    def font_id(self, index: int, size: float) -> int:
        """Return the number of the font of a character set at a font size."""
        name, flags = self.name_and_flags(index)
        weight = pdfium_c.FPDFText_GetFontWeight(self.text_page_raw, index)
        key = (name, flags, size, weight)
        font_id = self.ids.get(key)
        if font_id is None:
            font_id = self.ids[key] = len(self.fonts)
            self.fonts.append({'name': key[0], 'flags': key[1], 'size': key[2], 'weight': key[3]})
        return font_id

    def read_style(self, index: int) -> CharStyle:
        """Return the style of a character as read from pdfium."""
        size = pdfium_c.FPDFText_GetFontSize(self.text_page_raw, index)
        return CharStyle(
            self.font_id(index, size),
            self.drawn_size(index, size),
            pdfium_c.FPDFText_GetCharAngle(self.text_page_raw, index),
        )

    def style(self, index: int, glyph: GlyphKey | None) -> CharStyle:
        """Return the style of a character, given its glyph unless pdfium added it."""
        if glyph is None:
            return self.read_style(index)
        text_object = glyph[0]
        style = self.object_styles.get(text_object)
        if style is None:
            style = self.object_styles[text_object] = self.read_style(index)
        return style


def pdf_char_box(
    text_page_raw: Any, index: int, rotation: float
) -> tuple[float, float, float, float]:
    """Return the box of a character in PDF coordinates, as left, bottom, right, top.

    Upright characters get pdfium's loose box, which spans the font's ascent
    and descent; turned ones the tight box of their glyph.
    """
    if rotation == 0:
        rect = pdfium_c.FS_RECTF()
        ok = pdfium_c.FPDFText_GetLooseCharBox(text_page_raw, index, rect)
        box = (rect.left, rect.bottom, rect.right, rect.top)
    else:
        left, right, bottom, top = c_double(), c_double(), c_double(), c_double()
        ok = pdfium_c.FPDFText_GetCharBox(text_page_raw, index, left, right, bottom, top)
        box = (left.value, bottom.value, right.value, top.value)
    if not ok:
        raise pdfium.PdfiumError('Failed to get charbox.')
    return box


def glyph_key(text_page_raw: Any, index: int) -> GlyphKey | None:
    """Return the text object and origin of a character's glyph.

    Characters that pdfium adds, as spaces and line ends, have no glyph.
    """
    if pdfium_c.FPDFText_IsGenerated(text_page_raw, index) == 1:
        return None
    text_object = cast(pdfium_c.FPDFText_GetTextObject(text_page_raw, index), c_void_p).value
    x, y = c_double(), c_double()
    if not text_object or not pdfium_c.FPDFText_GetCharOrigin(text_page_raw, index, x, y):
        return None
    return text_object, x.value, y.value


def read_chars(
    text_page: pdfium.PdfTextPage, page_bbox: Bbox, page_rotation: int
) -> tuple[list[RawChar], list[Font]]:
    """Return the characters of a text page and the fonts they use.

    A character outside the Basic Multilingual Plane, which pdfium reports as
    the two halves of a UTF-16 surrogate pair, takes the box, font, and index
    of its first half. The characters of glyphs mapped to several are joined.
    """
    text_page_raw = text_page.raw
    page_width = math.ceil(abs(page_bbox[2] - page_bbox[0]))
    page_height = math.ceil(abs(page_bbox[3] - page_bbox[1]))
    styles = StyleReader(text_page_raw)
    count = text_page.count_chars()
    chars: list[RawChar] = []
    index = 0
    while index < count:
        unit = pdfium_c.FPDFText_GetUnicode(text_page_raw, index)
        next_unit = (
            pdfium_c.FPDFText_GetUnicode(text_page_raw, index + 1)
            if unit in HIGH_SURROGATES and index + 1 < count
            else None
        )
        code, units = combine_code_units(unit, next_unit)
        unmapped = code == NULL or pdfium_c.FPDFText_HasUnicodeMapError(text_page_raw, index) == 1
        glyph = glyph_key(text_page_raw, index)
        style = styles.style(index, glyph)
        box = pdf_char_box(text_page_raw, index, style.rotation)
        chars.append(
            RawChar(
                chr(code),
                code,
                style.rotation,
                display_box(box, page_bbox, page_width, page_height, page_rotation),
                style.font_id,
                index,
                unmapped,
                glyph,
                style.size,
            )
        )
        index += units
    return join_glyphs(chars), styles.fonts
