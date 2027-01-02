"""Take the geometry of OCR text layers from the scans they cover.

Scanned documents carry the text recognized by OCR as an invisible text layer
over the images of their pages, or as text that the images are painted over.
Its geometry is only the OCR engine's estimate. The font size of a line may
be the height of its box, so that lines without descenders come out a
quarter smaller than lines with them, and the words may be laid out with the
metrics of a substitute font, so that line ends lie up to several ems off
the ink of justified columns. Hyphens ending lines are often dropped from the
text, too. Its fonts are the OCR engine's guesses, which often take small or
heavily inked type for bold, so the text layer is set in regular faces.

The scan shows all of this as it is. Each line of the text layer is measured
against the dark pixels of its rendered page: its left and right ends, its
baseline, the height of its lowercase letters or capitals, and a hyphen
ending it. Line boxes, sizes, and hyphens of the text layer are then replaced
by these measurements, so that the rest of the pipeline judges indents, line
ends, and type sizes as in any other PDF. Lines of slightly skewed scans,
which the text layer turns by their skew, are measured and set upright.

Measured heights vary by a few percent from line to line, as the scan is
slightly skewed and edges are blurred. The sizes of the document are grouped
around their most common values within that precision, so that lines set in
the same size get the same one.

The text layer may also place a line so far below its ink that the baseline
looked for near the text is that of the next line, and quotation marks
or stray marks can mislead the measured height. The OCR engine places the
lines of a document consistently, though: their baselines lie at about the
same distance from the origins of their text, and their measured sizes are
in about the same proportion to the sizes of the text layer. Measurements
far below this typical placement are not trusted. A misplaced line is
measured again at or above where its typical placement expects its baseline,
or else placed there; a line whose height is implausible takes the size that
the typical proportion gives its OCR size.

Where the text layer sets a line so low that its box overlaps that of the
next line, `pdftext` joins the two. The characters of the next line start
again at the left, at origins about a line lower, where the line is split.
Printed text is split the same way, where a tall glyph lets the boxes of two
lines overlap, as nature-spin's `✉` starting the line below its last
affiliation.

OCR engines also insert spaces within words, as between the letters of small
capitals. The words of each line are matched with the words of its ink, by
their widths, and spaces between words that the ink shows as one word are
dropped, unless the ink shows a mark there, as an apostrophe that the OCR
engine read as a space.

Some OCR engines mark the hyphens that they take to break words at line ends
with a not sign `¬`, which becomes a soft hyphen. The text layer of a blank
page, where the OCR engine read print showing through from the back of the
leaf, lies over no ink at all, and is dropped.

The text layer holds no drawings. Horizontal rules printed on a page, such
as those separating footnotes from the text, are found in its scan, too.
"""

import ctypes
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence, Set
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from frompdf.line_typography import span_char_text_ranges
from frompdf.ocr_models import Box, OcrLayout, OcrLine, Scan
from frompdf.ocr_scan import (
    LINE_BOX_ASCENT_EM,
    LINE_BOX_DESCENT_EM,
    MAX_INK_LEAD,
    MAX_SKEW,
    MIN_SCAN_PAGE_SHARE,
    OCR_BREAK_MARK,
    SAME_LINE_OVERLAP,
    SOFT_HYPHEN,
    find_scan_rules,
    line_end_hyphen,
    measure_line,
    render_scan,
)
from frompdf.ocr_sizes import (
    assign_sizes,
    defer_closing_capital_heights,
    estimate_size,
    has_implausible_size,
    has_trusted_size,
    is_misplaced,
    remeasure,
    typical_placements,
)
from frompdf.ocr_words import find_space_changes, insert_spaces, remove_chars
from frompdf.page_records import Bbox, Page
from frompdf.page_records import Char as PdfTextChar
from frompdf.page_records import Line as PdfTextLine
from frompdf.page_records import Span as PdfTextSpan
from frompdf.page_workers import PageWorkers

# `pdftext` joins printed lines whose boxes overlap into one line. The next
# printed line starts at a character more than one font size left of the
# character before, whose origin lies at least this many font sizes below
# that of the start of the line. Characters of a line run rightwards, and
# their origins drift with the skew of a scan along the line, but hardly
# between where two lines start.
MIN_JOINED_LINE_DROP = 0.5

