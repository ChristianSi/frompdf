"""Records of scanned pages and the lines of their OCR text layers."""

from collections.abc import Set
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

from frompdf.page_records import Char as PdfTextChar
from frompdf.page_records import Line as PdfTextLine
from frompdf.rules import Rule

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
    the positions in chars of the characters starting a text object.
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
