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
from collections.abc import Iterator, Sequence, Set
from dataclasses import dataclass, field, replace
from itertools import pairwise
from pathlib import Path
from typing import Any, cast
from unicodedata import category, combining, normalize

import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from numpy.typing import NDArray

from frompdf.lines import span_char_text_ranges
from frompdf.rules import Rule
from frompdf.text_extraction import Bbox, Page
from frompdf.text_extraction import Char as PdfTextChar
from frompdf.text_extraction import Line as PdfTextLine
from frompdf.text_extraction import Span as PdfTextSpan
from frompdf.word_spaces import insert_space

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
# Measured sizes within this ratio of a more common size are taken as that
# size. Real steps between sizes of type are larger, while the measured
# heights of lines in the same size scatter by up to about this much.
SIZE_GROUP_RATIO = 1.1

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
# may start.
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
# The typical placement of a kind of line in a document is the median of at
# least this many lines of that kind.
MIN_TYPICAL_LINES = 10
# A measured baseline more than this many OCR sizes below where the typical
# placement expects it is that of the next line, which lies about a whole size
# away, while the baselines of a document mostly scatter by about a quarter of
# that. Baselines above it scatter by up to half a size, as in lines of
# capitals whose boxes leave room for descenders, but are never that of the
# line above, which lies beyond where the baseline is first looked for.
BASELINE_TOLERANCE = 0.4
# A misplaced line is measured again with its baseline looked for up to the
# first many OCR sizes above where the typical placement expects it, and the
# second below. The text layer misplaces lines by setting them too low, by up
# to about a size where `pdftext` joined them with the next line, and both
# limits stay clear of the baselines of the lines above and below.
RETRY_SEARCH_ABOVE = 0.8
RETRY_SEARCH_BELOW = 0.2
# A measured size off by more than this ratio from the typical proportion to
# the OCR size is implausible. Correct ones scatter by up to about 1.25,
# misled ones by 1.5 and more.
SIZE_TOLERANCE = 1.4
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
# `pdftext` joins printed lines whose boxes overlap into one line. The next
# printed line starts at a character more than one font size left of the
# character before, whose origin lies at least this many font sizes below
# that of the start of the line. Characters of a line run rightwards, and
# their origins drift with the skew of a scan along the line, but hardly
# between where two lines start.
MIN_JOINED_LINE_DROP = 0.5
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

# OCR engines insert spaces within words, as between the letters of small
# capitals. The words of a line's text are matched in order with the words of
# its ink, which are set apart by gaps at least the first many ems wide in the
# band of its letters. Pieces of ink without ink in the band of words, from
# the second to the third height above the baseline, in ems, within the
# x-height, are marks above the letters, as apostrophes and note numbers, or
# punctuation on the baseline. They belong to the nearer word beside them, and
# so do words of the text made of such marks alone. A word of the ink may take
# several words of the text, and a word of the text several words of the ink.
# The matching minimizes the differences of widths, in ems, with the fourth
# cost for each space within a word of the ink and the fifth for each gap of
# the ink within a word of the text. At most the sixth many words are matched
# together, whose widths differ by at most the seventh many ems. Lines whose
# matching costs more than the eighth many ems per match on average are left
# alone, and so are lines whose words are wider or narrower than those of their
# ink by more than the ninth ratio, where the scan shows something else. Only
# the spaces between words of the text matched with a single word of the ink
# are spurious, and only where they set apart single letters or digits, as
# OCR does with the letters of words: in tightly set text, the arm of an `f`
# or a slanting letter closes the gaps between real words, too. Spaces before
# note numbers set close to the punctuation before them are spurious, too.
MIN_INK_WORD_GAP_EM = 0.15
INK_WORD_BAND_BOTTOM_EM = 0.15
INK_WORD_BAND_TOP_EM = 0.4
SPACE_MERGE_COST = 0.15
GAP_SPLIT_COST = 0.4
MAX_MATCHED_WORDS = 12
MAX_WORD_WIDTH_DIFFERENCE_EM = 2.0
MAX_WORD_MATCH_COST = 0.75
MAX_TEXT_INK_WIDTH_RATIO = 1.5
# A space is kept where the OCR engine read a mark above the letters, as an
# apostrophe, as a space: a mark of ink within the first many ems of it, apart
# from the letters, ending between the top of the band of words and the second
# height above the baseline, in ems, and not reaching the third above it or
# the fourth beside the space, unless a character next to the space shows such
# a mark. The descenders of the line above end above the second height.
MARK_REACH_EM = 0.25
MARK_BOTTOM_MAX_EM = 0.75
MARK_SEARCH_ABOVE_EM = 1.2
MARK_SEARCH_BESIDE_EM = 0.3
# Characters set above or below the band of words, which words of the text
# made of them alone share with the word beside them, as in the ink.
APOSTROPHE_CHARS = frozenset("'’")
# Note numbers follow the punctuation ending a word, set close to it.
NOTE_REFERENCE_AFTER = frozenset('.,;:!?)"”’\'')
INK_WORD_MARK_CHARS = frozenset('.,\'"`´^°*…‘’“”¹²³')
# Characters showing a mark above their letters, besides accented ones.
RAISED_MARK_CHARS = frozenset('ij\'"`´^~¨°*%')
# Text layers may set each word as a text object of its own, without spaces
# between them, which pdfium runs together where the boxes of their
# substitute font touch, as in `isvastly`. Two adjoining characters of a word
# of the text that come from different text objects, with letters or digits
# on both sides, are set apart by a space where the ink shows a gap between
# words: a gap within the ink matched with the word of at least the first
# share of the median gap between the matched words of the line, at most the
# second many ems from where the boundary falls in the ink. Lines with fewer
# than the third many gaps between matched words give no measure of them.
MIN_MISSING_SPACE_GAP_SHARE = 0.5
MAX_MISSING_SPACE_SHIFT_EM = 0.25
MIN_MISSING_SPACE_WORD_GAPS = 2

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
# OCR engines often take small or heavily inked type for bold, setting it in a
# bold font, as whole footnotes or single accented words. Text layers are set
# in the regular faces of their fonts instead, of this weight.
OCR_BOLD_BEFORE_STYLE_PATTERN = re.compile(r'bold(?=italic|oblique)', flags=re.IGNORECASE)
OCR_BOLD_PATTERN = re.compile(r'[-,]?bold', flags=re.IGNORECASE)
REGULAR_FONT_WEIGHT = 400

