"""Measure the ink of rendered pages against the lines of their text layers.

A line's ink gives its ends, baseline, height, and a hyphen ending it,
from the rows and columns of dark pixels of the page rendered at a fixed
resolution. Printed rules and dark borders along the edges of a scan are
found here, too.
"""

import math
from itertools import groupby
from operator import itemgetter
from unicodedata import category

import numpy as np
import pypdfium2 as pdfium
from numpy.typing import NDArray

from frompdf.ocr_models import Box, InkLine, Scan
from frompdf.rules import Rule

# Pages are rendered at this many pixels per inch to be measured, enough to
# tell the height of letters to a few percent and the shape of a hyphen.
SCAN_RESOLUTION = 300.0
# Pixels darker than this gray level are ink.
INK_LEVEL = 128

# The x-height and cap height of text faces in ems, which turn the measured
# heights into font sizes.
X_HEIGHT_EM = 0.5
CAP_HEIGHT_EM = 0.7
# Lines with at least this share of lowercase letters among their letters
# and digits show their x-height as the densest band of ink; lines with at
# most the second share show their cap height. Lines in between show either.
MIN_LOWERCASE_SHARE = 0.75
MAX_CAPITALS_LOWERCASE_SHARE = 0.1
# Line boxes reach this far above and below the baseline, in ems.
LINE_BOX_ASCENT_EM = 0.8
LINE_BOX_DESCENT_EM = 0.2

# OCR engines place a line's text near the bottom of its box, either on the
# baseline or below the descenders, and set its size to about the height of
# the box. The baseline is looked for this far above and below the origin of
# the text, and the top of the letters up to this far above the baseline, all
# in units of the OCR size.
BASELINE_SEARCH_ABOVE = 0.6
BASELINE_SEARCH_BELOW = 0.35
LETTER_TOP_SEARCH = 1.2
# The ink of a line starts at most this far left of its text, in units of the
# OCR size, and continues across gaps up to the second size, such as the
# spaces of justified text, but not a gap between columns. The gaps are in
# units of the larger of the OCR size and the size that the ink roughly shows,
# as text layers may set each word at the height of its own letters, so that
# a line takes a size well below that of its type, which would leave
# sentence spaces of justified lines wider than the gaps allowed.
MAX_INK_LEAD = 1.0
MAX_INK_GAP = 1.5
# The x-height of lowercase text is where the ink of a line rises from a
# level below the first share of its densest one by at least the second share
# of the steepest such rise.
MAX_SPARSE_SHARE = 0.5
MIN_RISE_SHARE = 0.5
# Lines are measured in segments about this many times as wide as their OCR
# size, whose baselines lie within the second share of it from that of the
# whole line.
SEGMENT_WIDTH = 4.0
SEGMENT_BASELINE_SHIFT = 0.25
# Other lines overlapping at least this share of a line's height lie on the
# same visual line; the ink of a line ends before that of the next of them
# may start. Lines starting right of all its text bound it even where they
# overlap less, as lines of the next column on a baseline of their own.
SAME_LINE_OVERLAP = 0.5
# The ink of a line is taken from the band from its baseline up to the height
# of capitals, in ems, which neighboring lines do not reach.
INK_BAND_ASCENT_EM = 0.7
INK_BAND_DESCENT_EM = 0.05
# A hyphen is a bar whose bottom is at least the first height above the
# baseline and whose top is at most the second, at most the third high, and
# as wide as the fourth to the fifth, all in ems, and at least the sixth
# times as wide as it is high. The ink ending a line is looked at down to
# the seventh below the baseline, so that commas and descenders are seen.
HYPHEN_MIN_BOTTOM_EM = 0.1
HYPHEN_MAX_TOP_EM = 0.4
HYPHEN_MAX_HEIGHT_EM = 0.15
HYPHEN_MIN_WIDTH_EM = 0.15
HYPHEN_MAX_WIDTH_EM = 0.5
HYPHEN_MIN_ASPECT = 1.5
GLYPH_BAND_DESCENT_EM = 0.25
# The hyphen is looked for in the band up to this height above the baseline,
# below the x-height, which letters overhanging it, like `f`, reach above.
HYPHEN_SEARCH_TOP_EM = 0.45
# The scan of the end of a line is kept this wide and this far above and
# below its baseline, in units of the OCR size, until its size is known.
TAIL_WIDTH = 2.0
TAIL_ABOVE = 1.2
TAIL_BELOW = 0.5