# OCR engines often take small or heavily inked type for bold, setting it in a
# bold font, as whole footnotes or single accented words. Text layers are set
# in the regular faces of their fonts instead, of this weight.
OCR_BOLD_BEFORE_STYLE_PATTERN = re.compile(r'bold(?=italic|oblique)', flags=re.IGNORECASE)
OCR_BOLD_PATTERN = re.compile(r'[-,]?bold', flags=re.IGNORECASE)
REGULAR_FONT_WEIGHT = 400


def visible_line_chars(line: PdfTextLine) -> list[PdfTextChar]:
    """Return the characters of a line other than whitespace."""
    return [
        char
        for span in line.get('spans', [])
        for char in span.get('chars', [])
        if char.get('char', '').strip()
    ]


def object_address(page_object: Any) -> int | None:
    """Return the address of a page object, which tells page objects apart."""
    return ctypes.cast(page_object, ctypes.c_void_p).value


def painted_text_objects(page_object: Any) -> Iterator[Any]:
    """Yield the text objects that a page object paints, within form XObjects too."""
    object_type = pdfium_c.FPDFPageObj_GetType(page_object)
    if object_type == pdfium_c.FPDF_PAGEOBJ_TEXT:
        yield page_object
    elif object_type == pdfium_c.FPDF_PAGEOBJ_FORM:
        for index in range(max(pdfium_c.FPDFFormObj_CountObjects(page_object), 0)):
            yield from painted_text_objects(pdfium_c.FPDFFormObj_GetObject(page_object, index))


def is_scan_image(page_object: Any, page_area: float) -> bool:
    """Return whether a page object is an opaque image covering most of its page."""
    if pdfium_c.FPDFPageObj_GetType(page_object) != pdfium_c.FPDF_PAGEOBJ_IMAGE:
        return False
    if pdfium_c.FPDFPageObj_HasTransparency(page_object):
        return False
    left, bottom, right, top = (ctypes.c_float() for _ in range(4))
    if not pdfium_c.FPDFPageObj_GetBounds(page_object, left, bottom, right, top):
        return False
    area = (right.value - left.value) * (top.value - bottom.value)
    return area >= MIN_SCAN_PAGE_SHARE * page_area


def covered_text_objects(pdf_page: pdfium.PdfPage) -> set[int]:
    """Return the addresses of the text objects of a page that a scan is painted over.

    A scan is an opaque image covering most of the page. Text painted before
    it, as some OCR engines set their text layers, is hidden below it.
    """
    width, height = pdf_page.get_size()
    painted: list[int] = []
    covered: set[int] = set()
    for index in range(max(pdfium_c.FPDFPage_CountObjects(pdf_page.raw), 0)):
        page_object = pdfium_c.FPDFPage_GetObject(pdf_page.raw, index)
        if is_scan_image(page_object, width * height):
            covered.update(painted)
            continue
        for text_object in painted_text_objects(page_object):
            if (address := object_address(text_object)) is not None:
                painted.append(address)
    return covered


def is_hidden(text_page: pdfium.PdfTextPage, char: PdfTextChar, covered: set[int]) -> bool:
    """Return whether a character is hidden, as the text layers of scans are.

    It is drawn invisibly, or its text object is one of covered, which a scan
    is painted over.
    """
    text_object = pdfium_c.FPDFText_GetTextObject(text_page.raw, char['char_idx'])
    return bool(text_object) and (
        pdfium_c.FPDFTextObj_GetTextRenderMode(text_object)
        == pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE
        or object_address(text_object) in covered
    )


def char_origin_y(text_page: pdfium.PdfTextPage, char: PdfTextChar, page: Page) -> float | None:
    """Return the y coordinate of a character's origin in `pdftext` coordinates."""
    x = ctypes.c_double()
    y = ctypes.c_double()
    if not pdfium_c.FPDFText_GetCharOrigin(text_page.raw, char['char_idx'], x, y):
        return None
    page_top = page['bbox'][1]
    page_height = math.ceil(abs(page['bbox'][3] - page['bbox'][1]))
    return page_height - (y.value - page_top)


def overlap_share(box: Box, other: Box) -> float:
    """Return how much of the lower of two boxes their vertical overlap is."""
    overlap = min(box[3], other[3]) - max(box[1], other[1])
    height = min(box[3] - box[1], other[3] - other[1])
    return overlap / height if height > 0 else 0.0


def line_box(line: PdfTextLine) -> Box:
    """Return the box of a line."""
    x1, y1, x2, y2 = line['bbox']
    return x1, y1, x2, y2