Box = tuple[float, float, float, float]


class Scan:
    """The ink of a rendered page, or of a part of it, addressed in `pdftext` coordinates.

    left and top are the coordinates of the top left of the first pixel.
    `pdftext` measures points from the top left of the page, whose height it
    rounds up, so the top of a rendered page lies at this slack.
    """

    def __init__(
        self, ink: NDArray[np.bool_], scale: float, left: float = 0.0, top: float = 0.0
    ) -> None:
        self.ink = ink
        self.scale = scale
        self.left = left
        self.top = top

    def row(self, y: float) -> int:
        """Return the row of pixels at a `pdftext` y coordinate, within the scan."""
        return min(max(round((y - self.top) * self.scale), 0), self.ink.shape[0])

    def column(self, x: float) -> int:
        """Return the column of pixels at a `pdftext` x coordinate, within the scan."""
        return min(max(round((x - self.left) * self.scale), 0), self.ink.shape[1])

    def y(self, row: float) -> float:
        """Return the `pdftext` y coordinate of the top of a row of pixels."""
        return row / self.scale + self.top

    def x(self, column: float) -> float:
        """Return the `pdftext` x coordinate of the left of a column of pixels."""
        return column / self.scale + self.left

    def region(self, x1: float, y1: float, x2: float, y2: float) -> NDArray[np.bool_]:
        """Return the ink of a box."""
        return self.ink[self.row(y1) : self.row(y2), self.column(x1) : self.column(x2)]

    def crop(self, x1: float, y1: float, x2: float, y2: float) -> 'Scan':
        """Return the scan of a box, kept apart from that of the page."""
        row, column = self.row(y1), self.column(x1)
        return Scan(self.region(x1, y1, x2, y2).copy(), self.scale, self.x(column), self.y(row))


@dataclass(frozen=True)
class InkLine:
    """What the scan shows of a line of the text layer, in `pdftext` coordinates.

    height is the x-height of lowercase lines or the cap height of lines of
    capitals and digits, as told by kind, and None for other lines. tail
    is the scan of the end of the line, where a hyphen that its text lacks
    is looked for once its size is known, unless its text ends in a dash.
    """

    x1: float
    x2: float
    baseline: float
    em: float
    height: float | None
    kind: str
    tail: Scan | None


@dataclass
class OcrLine:
    """A line of the text layer of a page, with its measurement.

    origin is the y coordinate of the origin of its text and ocr_size its
    size in the text layer, box its box there, and right_bound where the
    ink of the next line on the same visual line may start. estimated tells
    that the size of the ink is estimated from the OCR size, as the scan
    does not tell it plausibly. spurious_spaces are the space characters of
    its text where the scan shows no space, missing_spaces the adjoining
    characters where it shows one that the text lacks, and object_starts
    the ids of the characters starting a text object.
    """

    page_index: int
    block_index: int
    line: PdfTextLine
    chars: list[PdfTextChar]
    weight: int
    ink: InkLine
    text: str
    box: Box
    origin: float
    ocr_size: float
    right_bound: float
    size: float | None = None
    hyphen: float | None = None
    estimated: bool = False
    spurious_spaces: list[PdfTextChar] = field(default_factory=list)
    missing_spaces: list[tuple[PdfTextChar, PdfTextChar]] = field(default_factory=list)
    object_starts: Set[int] = frozenset()


@dataclass
class OcrLayout:
    """What the scans of a document show beyond its text layers.

    pages are the numbers, starting at 1, of the pages whose text is an OCR
    text layer, and rules the horizontal rules printed on them, by page.
    """

    pages: set[int] = field(default_factory=set)
    rules: dict[int, list[Rule]] = field(default_factory=dict)


