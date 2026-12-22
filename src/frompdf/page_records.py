"""The records of page text: pages of blocks of lines of spans of characters.

Boxes are in points from the top left of the page as displayed.
"""

from typing import Any, NotRequired, TypedDict

Bbox = list[float]
Font = dict[str, Any]


class Char(TypedDict):
    bbox: Bbox
    char: str
    rotation: float
    font: Font
    # The pdfium index of the character; a character outside the Basic
    # Multilingual Plane has the index of its first UTF-16 code unit.
    char_idx: int
    # The font code of a glyph without a Unicode mapping, which char then
    # holds as a character, as the `\x03` of an unnamed math symbol.
    code: NotRequired[int]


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