def is_upright(char: PdfTextChar) -> bool:
    """Return whether a character runs across the page, up to the skew of a scan.

    Rotations are measured counterclockwise in radians, so that a slight
    clockwise skew comes as nearly a full turn.
    """
    rotation = float(char.get('rotation') or 0.0)
    return abs(math.remainder(rotation, math.tau)) <= MAX_SKEW


def mark_soft_hyphen(line: PdfTextLine, chars: Sequence[PdfTextChar]) -> None:
    """Turn a not sign breaking a word at the end of a line into a soft hyphen, in place.

    chars are the visible characters of the line. Only a not sign following
    a letter breaks a word, unlike one standing for a logical negation.
    """
    if len(chars) < 2 or chars[-1].get('char') != OCR_BREAK_MARK:
        return
    if not chars[-2].get('char', '').isalpha():
        return
    last = chars[-1]
    last['char'] = SOFT_HYPHEN
    for span in line.get('spans', []):
        if any(char is last for char in span.get('chars', [])):
            text = span.get('text', '')
            index = text.rfind(OCR_BREAK_MARK)
            if index >= 0:
                span['text'] = text[:index] + SOFT_HYPHEN + text[index + 1 :]


def regular_font_name(name: str) -> str:
    """Return the name of the regular face of an OCR font, as `TimesNewRomanPSMT`.

    Bold faces are named with `Bold`, as `TimesNewRomanPS-BoldMT`, or
    `TimesNewRomanPS-BoldItalicMT`, whose regular face is
    `TimesNewRomanPS-ItalicMT`.
    """
    name = OCR_BOLD_BEFORE_STYLE_PATTERN.sub('', name)
    return OCR_BOLD_PATTERN.sub('', name)


def drop_bold(line: PdfTextLine) -> None:
    """Set a line of a text layer in the regular faces of its fonts, in place."""
    for span in line.get('spans', []):
        for item in [span, *span.get('chars', [])]:
            font = item.get('font')
            if not font:
                continue
            font = {**font}
            if isinstance(name := font.get('name'), str):
                font['name'] = regular_font_name(name)
            weight = font.get('weight')
            if isinstance(weight, int | float) and weight > REGULAR_FONT_WEIGHT:
                font['weight'] = REGULAR_FONT_WEIGHT
            item['font'] = font


def drop_lines(page: Page, lines: Sequence[PdfTextLine]) -> None:
    """Remove lines from the blocks of a page, and blocks left without lines, in place."""
    dropped = {id(line) for line in lines}
    blocks = page.get('blocks', [])
    for block in blocks:
        block['lines'] = [line for line in block.get('lines', []) if id(line) not in dropped]
    page['blocks'] = [block for block in blocks if block['lines']]


def drop_lines_beyond_edges(page: Page) -> None:
    """Remove lines reaching beyond the top, bottom, or left edge of a scanned page, in place.

    OCR engines read stray marks along the edge of a scan as text, as specks
    and the shadow of the leaf's edge. Printed text keeps a margin from the
    edges of the leaf. The text layer may run past the right edge, as with the
    widths of its substitute font, so that edge tells nothing.
    """
    width = float(page.get('width') or 0.0)
    height = float(page.get('height') or 0.0)
    if width <= 0 or height <= 0:
        return
    drop_lines(
        page,
        [
            line
            for block in page.get('blocks', [])
            for line in block.get('lines', [])
            if line['bbox'][0] < 0 or line['bbox'][1] < 0 or line['bbox'][3] > height
        ],
    )


def joined_line_starts(
    text_page: pdfium.PdfTextPage, page: Page, line: PdfTextLine
) -> list[tuple[int, int]]:
    """Return where the printed lines joined into a line of the text layer start after the first.

    Starts are given by the index of a span of the line and that of a
    character within it.
    """
    starts: list[tuple[int, int]] = []
    previous: PdfTextChar | None = None
    start_origin = 0.0
    size = 0.0
    for span_index, span in enumerate(line.get('spans', [])):
        for char_index, char in enumerate(span.get('chars', [])):
            if not char.get('char', '').strip():
                continue
            origin = char_origin_y(text_page, char, page)
            if origin is None:
                continue
            if previous is None:
                start_origin = origin
                size = float(char.get('font', {}).get('size') or 0.0)
            elif (
                size > 0
                and char['bbox'][0] < previous['bbox'][0] - size
                and origin - start_origin >= MIN_JOINED_LINE_DROP * size
            ):
                starts.append((span_index, char_index))
                start_origin = origin
            previous = char
    return starts