@dataclass(frozen=True)
class Placement:
    """Where the text layer of a document typically places a kind of line.

    offset is the distance of the measured baseline below the origin of the
    text, and scale the measured size, both in units of the OCR size. scale
    is None for lines whose letters do not tell their height.
    """

    offset: float
    scale: float | None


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
    starts = [int(inked[0]), *(int(inked[index + 1]) for index in breaks)]
    ends = [*(int(inked[index]) for index in breaks), int(inked[-1])]
    return list(zip(starts, ends, strict=True))


def find_scan_rules(scan: Scan) -> list[Rule]:
    """Return the horizontal rules printed on a scanned page, in `pdftext` coordinates."""
    min_piece = MIN_SCAN_RULE_PIECE * scan.scale
    # Pieces of rules, as the first and last row and column they ink.
    bands: list[list[int]] = []
    # Bands continued by the previous row, which the next row may continue.
    open_bands: list[list[int]] = []
    for row in (int(row) for row in np.flatnonzero(scan.ink.sum(axis=1) >= min_piece)):
        open_bands = [band for band in open_bands if row - band[1] <= 1]
        continued: list[list[int]] = []
        for start, end in ink_runs(scan.ink[row], 0):
            if end - start + 1 < min_piece:
                continue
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
    Ink of the next line on the same visual line starts at right_bound.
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


def text_words(line: PdfTextLine) -> tuple[list[list[PdfTextChar]], list[list[PdfTextChar]]]:
    """Return the words of a line of the text layer, and the spaces between each two.

    Words are runs of visible characters, and the spaces between two words
    the whitespace characters between them.
    """
    words: list[list[PdfTextChar]] = []
    spaces: list[list[PdfTextChar]] = []
    pending: list[PdfTextChar] = []
    for span in line.get('spans', []):
        for char in span.get('chars', []):
            if not char.get('char', '').strip():
                if words:
                    pending.append(char)
                continue
            if not words or pending:
                if words:
                    spaces.append(pending)
                words.append([])
                pending = []
            words[-1].append(char)
    return words, spaces


def ink_words(scan: Scan, ink: InkLine) -> list[tuple[float, float]]:
    """Return the left and right ends of the words of the ink of a line.

    Words are set apart by gaps in the band of the letters, of at least the
    least width of a gap between words. Pieces of ink without ink in the band
    of words, within the x-height, are marks or punctuation, which belong to
    the nearer word beside them, as the text has them within its words.
    """
    em = ink.em
    columns = inked_columns(
        scan.region(
            ink.x1,
            ink.baseline - INK_BAND_ASCENT_EM * em,
            ink.x2,
            ink.baseline + INK_BAND_DESCENT_EM * em,
        )
    )
    word_columns = inked_columns(
        scan.region(
            ink.x1,
            ink.baseline - INK_WORD_BAND_TOP_EM * em,
            ink.x2,
            ink.baseline - INK_WORD_BAND_BOTTOM_EM * em,
        )
    )
    min_gap = max(math.ceil(MIN_INK_WORD_GAP_EM * em * scan.scale), 1)
    pieces = ink_runs(columns, min_gap - 1)
    is_word = [bool(word_columns[first : last + 1].any()) for first, last in pieces]
    if not any(is_word):
        return []
    bounds: list[list[int]] = []
    index = 0
    while index < len(pieces):
        if is_word[index]:
            bounds.append(list(pieces[index]))
            index += 1
            continue
        # Consecutive marks belong together, to the nearer word beside them.
        end = index
        while end < len(pieces) and not is_word[end]:
            end += 1
        first, last = pieces[index][0], pieces[end - 1][1]
        if end < len(pieces) and (not bounds or pieces[end][0] - last < first - bounds[-1][1]):
            pieces[end] = (first, pieces[end][1])
        else:
            bounds[-1][1] = last
        index = end
    origin = scan.column(ink.x1)
    return [(scan.x(origin + first), scan.x(origin + last + 1)) for first, last in bounds]


