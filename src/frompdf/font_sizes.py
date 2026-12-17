"""Restore the real font sizes of PDFs that scale their text by the text matrix.

Some PDFs, such as those typeset by Advent 3B2, set all text at font size 1
and scale it up by the text matrix. pdftext reports these sizes as 1.0.
Others set it at a size far from the real one, as OCR text layers that set
their words at sizes around 60 and scale them down to body text. The real
size of a glyph is its font size multiplied by the vertical scale of the
matrix of its text object, which pdfium reports.
"""

import ctypes
import math
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from statistics import median

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from frompdf.text_extraction import Char as PdfTextChar
from frompdf.text_extraction import Page
from frompdf.text_extraction import Span as PdfTextSpan

# Sizes up to this are placeholders, not real sizes.
PLACEHOLDER_SIZE = 1.0
# A restored size is trusted if the box of its glyph is at least this share of
# it and at most this many times as high, as a text object nested in a form
# XObject is scaled by the form's matrix too, which pdfium does not include.
MIN_BOX_SHARE = 0.5
MAX_BOX_SHARE = 2.0
# Real sizes within this ratio of the reported ones are the same size, apart
# from rounding.
SAME_SIZE_RATIO = 1.02


def text_object_size(text_page: pdfium.PdfTextPage, char_index: int) -> float | None:
    """Return the real font size of a character of a text page, if pdfium knows it."""
    text_object = pdfium_c.FPDFText_GetTextObject(text_page.raw, char_index)
    if not text_object:
        return None
    size = ctypes.c_float()
    if not pdfium_c.FPDFTextObj_GetFontSize(text_object, ctypes.byref(size)):
        return None
    matrix = pdfium_c.FS_MATRIX()
    if not pdfium_c.FPDFPageObj_GetMatrix(text_object, matrix):
        return None
    real_size = size.value * math.hypot(matrix.c, matrix.d)
    return real_size if real_size > PLACEHOLDER_SIZE else None


def plausible_size(char: PdfTextChar, size: float) -> bool:
    """Return whether a restored size fits the box of its glyph, where it has one."""
    height = glyph_height(char)
    if height <= PLACEHOLDER_SIZE:
        return True
    return MIN_BOX_SHARE * size <= height <= MAX_BOX_SHARE * size


def object_address(text_page: pdfium.PdfTextPage, char_index: int) -> int | None:
    """Return the address of the text object of a character, which identifies it on its page."""
    text_object = pdfium_c.FPDFText_GetTextObject(text_page.raw, char_index)
    return ctypes.cast(text_object, ctypes.c_void_p).value if text_object else None


def glyph_height(char: PdfTextChar) -> float:
    """Return the height of the box of a glyph across its line."""
    x1, y1, x2, y2 = char.get('bbox', (0.0, 0.0, 0.0, 0.0))
    return abs(x2 - x1) if char.get('rotation') else abs(y2 - y1)


def fits_better(height: float, size: float, reported: float) -> bool:
    """Return whether a glyph height fits a real size plausibly, and better than a reported one."""
    return MIN_BOX_SHARE * size <= height <= MAX_BOX_SHARE * size and abs(
        math.log(height / size)
    ) < abs(math.log(height / reported))


def scaled_object_sizes(
    text_page: pdfium.PdfTextPage, spans: Sequence[PdfTextSpan]
) -> dict[int, float]:
    """Return the real sizes of the scaled text objects of spans with real font sizes, by address.

    A text object is scaled where its real size differs from the size
    reported for its characters by more than rounding, and its glyph boxes,
    as told by their median height, fit its real size better.
    """
    heights: defaultdict[int, list[float]] = defaultdict(list)
    sizes: dict[int, tuple[float, float]] = {}
    for span in spans:
        for char in span.get('chars', []):
            address = object_address(text_page, char['char_idx'])
            if address is None:
                continue
            if address not in sizes:
                reported = float(char.get('font', {}).get('size') or 0.0)
                size = text_object_size(text_page, char['char_idx'])
                if size is None or reported <= PLACEHOLDER_SIZE:
                    continue
                sizes[address] = (size, reported)
            if char.get('char', '').strip() and (height := glyph_height(char)) > PLACEHOLDER_SIZE:
                heights[address].append(height)
    return {
        address: size
        for address, (size, reported) in sizes.items()
        if abs(math.log(size / reported)) > math.log(SAME_SIZE_RATIO)
        and heights[address]
        and fits_better(median(heights[address]), size, reported)
    }


def restore_font_sizes(input_path: Path, page_list: Sequence[Page]) -> None:
    """Replace font sizes of spans and their characters by real sizes, in place.

    Placeholder sizes are replaced where the real size fits the box of the
    glyph, real sizes where their text object is scaled. A span takes the
    largest size of its characters, as the box-based fallback took its
    tallest glyph: subscripts set in the same span at a smaller size keep
    their own size, and a large number in a chapter label keeps its size.
    """
    pdf = pdfium.PdfDocument(input_path)
    try:
        for page_index, page in enumerate(page_list):
            spans = [
                span
                for block in page.get('blocks', [])
                for line in block.get('lines', [])
                for span in line.get('spans', [])
                if span.get('chars')
            ]
            page_no = page.get('page', page_index)
            if not spans or not 0 <= page_no < len(pdf):
                continue
            pdf_page = pdf[page_no]
            text_page = pdf_page.get_textpage()
            try:
                scaled = scaled_object_sizes(
                    text_page,
                    [
                        span
                        for span in spans
                        if float(span.get('font', {}).get('size') or 0.0) > PLACEHOLDER_SIZE
                    ],
                )
                for span in spans:
                    placeholder = float(span.get('font', {}).get('size') or 0.0) <= PLACEHOLDER_SIZE
                    if not placeholder and not scaled:
                        continue
                    sizes: list[float] = []
                    for char in span['chars']:
                        if placeholder:
                            size = text_object_size(text_page, char['char_idx'])
                            if size is None or not plausible_size(char, size):
                                continue
                        else:
                            address = object_address(text_page, char['char_idx'])
                            size = scaled.get(address) if address is not None else None
                            if size is None:
                                continue
                        char['font'] = {**char.get('font', {}), 'size': size}
                        if char.get('char', '').strip():
                            sizes.append(round(size, 2))
                    if sizes:
                        span['font'] = {**span['font'], 'size': max(sizes)}
            finally:
                text_page.close()
                pdf_page.close()
    finally:
        pdf.close()