def span_piece(span: PdfTextSpan, chars: list[PdfTextChar], text: str) -> PdfTextSpan:
    """Return a span holding some of the characters and text of another."""
    piece = cast(PdfTextSpan, {**span, 'chars': chars, 'text': text})
    if chars:
        piece['bbox'] = union_bbox([get_bbox(char) for char in chars])
    return piece


def split_span(span: PdfTextSpan, cuts: Sequence[int]) -> list[PdfTextSpan] | None:
    """Split a span before each of its characters at the indices cuts.

    Return None where the text of the span does not tell where its
    characters lie in it.
    """
    if not cuts:
        return [span]
    chars = span.get('chars', [])
    text = span.get('text', '')
    ranges = span_char_text_ranges(span)
    offsets = [0]
    for cut in cuts:
        text_range = ranges.get(id(chars[cut]))
        if text_range is None or text_range[0] < offsets[-1]:
            return None
        offsets.append(text_range[0])
    offsets.append(len(text))
    return [
        span_piece(span, chars[start:end], text[text_start:text_end])
        for (start, end), (text_start, text_end) in zip(
            pairwise([0, *cuts, len(chars)]), pairwise(offsets), strict=True
        )
    ]


def split_joined_line(
    text_page: pdfium.PdfTextPage, page: Page, line: PdfTextLine
) -> list[PdfTextLine]:
    """Return the printed lines that `pdftext` joined into a line of the text layer."""
    starts = joined_line_starts(text_page, page, line)
    if not starts:
        return [line]
    parts: list[list[PdfTextSpan]] = [[]]
    for span_index, span in enumerate(line.get('spans', [])):
        pieces = split_span(span, [char for index, char in starts if index == span_index])
        if pieces is None:
            return [line]
        for piece_index, piece in enumerate(pieces):
            if piece_index:
                parts.append([])
            if piece.get('chars'):
                parts[-1].append(piece)
    return [
        cast(
            PdfTextLine,
            {**line, 'spans': spans, 'bbox': union_bbox([get_bbox(span) for span in spans])},
        )
        for spans in parts
        if spans
    ]


def split_joined_lines(text_page: pdfium.PdfTextPage, page: Page) -> None:
    """Split the lines of a page that `pdftext` joined from printed lines, in place."""
    for block in page.get('blocks', []):
        lines: list[PdfTextLine] = []
        for line in block.get('lines', []):
            lines.extend(split_joined_line(text_page, page, line))
        block['lines'] = lines


def typical_char(chars: Sequence[PdfTextChar]) -> PdfTextChar:
    """Return the first of the characters of a line set in their most common size.

    The text layer may set single characters in other sizes, as a dash
    starting a line in a much smaller one.
    """
    sizes = Counter(float(char.get('font', {}).get('size') or 0.0) for char in chars)
    size = max(sizes, key=lambda size: (sizes[size], size))
    return next(char for char in chars if float(char.get('font', {}).get('size') or 0.0) == size)


def ink_right_bound(box: Box, size: float, boxes: Sequence[Box], page_width: float) -> float:
    """Return where the ink of the next line beside a line may start, or else the page's width.

    box and size are the line's box and OCR size in the text layer, and boxes
    those of all lines of the page. A line starting within the box, whose
    right end may lie too far right, has to share its visual line. One
    starting right of it only has to overlap its height: the lines of two
    columns may be shifted against each other, and the gutter between them
    may be too narrow to end the ink.
    """
    return min(
        (
            other[0] - MAX_INK_LEAD * size
            for other in boxes
            if (
                other[0] > box[0] + size
                and overlap_share(box, other) >= SAME_LINE_OVERLAP
                or other[0] >= box[2]
                and overlap_share(box, other) > 0
            )
        ),
        default=page_width,
    )