def match_words(
    text_bounds: Sequence[tuple[float, float]],
    ink_bounds: Sequence[tuple[float, float]],
    em: float,
) -> list[tuple[int, int, int, int]] | None:
    """Match the words of a line's text in order with those of its ink, by their widths.

    Words are given by their left and right ends; the text is scaled to the
    width of the ink. Each match takes the words of the text from its first
    index to before its second, and those of the ink from its third to before
    its fourth. Return None where the words do not match closely enough.
    """
    text_width = sum(x2 - x1 for x1, x2 in text_bounds)
    ink_width = sum(x2 - x1 for x1, x2 in ink_bounds)
    if not text_bounds or not ink_bounds or text_width <= 0 or em <= 0:
        return None
    factor = ink_width / text_width
    if abs(math.log(factor)) > math.log(MAX_TEXT_INK_WIDTH_RATIO):
        return None
    count, ink_count = len(text_bounds), len(ink_bounds)
    costs = [[math.inf] * (ink_count + 1) for _ in range(count + 1)]
    previous: dict[tuple[int, int], tuple[int, int]] = {}
    costs[0][0] = 0.0
    for first in range(count):
        for ink_first in range(ink_count):
            cost = costs[first][ink_first]
            if cost == math.inf:
                continue
            ink_end = min(ink_first + MAX_MATCHED_WORDS, ink_count)
            widest = ink_bounds[ink_end - 1][1] - ink_bounds[ink_first][0]
            for last in range(first + 1, min(first + MAX_MATCHED_WORDS, count) + 1):
                width = (text_bounds[last - 1][1] - text_bounds[first][0]) * factor
                # Taking more words of the text only widens it further.
                if width - widest > MAX_WORD_WIDTH_DIFFERENCE_EM * em:
                    break
                for ink_last in range(ink_first + 1, ink_end + 1):
                    difference = (ink_bounds[ink_last - 1][1] - ink_bounds[ink_first][0]) - width
                    if difference > MAX_WORD_WIDTH_DIFFERENCE_EM * em:
                        break
                    if difference < -MAX_WORD_WIDTH_DIFFERENCE_EM * em:
                        continue
                    total = (
                        cost
                        + abs(difference) / em
                        + SPACE_MERGE_COST * (last - first - 1)
                        + GAP_SPLIT_COST * (ink_last - ink_first - 1)
                    )
                    if total < costs[last][ink_last]:
                        costs[last][ink_last] = total
                        previous[last, ink_last] = (first, ink_first)
    if costs[count][ink_count] == math.inf:
        return None
    matches: list[tuple[int, int, int, int]] = []
    last, ink_last = count, ink_count
    while (last, ink_last) != (0, 0):
        first, ink_first = previous[last, ink_last]
        matches.append((first, last, ink_first, ink_last))
        last, ink_last = first, ink_first
    matches.reverse()
    if costs[count][ink_count] > MAX_WORD_MATCH_COST * len(matches):
        return None
    return matches


def ink_components(region: NDArray[np.bool_]) -> Iterator[tuple[int, int, int, int]]:
    """Yield the boxes of the connected pieces of ink of a region.

    Each box is given by its top and bottom rows and its first and last
    columns. Pixels touching at their corners are connected.
    """
    seen = np.zeros_like(region)
    rows, columns = region.shape
    for start_row, start_column in zip(*np.nonzero(region), strict=True):
        if seen[start_row, start_column]:
            continue
        seen[start_row, start_column] = True
        stack = [(int(start_row), int(start_column))]
        top, bottom, left, right = rows, -1, columns, -1
        while stack:
            row, column = stack.pop()
            top, bottom = min(top, row), max(bottom, row)
            left, right = min(left, column), max(right, column)
            for next_row in range(max(row - 1, 0), min(row + 2, rows)):
                for next_column in range(max(column - 1, 0), min(column + 2, columns)):
                    if region[next_row, next_column] and not seen[next_row, next_column]:
                        seen[next_row, next_column] = True
                        stack.append((next_row, next_column))
        yield top, bottom, left, right


def has_raised_mark(scan: Scan, ink: InkLine, x1: float, x2: float) -> bool:
    """Return whether a mark of ink lies above the letters of a line between x1 and x2.

    The mark is a piece of ink apart from the letters, as an apostrophe.
    """
    em = ink.em
    top = ink.baseline - MARK_SEARCH_ABOVE_EM * em
    left = x1 - MARK_SEARCH_BESIDE_EM * em
    region = scan.region(left, top, x2 + MARK_SEARCH_BESIDE_EM * em, ink.baseline)
    rows, columns = region.shape
    # Rows of pixels count from the top, so the lowest bottom has the highest row.
    lowest_bottom = scan.row(ink.baseline - INK_WORD_BAND_TOP_EM * em) - scan.row(top)
    highest_bottom = scan.row(ink.baseline - MARK_BOTTOM_MAX_EM * em) - scan.row(top)
    first = scan.column(x1) - scan.column(left)
    last = scan.column(x2) - scan.column(left)
    return any(
        mark_top > 0
        and highest_bottom <= bottom < lowest_bottom
        and mark_left > 0
        and mark_right < columns - 1
        and mark_left < last
        and mark_right >= first
        for mark_top, bottom, mark_left, mark_right in ink_components(region)
    )


def shows_raised_mark(text: str) -> bool:
    """Return whether characters show a mark above their letters, as accents and apostrophes."""
    return any(
        char in RAISED_MARK_CHARS
        or category(char) in {'Pi', 'Pf'}
        or any(combining(part) for part in normalize('NFD', char))
        for char in text
    )


def word_bounds(word: Sequence[PdfTextChar]) -> tuple[float, float]:
    """Return the left and right ends of a word of the text."""
    return min(char['bbox'][0] for char in word), max(char['bbox'][2] for char in word)