# OCR engines report the skew of a scanned line as the rotation of its text,
# which is often a degree or two. Lines skewed by up to this many radians run
# across the page, and are measured as upright lines.
MAX_SKEW = math.radians(3.0)
# Characters ending a line that already break it like a hyphen, besides other
# dash punctuation, as the Hebrew maqaf `־` that OCR engines may read hyphens as.
LINE_END_DASHES = frozenset('-\u00ad\u2010\u2011\u2012\u2013\u2014')
# The not sign by which OCR engines such as ABBYY FineReader mark a hyphen
# breaking a word at a line end, which a soft hyphen stands for.
OCR_BREAK_MARK = '\u00ac'
SOFT_HYPHEN = '\u00ad'

# A printed rule is ink running across rows of pixels for at least the first
# many points, in pieces at least the second long in each row, as a rule
# skewed with the scan descends across rows by up to MAX_SKEW. It inks at
# least the third share of the columns it spans, mostly at most the fourth
# thick, unlike text, whose letters leave gaps and rise higher. The rows up
# to the fifth above and below it hold at most the sixth share of ink along
# it, unlike rows through text, as of underlined words.
MIN_SCAN_RULE_LENGTH = 24.0
MIN_SCAN_RULE_PIECE = 8.0
MIN_SCAN_RULE_COVERAGE = 0.9
MAX_SCAN_RULE_THICKNESS = 2.0
SCAN_RULE_MARGIN = 1.5
MAX_SCAN_RULE_MARGIN_INK = 0.1

# An opaque image covering at least this share of a page, painted over text,
# is a scan hiding a text layer below it.
MIN_SCAN_PAGE_SHARE = 0.9
# A dark band along an edge of a scan, the shadow of the edge of the leaf or
# the frame of the scanner, is no ink of the page; lines whose ink runs into
# it would seem to reach the edge. It starts within the first many points of
# the edge, with a row or column of pixels inked along at least the second
# share of the page, as a shadow along part of the edge, which text never
# reaches that close to the edge. It takes in the rows or columns beside it
# inked along at least the third share, its blurred fringe. Its width varies
# along the edge, so in each row or column across it, the ink running on
# from it is cleared, too. A band ends in a blank margin before the text of
# the page within the fourth many points from the edge, or else is no band.
MAX_SCAN_BORDER_START = 3.0
MIN_SCAN_BORDER_SHARE = 0.1
MIN_SCAN_BORDER_FRINGE_SHARE = 0.05
MAX_SCAN_BORDER_WIDTH = 24.0


def letter_kind(text: str) -> str:
    """Return which height the densest band of ink of a line of text shows.

    That is `x` for lines mostly in lowercase letters, `cap` for lines of
    capitals and digits, and `mixed` for lines showing either.
    """
    letters = [char for char in text if char.isalnum()]
    if not letters:
        return 'mixed'
    share = sum(char.islower() for char in letters) / len(letters)
    if share >= MIN_LOWERCASE_SHARE:
        return 'x'
    if share <= MAX_CAPITALS_LOWERCASE_SHARE:
        return 'cap'
    return 'mixed'