def measure_page(
    pdf_page: pdfium.PdfPage,
    text_page: pdfium.PdfTextPage,
    page: Page,
    page_index: int,
    layout: OcrLayout,
) -> list[OcrLine]:
    """Return the lines of a page's hidden text layer that lie over ink, measured.

    Not signs breaking words at line ends become soft hyphens, and the text
    layer is set in regular faces. Where no line of the text layer lies over
    ink, the page is blank and its text layer is dropped. Otherwise the page
    and the rules printed on it are added to layout. Measured lines know the
    spaces of their text that the scan does not show.
    """
    entries = [
        (block_index, line, visible_line_chars(line))
        for block_index, block in enumerate(page.get('blocks', []))
        for line in block.get('lines', [])
    ]
    covered = covered_text_objects(pdf_page)
    hidden = [
        entry
        for entry in entries
        if entry[2] and all(is_hidden(text_page, char, covered) for char in entry[2])
    ]
    if not hidden:
        return []
    for _, line, chars in hidden:
        mark_soft_hyphen(line, chars)
        drop_bold(line)
    scan = render_scan(pdf_page)
    if not any(scan.region(*line_box(line)).any() for _, line, _ in hidden):
        drop_lines(page, [line for _, line, _ in hidden])
        return []
    layout.pages.add(page_index + 1)
    if rules := find_scan_rules(scan):
        layout.rules[page_index + 1] = rules
    candidates = [entry for entry in hidden if all(is_upright(char) for char in entry[2])]
    page_width = scan.x(scan.ink.shape[1])
    boxes = [line_box(line) for _, line, _ in entries]
    measured: list[OcrLine] = []
    for block_index, line, chars in candidates:
        box = line_box(line)
        first = typical_char(chars)
        size = float(first.get('font', {}).get('size') or 0.0)
        origin_y = char_origin_y(text_page, first, page)
        if size <= 0 or origin_y is None:
            continue
        right_bound = ink_right_bound(box, size, boxes, page_width)
        # Span text, unlike character data, shows a hyphen ending the line,
        # which pdfium reports as code 2 in the character data.
        text = ''.join(span.get('text', '') for span in line.get('spans', [])).strip()
        ink = measure_line(scan, text, box, origin_y, size, right_bound)
        if ink is None:
            continue
        ocr_line = OcrLine(
            page_index,
            block_index,
            line,
            chars,
            len(chars),
            ink,
            text,
            box,
            origin_y,
            size,
            right_bound,
            object_starts=text_object_starts(text_page, chars),
        )
        find_space_changes(scan, ocr_line)
        measured.append(ocr_line)
    return measured


def text_object_starts(text_page: pdfium.PdfTextPage, chars: Sequence[PdfTextChar]) -> Set[int]:
    """Return the positions of the characters starting a text object other than the one before."""
    objects = [
        object_address(pdfium_c.FPDFText_GetTextObject(text_page.raw, char['char_idx']))
        for char in chars
    ]
    return frozenset(
        index
        for index, (before, current) in enumerate(pairwise(objects), start=1)
        if current is not None and current != before
    )


def rewrite_line(line: OcrLine) -> None:
    """Replace the geometry and size of a line of the text layer by its measurement.

    Characters keep their relative positions along the line, which spans
    the ink, short of a hyphen that is added to the end of the line. Spaces
    and line ends stay within the ink, as the text layer may place those
    ending the line far beyond its last word, where the words of its
    substitute font would end. The line becomes upright, as its measurement
    is, even where the scan skews it.
    """
    ink = line.ink
    size = line.size or ink.em
    y1 = ink.baseline - LINE_BOX_ASCENT_EM * size
    y2 = ink.baseline + LINE_BOX_DESCENT_EM * size
    old_x1 = min(char['bbox'][0] for char in line.chars)
    old_x2 = max(char['bbox'][2] for char in line.chars)
    text_x2 = line.hyphen if line.hyphen is not None else ink.x2
    factor = (text_x2 - ink.x1) / (old_x2 - old_x1) if old_x2 > old_x1 else 1.0

    def moved(x: float) -> float:
        return ink.x1 + (x - old_x1) * factor

    def moved_within_ink(x: float) -> float:
        return min(max(moved(x), ink.x1), ink.x2)

    spans = line.line.get('spans', [])
    last_span: PdfTextSpan | None = None
    for span in spans:
        for char in span.get('chars', []):
            x1, _, x2, _ = char['bbox']
            move = moved if char.get('char', '').strip() else moved_within_ink
            char['bbox'] = cast(Bbox, [move(x1), y1, move(x2), y2])
            char['font'] = {**char.get('font', {}), 'size': size}
            char['rotation'] = 0.0
        span['font'] = {**span.get('font', {}), 'size': size}
        span['rotation'] = 0
        if span.get('chars') and span.get('text', '').strip():
            last_span = span
    if line.hyphen is not None and last_span is not None:
        add_hyphen(last_span, line.hyphen, ink.x2, y1, y2)
    for span in spans:
        if span.get('chars'):
            span['bbox'] = union_bbox([get_bbox(char) for char in span['chars']])
    line.line['bbox'] = union_bbox([get_bbox(span) for span in spans if span.get('chars')])