def text_units(words: Sequence[Sequence[PdfTextChar]]) -> list[tuple[int, int]]:
    """Return the words of a line's text as matched with the ink, as ranges of word indices.

    Words of marks or punctuation alone, which show no ink in the band of
    words, belong to the nearer word beside them, as in the ink, together
    with the marks next to them.
    """
    is_mark = [
        all(char in INK_WORD_MARK_CHARS for item in word for char in item.get('char', ''))
        for word in words
    ]
    if all(is_mark):
        return [(0, len(words))]
    units: list[list[int]] = []
    index = 0
    while index < len(words):
        if not is_mark[index]:
            units.append([index, index + 1])
            index += 1
            continue
        end = index
        while end < len(words) and is_mark[end]:
            end += 1
        left_gap = word_bounds(words[index])[0] - word_bounds(words[index - 1])[1] if units else 0.0
        right_gap = (
            word_bounds(words[end])[0] - word_bounds(words[end - 1])[1] if end < len(words) else 0.0
        )
        if units and (end == len(words) or left_gap <= right_gap):
            units[-1][1] = end
        else:
            units.append([index, end + 1])
            end += 1
        index = end
    return [(first, last) for first, last in units]


@dataclass(frozen=True)
class WordMatch:
    """The words of a line's text matched with those of its ink.

    units are the words of the text as matched, as ranges of word indices,
    text_bounds and ink_bounds the left and right ends of the units and of
    the words of the ink, and matches those of match_words.
    """

    words: list[list[PdfTextChar]]
    spaces: list[list[PdfTextChar]]
    units: list[tuple[int, int]]
    text_bounds: list[tuple[float, float]]
    ink_bounds: list[tuple[float, float]]
    matches: list[tuple[int, int, int, int]]


def match_line_words(scan: Scan, line: PdfTextLine, ink: InkLine) -> WordMatch | None:
    """Match the words of a line's text with those of its ink, if they match closely."""
    words, spaces = text_words(line)
    if not words:
        return None
    units = text_units(words)
    text_bounds = [
        (word_bounds(words[first])[0], word_bounds(words[last - 1])[1]) for first, last in units
    ]
    ink_bounds = ink_words(scan, ink)
    matches = match_words(text_bounds, ink_bounds, ink.em)
    if matches is None:
        return None
    return WordMatch(words, spaces, units, text_bounds, ink_bounds, matches)


def find_spurious_spaces(
    scan: Scan, line: PdfTextLine, ink: InkLine, matched: WordMatch | None = None
) -> list[PdfTextChar]:
    """Return the space characters of a line's text where its ink shows no space.

    A space is spurious between words that are matched with a single word of
    the ink where it sets letters of a word apart, see sets_letters_apart,
    or a note number apart from the punctuation before it, unless the ink shows a mark above the
    letters there that the OCR engine read as a space. The words of the line
    are matched with its ink unless matched gives that.
    """
    if len(text_words(line)[0]) < 2:
        return []
    if matched is None:
        matched = match_line_words(scan, line, ink)
    if matched is None:
        return []
    words, spaces, units = matched.words, matched.spaces, matched.units
    text_bounds, ink_bounds = matched.text_bounds, matched.ink_bounds
    reach = MARK_REACH_EM * ink.em
    unit_chars = [[char for word in words[slice(*unit)] for char in word] for unit in units]
    spurious: list[PdfTextChar] = []
    for first, last, ink_first, ink_last in matched.matches:
        text_x1, text_x2 = text_bounds[first][0], text_bounds[last - 1][1]
        if last - first < 2 or ink_last - ink_first > 1 or text_x2 <= text_x1:
            continue
        ink_x1, ink_x2 = ink_bounds[ink_first]
        factor = (ink_x2 - ink_x1) / (text_x2 - text_x1)
        single = [is_single_letter(unit_chars[unit]) for unit in range(first, last)]
        for unit in range(first, last - 1):
            if not has_alphanumeric(unit_chars[unit]) or not has_alphanumeric(unit_chars[unit + 1]):
                continue
            # The space between two units follows the last word of the first.
            index = units[unit][1] - 1
            before, after = words[index], words[index + 1]
            if not sets_letters_apart(
                single, unit - first, before[-1]['char'] + after[0]['char']
            ) and not is_note_reference(unit_chars[unit], unit_chars[unit + 1]):
                continue
            x = ink_x1 + ((before[-1]['bbox'][2] + after[0]['bbox'][0]) / 2 - text_x1) * factor
            if not shows_raised_mark(before[-1]['char'] + after[0]['char']) and has_raised_mark(
                scan, ink, x - reach, x + reach
            ):
                continue
            spurious.extend(spaces[index])
    return spurious