def inked_columns(region: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """Return which columns of a region hold ink."""
    return np.asarray(region.any(axis=0), dtype=np.bool_)


def ink_runs(columns: NDArray[np.bool_], max_gap: int) -> list[tuple[int, int]]:
    """Return the runs of inked columns, joined across gaps of up to max_gap columns.

    Each run is given by its first and last column.
    """
    inked = np.flatnonzero(columns)
    if not len(inked):
        return []
    breaks = np.flatnonzero(np.diff(inked) > max_gap + 1)
    starts: list[int] = np.concatenate((inked[:1], inked[breaks + 1])).tolist()
    ends: list[int] = np.concatenate((inked[breaks], inked[-1:])).tolist()
    return list(zip(starts, ends, strict=True))


def long_row_runs(ink: NDArray[np.bool_], min_length: float) -> list[tuple[int, int, int]]:
    """Return the runs of ink along rows that are at least min_length columns long.

    Each run is given by its row and its first and last column, in order of
    rows and then columns.
    """
    rows = np.flatnonzero(ink.sum(axis=1) >= min_length)
    if not len(rows):
        return []
    padded = np.zeros((len(rows), ink.shape[1] + 2), dtype=np.int8)
    padded[:, 1:-1] = ink[rows]
    steps = np.diff(padded, axis=1)
    # Each row has as many starts as ends, so both come in the same order.
    start_rows, starts = np.nonzero(steps == 1)
    _, stops = np.nonzero(steps == -1)
    long = stops - starts >= min_length
    return list(
        zip(
            rows[start_rows[long]].tolist(),
            starts[long].tolist(),
            (stops[long] - 1).tolist(),
            strict=True,
        )
    )


def find_scan_rules(scan: Scan) -> list[Rule]:
    """Return the horizontal rules printed on a scanned page, in `pdftext` coordinates."""
    min_piece = MIN_SCAN_RULE_PIECE * scan.scale
    # Pieces of rules, as the first and last row and column they ink.
    bands: list[list[int]] = []
    # Bands continued by the previous row, which the next row may continue.
    open_bands: list[list[int]] = []
    for row, pieces in groupby(long_row_runs(scan.ink, min_piece), key=itemgetter(0)):
        open_bands = [band for band in open_bands if row - band[1] <= 1]
        continued: list[list[int]] = []
        for _, start, end in pieces:
            band = next((band for band in open_bands if start <= band[3] and end >= band[2]), None)
            if band is None:
                band = [row, row, start, end]
                bands.append(band)
            else:
                band[1], band[2], band[3] = row, min(band[2], start), max(band[3], end)
            continued.append(band)
        open_bands = [band for band in open_bands if band not in continued] + continued
    margin = max(round(SCAN_RULE_MARGIN * scan.scale), 1)
    rules: list[Rule] = []
    max_thickness = MAX_SCAN_RULE_THICKNESS * scan.scale
    for first, last, start, end in bands:
        length = end - start + 1
        if (
            length < MIN_SCAN_RULE_LENGTH * scan.scale
            or last - first + 1 > max_thickness + length * math.tan(MAX_SKEW)
        ):
            continue
        thickness = scan.ink[first : last + 1, start : end + 1].sum(axis=0)
        if (thickness > 0).mean() < MIN_SCAN_RULE_COVERAGE or np.median(thickness) > max_thickness:
            continue
        above = scan.ink[max(first - margin, 0) : first, start : end + 1]
        below = scan.ink[last + 1 : last + 1 + margin, start : end + 1]
        if all(part.size and part.mean() <= MAX_SCAN_RULE_MARGIN_INK for part in (above, below)):
            rules.append(Rule(True, scan.y((first + last + 1) / 2), scan.x(start), scan.x(end + 1)))
    return rules


def subpixel_peak(values: NDArray[np.float64], index: int) -> float:
    """Return the position of a peak, interpolated by a parabola through its neighbors."""
    if 0 < index < len(values) - 1:
        left, middle, right = values[index - 1], values[index], values[index + 1]
        curvature = left - 2 * middle + right
        if curvature:
            return index + 0.5 * float(left - right) / float(curvature)
    return float(index)


def dense_band(
    profile: NDArray[np.float64], top: int, bottom: int, max_height: int, capitals: bool = False
) -> tuple[float, float] | None:
    """Return where the densest band of ink of a line starts and ends, in rows.

    The band ends at the baseline, where the ink of a row profile drops the
    most, within rows top to bottom, and starts where it rises the most up to
    max_height rows above it. Edges fall between rows.

    A drop counts by the share of the ink that it ends, as the ink of a
    dash, which is denser than that of the letters around it, ends above the
    baseline, where all ink but that of descenders ends. In capitals and
    digits, the band starts where the ink does, above a dash, so a rise
    likewise counts by the share of the ink that it starts. In lowercase
    text, the band starts at the x-height, the lowest edge where the ink
    rises from the sparse level of ascenders and capitals, below half that
    of the band, as steeply as about anywhere above, even where ascenders
    are frequent enough to rise more steeply.
    """
    smooth = np.convolve(profile, np.ones(3) / 3, mode='same')
    steps = np.diff(smooth)
    top, bottom = max(top, 0), min(bottom, len(steps))
    if bottom - top < 3:
        return None
    with np.errstate(divide='ignore', invalid='ignore'):
        drops = np.nan_to_num(np.where(steps < 0, steps**2 / smooth[:-1], 0.0))
    drops = drops[top:bottom]
    if drops.max() <= 0:
        return None
    base = top + subpixel_peak(drops, int(np.argmax(drops)))
    first = max(int(base) - max_height, 0)
    last = max(int(base), first + 1)
    if capitals:
        with np.errstate(divide='ignore', invalid='ignore'):
            rises = np.nan_to_num(np.where(steps > 0, steps**2 / smooth[1:], 0.0))[first:last]
        if rises.max() <= 0:
            return None
        return first + subpixel_peak(rises, int(np.argmax(rises))) + 1.0, base + 1.0
    sparse = smooth[first:last] <= MAX_SPARSE_SHARE * smooth[first : last + 1].max()
    rises = np.where(sparse & (steps[first:last] > 0), steps[first:last], 0.0)
    if rises.max() <= 0:
        return None
    strong = rises >= MIN_RISE_SHARE * rises.max()
    lowest = max(
        index
        for index in np.flatnonzero(strong)
        if (index == len(rises) - 1 or rises[index] >= rises[index + 1])
        and (index == 0 or rises[index] >= rises[index - 1])
    )
    return first + subpixel_peak(rises, int(lowest)) + 1.0, base + 1.0


def is_hyphen(glyph: NDArray[np.bool_], scan: Scan, top: float, baseline: float, em: float) -> bool:
    """Return whether the ink of the glyph ending a line, in a band from top, is a hyphen."""
    rows = np.flatnonzero(glyph.any(axis=1))
    if not len(rows):
        return False
    glyph_top = scan.y(scan.row(top) + int(rows[0]))
    glyph_bottom = scan.y(scan.row(top) + int(rows[-1]) + 1)
    width = glyph.shape[1] / scan.scale
    height = glyph_bottom - glyph_top
    return (
        baseline - glyph_bottom >= HYPHEN_MIN_BOTTOM_EM * em
        and baseline - glyph_top <= HYPHEN_MAX_TOP_EM * em
        and height <= HYPHEN_MAX_HEIGHT_EM * em
        and HYPHEN_MIN_WIDTH_EM * em <= width <= HYPHEN_MAX_WIDTH_EM * em
        and width >= HYPHEN_MIN_ASPECT * height
    )


def line_end_hyphen(scan: Scan, x1: float, x2: float, baseline: float, em: float) -> float | None:
    """Return where a hyphen ending the ink of a line from x1 to x2 starts, if it ends in one.

    The hyphen is looked for below the x-height, where it is set apart from
    the letter before it even where that letter reaches over it above, as
    the arm of an `f` does. Nothing may follow it at any height.
    """
    full = inked_columns(scan.region(x1, baseline - INK_BAND_ASCENT_EM * em, x2, baseline))
    low_top = baseline - HYPHEN_SEARCH_TOP_EM * em
    low = scan.region(x1, low_top, x2, baseline + GLYPH_BAND_DESCENT_EM * em)
    runs = ink_runs(inked_columns(low), 0)
    inked = np.flatnonzero(full)
    if not runs or not len(inked) or runs[-1][1] < inked[-1] - 1:
        return None
    start, end = runs[-1]
    if not is_hyphen(low[:, start : end + 1], scan, low_top, baseline, em):
        return None
    return scan.x(scan.column(x1) + start)


def letter_band(
    scan: Scan,
    x1: float,
    x2: float,
    baseline_top: float,
    baseline_bottom: float,
    size: float,
    capitals: bool,
) -> tuple[float, float] | None:
    """Return the top and the baseline of the densest band of ink between x1 and x2.

    The baseline is looked for between baseline_top and baseline_bottom, the
    top up to the letter top search above it, in units of the OCR size. The
    top is that of capitals and digits if the text is set in them.
    """
    top = baseline_top - LETTER_TOP_SEARCH * size
    region = scan.region(x1, top, x2, baseline_bottom)
    if not region.any():
        return None
    band = dense_band(
        region.sum(axis=1).astype(np.float64),
        scan.row(baseline_top) - scan.row(top),
        scan.row(baseline_bottom) - scan.row(top),
        round(LETTER_TOP_SEARCH * size * scan.scale),
        capitals,
    )
    if band is None:
        return None
    return scan.y(scan.row(top) + band[0]), scan.y(scan.row(top) + band[1])


def ends_with_dash(text: str) -> bool:
    """Return whether text ends in a dash or hyphen, as of any script, which breaks a line."""
    last = text.rstrip()[-1:]
    return last in LINE_END_DASHES or (bool(last) and category(last) == 'Pd')


def measure_line(
    scan: Scan,
    text: str,
    text_box: Box,
    origin_y: float,
    ocr_size: float,
    right_bound: float,
    baseline_range: tuple[float, float] | None = None,
) -> InkLine | None:
    """Return what the scan shows of a line of the text layer, if it shows ink there.

    text_box is the box that the text layer gives the line, whose left end
    and the origin of the text are close to the ink, unlike its right end.
    Ink of the next line beside it starts at right_bound.
    The baseline is looked for near the origin, or within baseline_range
    where it is given.

    The line is found in its whole length first, then measured in segments,
    whose heights and baselines are less blurred by the skew of the scan.
    """
    x1, _, x2, _ = text_box
    left = x1 - MAX_INK_LEAD * ocr_size
    kind = letter_kind(text)
    if baseline_range is None:
        baseline_range = (
            origin_y - BASELINE_SEARCH_ABOVE * ocr_size,
            origin_y + BASELINE_SEARCH_BELOW * ocr_size,
        )
    rough = letter_band(
        scan,
        left,
        min(max(x2, x1 + ocr_size), right_bound),
        *baseline_range,
        ocr_size,
        kind == 'cap',
    )
    if rough is None or rough[1] <= rough[0]:
        return None
    if kind == 'x':
        em_share = X_HEIGHT_EM
    elif kind == 'cap':
        em_share = CAP_HEIGHT_EM
    else:
        em_share = (X_HEIGHT_EM + CAP_HEIGHT_EM) / 2
    rough_em = (rough[1] - rough[0]) / em_share

    band_top = rough[1] - INK_BAND_ASCENT_EM * rough_em
    band_bottom = rough[1] + INK_BAND_DESCENT_EM * rough_em
    columns = inked_columns(scan.region(left, band_top, right_bound, band_bottom))
    runs = ink_runs(columns, math.floor(MAX_INK_GAP * max(ocr_size, rough_em) * scan.scale))
    start_column = scan.column(x1) - scan.column(left)
    runs = [run for run in runs if run[1] >= start_column]
    if not runs:
        return None
    first, last = runs[0]
    origin = scan.column(left)
    ink_x1 = scan.x(origin + first)
    ink_x2 = scan.x(origin + last + 1)

    count = max(round((ink_x2 - ink_x1) / (SEGMENT_WIDTH * ocr_size)), 1)
    width = (ink_x2 - ink_x1) / count
    bands = [
        band
        for index in range(count)
        if (
            band := letter_band(
                scan,
                ink_x1 + index * width,
                ink_x1 + (index + 1) * width,
                rough[1] - SEGMENT_BASELINE_SHIFT * ocr_size,
                rough[1] + SEGMENT_BASELINE_SHIFT * ocr_size,
                ocr_size,
                kind == 'cap',
            )
        )
        is not None
        and band[1] > band[0]
    ]
    if bands:
        dense_height = float(np.median([bottom - top for top, bottom in bands]))
        baseline = float(np.median([bottom for _, bottom in bands]))
    else:
        dense_height = rough[1] - rough[0]
        baseline = rough[1]
    em = dense_height / em_share

    tail = None
    if not ends_with_dash(text):
        tail = scan.crop(
            max(ink_x1, ink_x2 - TAIL_WIDTH * ocr_size),
            baseline - TAIL_ABOVE * ocr_size,
            ink_x2,
            baseline + TAIL_BELOW * ocr_size,
        )

    return InkLine(
        ink_x1,
        ink_x2,
        baseline,
        em,
        dense_height if kind != 'mixed' else None,
        kind,
        tail,
    )


def clear_scan_border(ink: NDArray[np.bool_], scale: float) -> None:
    """Clear a dark band along the first columns of a scan from its ink, in place.

    The scan is given so that its columns run inwards from the edge, as a
    view of the scan of a page turned or flipped.
    """
    limit = min(math.ceil(MAX_SCAN_BORDER_WIDTH * scale), ink.shape[1])
    shares = ink[:, :limit].mean(axis=0, dtype=np.float64)
    starts = np.nonzero(
        shares[: math.ceil(MAX_SCAN_BORDER_START * scale)] >= MIN_SCAN_BORDER_SHARE
    )[0]
    if not len(starts):
        return
    width = int(starts[0])
    while width < limit and shares[width] >= MIN_SCAN_BORDER_FRINGE_SHARE:
        width += 1
    if width >= limit:
        return
    ink[:, :width] = False
    band = ink[:, width:limit]
    band[np.logical_and.accumulate(band, axis=1)] = False


def clear_scan_borders(ink: NDArray[np.bool_], scale: float) -> None:
    """Clear dark bands along the edges of a scan from its ink, in place."""
    if not ink.size:
        return
    for view in (ink, ink[:, ::-1], ink.T, ink[::-1, :].T):
        clear_scan_border(view, scale)


def render_scan(pdf_page: pdfium.PdfPage) -> Scan:
    """Render a page and return its ink, without dark bands along its edges."""
    scale = SCAN_RESOLUTION / 72.0
    bitmap = pdf_page.render(
        # Annotated as int by pypdfium2, which accepts any number.
        scale=scale,  # pyright: ignore[reportArgumentType]
        grayscale=True,
    )
    pixels = np.asarray(bitmap.to_pil().convert('L'))
    height = pdf_page.get_size()[1]
    ink = pixels < INK_LEVEL
    clear_scan_borders(ink, scale)
    return Scan(ink, scale, top=math.ceil(height) - height)