def add_hyphen(span: PdfTextSpan, x1: float, x2: float, y1: float, y2: float) -> None:
    """Add a hyphen after the last visible character of a span."""
    chars = span['chars']
    last = max(index for index, char in enumerate(chars) if char.get('char', '').strip())
    hyphen = cast(PdfTextChar, {**chars[last], 'char': '-', 'bbox': [x1, y1, x2, y2]})
    chars.insert(last + 1, hyphen)
    text = span.get('text', '')
    stripped = text.rstrip()
    span['text'] = stripped + '-' + text[len(stripped) :]


def get_bbox(obj: PdfTextChar | PdfTextSpan) -> Box:
    """Return the box of a character or span."""
    x1, y1, x2, y2 = obj['bbox']
    return x1, y1, x2, y2


def union_bbox(boxes: Sequence[Box]) -> Bbox:
    """Return the box around boxes."""
    return cast(
        Bbox,
        [
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        ],
    )


def measure_text_layer(
    pdf: pdfium.PdfDocument, page: Page, page_index: int
) -> tuple[list[OcrLine], OcrLayout]:
    """Measure the lines of a page's hidden text layer against its scan, see measure_page.

    Lines that `pdftext` joined from printed lines are split first, on any
    page. Return the measured lines, and the layout of the page alone.
    """
    layout = OcrLayout()
    page_no = page.get('page', page_index)
    if page.get('rotation') or not 0 <= page_no < len(pdf):
        return [], layout
    pdf_page = pdf[page_no]
    text_page = pdf_page.get_textpage()
    try:
        split_joined_lines(text_page, page)
        return measure_page(pdf_page, text_page, page, page_index, layout), layout
    finally:
        text_page.close()
        pdf_page.close()


def render_page_scan(pdf: pdfium.PdfDocument, page_no: int) -> Scan:
    """Render a page of a document, see render_scan."""
    pdf_page = pdf[page_no]
    try:
        return render_scan(pdf_page)
    finally:
        pdf_page.close()


def fit_text_layers(
    workers: PageWorkers,
    page_list: Sequence[Page],
    measured: Iterable[tuple[list[OcrLine], OcrLayout]],
) -> OcrLayout:
    """Replace the geometry of invisible text over scans by that of the ink, in place.

    measured holds what measure_text_layer gives for each page. Pages are
    rendered by workers, where lines need to be measured again. Return
    which pages are scans with text layers, and the rules printed on them.
    """
    layout = OcrLayout()
    lines: list[OcrLine] = []
    for page_lines, page_layout in measured:
        lines.extend(page_lines)
        layout.pages.update(page_layout.pages)
        layout.rules.update(page_layout.rules)
    placements = typical_placements(lines)
    misplaced: defaultdict[int, list[OcrLine]] = defaultdict(list)
    for line in lines:
        if is_misplaced(line, placements):
            misplaced[line.page_index].append(line)
    # Pages are rendered again rather than kept, as their scans are large.
    page_nos = [page_list[page_index].get('page', page_index) for page_index in misplaced]
    scans = workers.imap(render_page_scan, page_nos)
    for page_lines, scan in zip(misplaced.values(), scans, strict=True):
        for line in page_lines:
            remeasure(scan, line, placements[line.ink.kind])
    if not lines:
        return layout
    for line in lines:
        if has_implausible_size(line, placements):
            estimate_size(line, placements[line.ink.kind])
    defer_closing_capital_heights(lines)
    assign_sizes(lines)
    for line in lines:
        tail = line.ink.tail
        if tail is not None:
            line.hyphen = line_end_hyphen(
                tail, tail.left, line.ink.x2, line.ink.baseline, line.size or line.ink.em
            )
        if has_trusted_size(line):
            remove_chars(line.line, line.spurious_spaces)
            insert_spaces(line.line, line.missing_spaces)
        rewrite_line(line)
    for page_no in layout.pages:
        drop_lines_beyond_edges(page_list[page_no - 1])
    return layout


def repair_ocr_text_layers(input_path: Path, page_list: Sequence[Page]) -> OcrLayout:
    """Replace the geometry of invisible text over scans by that of the ink, in place.

    The pages are worked on in the calling process, see fit_text_layers.
    """
    with PageWorkers(input_path, max_workers=1) as workers:
        measured = [
            measure_text_layer(workers.pdf, page, page_index)
            for page_index, page in enumerate(page_list)
        ]
        return fit_text_layers(workers, page_list, measured)