def find_missing_spaces(
    matched: WordMatch, object_starts: Set[int], em: float
) -> list[tuple[PdfTextChar, PdfTextChar]]:
    """Return the adjoining characters of words of a line's text where its ink shows a space.

    The characters come from different text objects, where object_starts
    holds the ids of characters starting a text object, and the word of the
    text that they are in is matched with several words of the ink, a gap
    between which lies where the boundary between them falls.
    """
    ink_bounds = matched.ink_bounds
    word_gaps = [
        ink_bounds[after[2]][0] - ink_bounds[before[3] - 1][1]
        for before, after in pairwise(matched.matches)
    ]
    if len(word_gaps) < MIN_MISSING_SPACE_WORD_GAPS:
        return []
    min_gap = MIN_MISSING_SPACE_GAP_SHARE * float(np.median(word_gaps))
    missing: list[tuple[PdfTextChar, PdfTextChar]] = []
    for first, last, ink_first, ink_last in matched.matches:
        text_x1, text_x2 = matched.text_bounds[first][0], matched.text_bounds[last - 1][1]
        if ink_last - ink_first < 2 or text_x2 <= text_x1:
            continue
        ink_x1 = ink_bounds[ink_first][0]
        factor = (ink_bounds[ink_last - 1][1] - ink_x1) / (text_x2 - text_x1)
        boundaries = [
            (ink_x1 + ((left['bbox'][2] + right['bbox'][0]) / 2 - text_x1) * factor, left, right)
            for unit in matched.units[first:last]
            for word in matched.words[slice(*unit)]
            for index, (left, right) in enumerate(pairwise(word))
            if id(right) in object_starts
            and has_alphanumeric(word[: index + 1])
            and has_alphanumeric(word[index + 1 :])
        ]
        for before, after in pairwise(ink_bounds[ink_first:ink_last]):
            if after[0] - before[1] < min_gap:
                continue
            center = (before[1] + after[0]) / 2
            nearest = min(boundaries, key=lambda item: abs(item[0] - center), default=None)
            if nearest is not None and abs(nearest[0] - center) <= MAX_MISSING_SPACE_SHIFT_EM * em:
                missing.append((nearest[1], nearest[2]))
    return missing


def insert_spaces(line: PdfTextLine, pairs: Sequence[tuple[PdfTextChar, PdfTextChar]]) -> None:
    """Insert a space between each pair of adjoining characters of a line, in place."""
    spans_of = {id(char): span for span in line.get('spans', []) for char in span.get('chars', [])}
    done: set[int] = set()
    for left, right in pairs:
        if id(left) in done or id(left) not in spans_of:
            continue
        done.add(id(left))
        insert_space(spans_of[id(left)], left, right)


def sets_letters_apart(single: Sequence[bool], index: int, chars: str) -> bool:
    """Return whether a space sets apart letters of a word, as OCR does.

    single tells for the words around the space whether they are single
    letters or digits, the space following the one at index, and chars are
    the characters beside it. Such a space lies between single letters, or
    between a run of them and the rest of their word, or beside a single
    letter at an apostrophe, as in `d ’un`. A single letter between longer
    words, as in `of a`, is a word of its own.
    """
    before, after = single[index], single[index + 1]
    if before and after:
        return True
    if before and index > 0 and single[index - 1]:
        return True
    if after and index + 2 < len(single) and single[index + 2]:
        return True
    return (before or after) and any(char in APOSTROPHE_CHARS for char in chars)


def is_note_reference(before: Sequence[PdfTextChar], after: Sequence[PdfTextChar]) -> bool:
    """Return whether a word of digits right after punctuation ending a word is a note number."""
    text = ''.join(char.get('char', '') for char in after)
    last = before[-1].get('char', '') if before else ''
    return text.isdigit() and last in NOTE_REFERENCE_AFTER


def is_single_letter(word: Sequence[PdfTextChar]) -> bool:
    """Return whether a word of the text holds a single letter or digit, besides marks."""
    return sum(char.isalnum() for item in word for char in item.get('char', '')) == 1


def has_alphanumeric(word: Sequence[PdfTextChar]) -> bool:
    """Return whether a word of the text holds a letter or digit."""
    return any(char.isalnum() for item in word for char in item.get('char', ''))


def remove_chars(line: PdfTextLine, chars: Sequence[PdfTextChar]) -> None:
    """Remove characters from the spans of a line and from their text, in place.

    Characters whose place in the text of their span is unknown are kept.
    Spans left without characters are dropped.
    """
    removed = {id(char) for char in chars}
    emptied: set[int] = set()
    for span in line.get('spans', []):
        span_chars = span.get('chars', [])
        if not any(id(char) in removed for char in span_chars):
            continue
        ranges = span_char_text_ranges(span)
        text = span.get('text', '')
        dropped: set[int] = set()
        for char in reversed(span_chars):
            text_range = ranges.get(id(char))
            if id(char) in removed and text_range is not None:
                text = text[: text_range[0]] + text[text_range[1] :]
                dropped.add(id(char))
        span['text'] = text
        span['chars'] = [char for char in span_chars if id(char) not in dropped]
        if not span['chars']:
            emptied.add(id(span))
    line['spans'] = [span for span in line.get('spans', []) if id(span) not in emptied]


def group_sizes(sizes: Sequence[tuple[float, int]]) -> list[float]:
    """Return the sizes of the given weighted sizes, grouped around their most common ones.

    The most common size, by the weight of the sizes within the group ratio
    of it, takes all sizes within that ratio, which take the size of their
    weighted median. The group is then gathered again around it, so that it
    takes the sizes on both sides of it. The other sizes are grouped
    likewise, the most common ones first.
    """
    if not sizes:
        return []
    order = np.argsort([size for size, _ in sizes], kind='stable')
    values = np.log([sizes[index][0] for index in order])
    weights = np.array([sizes[index][1] for index in order], dtype=np.float64)
    radius = math.log(SIZE_GROUP_RATIO)
    lows = np.searchsorted(values, values - radius, side='left')
    highs = np.searchsorted(values, values + radius, side='right')
    remaining = np.ones(len(values), dtype=bool)
    grouped = np.zeros(len(values))

    def weighted_median(position: int) -> int:
        members = np.flatnonzero(remaining[lows[position] : highs[position]]) + lows[position]
        cumulative = np.cumsum(weights[members])
        return int(members[np.searchsorted(cumulative, cumulative[-1] / 2)])

    while remaining.any():
        cumulative = np.concatenate(([0.0], np.cumsum(np.where(remaining, weights, 0.0))))
        near = np.where(remaining, cumulative[highs] - cumulative[lows], -1.0)
        middle = weighted_median(weighted_median(int(np.argmax(near))))
        members = slice(lows[middle], highs[middle])
        grouped[members] = np.where(
            remaining[members], round(math.exp(values[middle]), 1), grouped[members]
        )
        remaining[members] = False
    result = [0.0] * len(sizes)
    for position, index in enumerate(order):
        result[int(index)] = float(grouped[position])
    return result


def nearest_group(size: float, groups: Sequence[float]) -> float:
    """Return the group size within the group ratio of a size, or the size itself."""
    near = [group for group in groups if abs(math.log(group / size)) <= math.log(SIZE_GROUP_RATIO)]
    return min(near, key=lambda group: abs(math.log(group / size))) if near else round(size, 1)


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


def render_scan(pdf_page: pdfium.PdfPage, page: Page) -> Scan:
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
    scan = render_scan(pdf_page, page)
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
        right_bound = min(
            (
                other[0] - MAX_INK_LEAD * size
                for other in boxes
                if other[0] > box[0] + size and overlap_share(box, other) >= SAME_LINE_OVERLAP
            ),
            default=page_width,
        )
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
    """Return the ids of the characters starting a text object other than the one before."""
    objects = [
        object_address(pdfium_c.FPDFText_GetTextObject(text_page.raw, char['char_idx']))
        for char in chars
    ]
    return frozenset(
        id(char)
        for char, (before, current) in zip(chars[1:], pairwise(objects), strict=True)
        if current is not None and current != before
    )


def find_space_changes(scan: Scan, line: OcrLine) -> None:
    """Find the spaces of a line's text that its measured ink does not show, and those it lacks."""
    matched = match_line_words(scan, line.line, line.ink)
    line.spurious_spaces = find_spurious_spaces(scan, line.line, line.ink, matched)
    line.missing_spaces = (
        find_missing_spaces(matched, line.object_starts, line.ink.em) if matched else []
    )


def baseline_offset(line: OcrLine) -> float:
    """Return how far the measured baseline of a line lies below its origin, in OCR sizes."""
    return (line.ink.baseline - line.origin) / line.ocr_size


def typical_placements(lines: Sequence[OcrLine]) -> dict[str, Placement]:
    """Return the typical placement of each kind of line with enough lines of its kind."""
    placements: dict[str, Placement] = {}
    for kind in ('x', 'cap', 'mixed'):
        same = [line for line in lines if line.ink.kind == kind]
        if len(same) < MIN_TYPICAL_LINES:
            continue
        scales = [line.ink.em / line.ocr_size for line in same if line.ink.height is not None]
        placements[kind] = Placement(
            float(np.median([baseline_offset(line) for line in same])),
            float(np.median(scales)) if len(scales) >= MIN_TYPICAL_LINES else None,
        )
    return placements


def is_misplaced(line: OcrLine, placements: dict[str, Placement]) -> bool:
    """Return whether the measured baseline of a line lies far below its typical placement."""
    placement = placements.get(line.ink.kind)
    return placement is not None and baseline_offset(line) - placement.offset > BASELINE_TOLERANCE


def has_implausible_size(line: OcrLine, placements: dict[str, Placement]) -> bool:
    """Return whether the measured height of a line is far from its typical proportion."""
    placement = placements.get(line.ink.kind)
    return (
        line.ink.height is not None
        and placement is not None
        and placement.scale is not None
        and abs(math.log(line.ink.em / line.ocr_size / placement.scale)) > math.log(SIZE_TOLERANCE)
    )


def remeasure(scan: Scan, line: OcrLine, placement: Placement) -> None:
    """Measure a misplaced line again where its typical placement expects its baseline.

    Where the scan shows no baseline there either, the line is placed at the
    expected baseline, along the box of the text layer, with its size
    estimated from the OCR size, or else left to its neighbors.
    """
    expected = line.origin + placement.offset * line.ocr_size
    ink = measure_line(
        scan,
        line.text,
        line.box,
        line.origin,
        line.ocr_size,
        line.right_bound,
        (
            expected - RETRY_SEARCH_ABOVE * line.ocr_size,
            expected + RETRY_SEARCH_BELOW * line.ocr_size,
        ),
    )
    if ink is None or ink.baseline - expected > BASELINE_TOLERANCE * line.ocr_size:
        scale = placement.scale if placement.scale is not None else 1.0
        line.ink = InkLine(
            line.box[0], line.box[2], expected, scale * line.ocr_size, None, line.ink.kind, None
        )
        line.estimated = placement.scale is not None
        line.spurious_spaces = []
        line.missing_spaces = []
        return
    line.ink = ink
    find_space_changes(scan, line)


def estimate_size(line: OcrLine, placement: Placement) -> None:
    """Estimate the size of a line from its OCR size, by the typical proportion of its kind."""
    assert placement.scale is not None
    line.ink = replace(line.ink, em=placement.scale * line.ocr_size, height=None)
    line.estimated = True


def defer_closing_capital_heights(lines: Sequence[OcrLine]) -> None:
    """Leave the height of capitals and digits closing a block of lowercase lines alone, in place.

    The height of capitals and digits tells the size of a line only by their
    usual proportion to the x-height, which faces vary in, by up to an eighth.
    Where such a line closes its `pdftext` block below a lowercase line that
    the text layer sets in about the same size, as `1963.` closing a
    bibliography entry, it takes the size of its block instead.
    """
    blocks: defaultdict[tuple[int, int], list[OcrLine]] = defaultdict(list)
    for line in lines:
        blocks[line.page_index, line.block_index].append(line)
    for block in blocks.values():
        if len(block) < 2:
            continue
        above, last = block[-2], block[-1]
        if (
            last.ink.kind == 'cap'
            and last.ink.height is not None
            and above.ink.kind == 'x'
            and above.ink.height is not None
            and abs(math.log(above.ocr_size / last.ocr_size)) <= math.log(SIZE_GROUP_RATIO)
        ):
            last.ink = replace(last.ink, height=None)


def assign_sizes(lines: Sequence[OcrLine]) -> None:
    """Give the measured lines of a document their sizes, grouped around common ones.

    Lines whose size is estimated take the common size nearest to their
    estimate, as their neighbors may be set in another size. Other lines
    whose letters do not tell their height take the size of the nearest
    line of their `pdftext` block that does, or else of the nearest line
    above or below them in their column, or else their own estimate.
    """
    measured = [line for line in lines if line.ink.height is not None]
    for line, size in zip(
        measured,
        group_sizes([(line.ink.em, line.weight) for line in measured]),
        strict=True,
    ):
        line.size = size
    groups = sorted({line.size for line in measured if line.size is not None})
    for index, line in enumerate(lines):
        if line.size is not None:
            continue
        if line.estimated:
            line.size = nearest_group(line.ink.em, groups)
            continue
        same_block = [
            other
            for other in (*reversed(lines[:index]), *lines[index + 1 :])
            if other.ink.height is not None
            and other.page_index == line.page_index
            and other.block_index == line.block_index
        ]
        same_column = sorted(
            (
                other
                for other in measured
                if other.page_index == line.page_index
                and min(other.ink.x2, line.ink.x2) > max(other.ink.x1, line.ink.x1)
            ),
            key=lambda other: abs(other.ink.baseline - line.ink.baseline),
        )
        nearest = [*same_block, *same_column]
        line.size = nearest[0].size if nearest else nearest_group(line.ink.em, groups)


def has_trusted_size(line: OcrLine) -> bool:
    """Return whether the measured size of a line is close to the size it is given.

    Measurements in other sizes, or estimated ones, are not trusted to show
    the spaces of the line.
    """
    return (
        not line.estimated
        and line.size is not None
        and abs(math.log(line.ink.em / line.size)) <= math.log(SIZE_GROUP_RATIO)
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


def repair_ocr_text_layers(input_path: Path, page_list: Sequence[Page]) -> OcrLayout:
    """Replace the geometry of invisible text over scans by that of the ink, in place.

    Lines that `pdftext` joined from printed lines are split first, on all
    pages. Return which pages are scans with text layers, and the rules
    printed on them.
    """
    layout = OcrLayout()
    lines: list[OcrLine] = []
    pdf = pdfium.PdfDocument(input_path)
    try:
        for page_index, page in enumerate(page_list):
            page_no = page.get('page', page_index)
            if page.get('rotation') or not 0 <= page_no < len(pdf):
                continue
            pdf_page = pdf[page_no]
            text_page = pdf_page.get_textpage()
            try:
                split_joined_lines(text_page, page)
                lines.extend(measure_page(pdf_page, text_page, page, page_index, layout))
            finally:
                text_page.close()
                pdf_page.close()
        placements = typical_placements(lines)
        misplaced: defaultdict[int, list[OcrLine]] = defaultdict(list)
        for line in lines:
            if is_misplaced(line, placements):
                misplaced[line.page_index].append(line)
        # Pages are rendered again rather than kept, as their scans are large.
        for page_index, page_lines in misplaced.items():
            page = page_list[page_index]
            pdf_page = pdf[page.get('page', page_index)]
            try:
                scan = render_scan(pdf_page, page)
            finally:
                pdf_page.close()
            for line in page_lines:
                remeasure(scan, line, placements[line.ink.kind])
    finally:
        pdf.close()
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
