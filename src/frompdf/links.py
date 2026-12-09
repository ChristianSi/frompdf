"""Read hyperlinks from link annotations and resolve their ranges for Markdown links.

`pdftext` reports text only, so link annotations are read with pypdfium2, in
the coordinates `pdftext` uses for text: points from the top left of the
page's crop box. Only links to absolute URIs are kept. Links within the
document, as from a table of contents to its sections, point to pages that
Markdown output does not have, and relative URIs or scripts point nowhere
useful outside the PDF.
"""

import ctypes
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from frompdf.models import LinkRange
from frompdf.scripts import AnnotatedText, merged_script_runs
from frompdf.text_extraction import Page

# A box (left, top, right, bottom) in `pdftext` coordinates.
LinkBox = tuple[float, float, float, float]

# An absolute URI starts with a scheme. Scripts and local files are no
# destinations a reader of the Markdown can follow.
URI_SCHEME_PATTERN = re.compile(r'[A-Za-z][A-Za-z0-9+.-]*:')
EXCLUDED_URI_SCHEMES = frozenset({'javascript', 'file'})

# Link text showing its own target, as cc-style-guide's
# `flickr.com/photos/…` for `https://www.flickr.com/photos/…`, is left as
# plain text. They are compared with percent-encoding decoded, without
# whitespace and a trailing slash, and without the scheme, a leading `www.`,
# and the resolver of a DOI, as in `doi:10.1145/…` for
# `http://dx.doi.org/10.1145/…`.
SHOWN_TARGET_PREFIX_PATTERN = re.compile(
    r'^(?:(?:https?|ftp)://|mailto:)?(?:www\.)?(?:(?:dx\.)?doi\.org/|doi:)?', re.I
)
# Punctuation following the linked words, which link areas often cover.
LINK_TRAILING_PUNCTUATION = frozenset('.,;:!?')
# Brackets and quotation marks enclosing linked words, with their counterparts.
LINK_OPENERS = {'(': ')', '[': ']', '{': '}', '“': '”', '‘': '’', '«': '»', '"': '"', "'": "'"}
LINK_CLOSERS = {closer: opener for opener, closer in LINK_OPENERS.items()}


@dataclass(frozen=True)
class LinkArea:
    """An area of a page linking to a URI, in `pdftext` coordinates.

    boxes are the quadrilaterals of the link, as boxes, or its rectangle if
    it has none.
    """

    boxes: tuple[LinkBox, ...]
    target: str


def is_external_target(uri: str) -> bool:
    """Return whether a URI is absolute and can be followed outside the PDF."""
    scheme = URI_SCHEME_PATTERN.match(uri)
    return scheme is not None and scheme.group()[:-1].lower() not in EXCLUDED_URI_SCHEMES


def link_target(document: Any, link: Any) -> str | None:
    """Return the URI that a link annotation leads to, if it is external."""
    action = pdfium_c.FPDFLink_GetAction(link)
    if not action or pdfium_c.FPDFAction_GetType(action) != pdfium_c.PDFACTION_URI:
        return None
    length = pdfium_c.FPDFAction_GetURIPath(document, action, None, 0)
    if length <= 1:
        return None
    buffer = ctypes.create_string_buffer(length)
    pdfium_c.FPDFAction_GetURIPath(document, action, buffer, length)
    # URIs are 7-bit ASCII by the PDF specification, though some producers
    # write UTF-8.
    uri = buffer.value.decode('utf-8', errors='replace').strip()
    return uri if is_external_target(uri) else None


def link_boxes(link: Any) -> list[tuple[float, float, float, float]]:
    """Return the boxes (left, bottom, right, top) of a link in PDF page space."""
    boxes: list[tuple[float, float, float, float]] = []
    for index in range(max(pdfium_c.FPDFLink_CountQuadPoints(link), 0)):
        quad = pdfium_c.FS_QUADPOINTSF()
        if pdfium_c.FPDFLink_GetQuadPoints(link, index, quad):
            xs = (quad.x1, quad.x2, quad.x3, quad.x4)
            ys = (quad.y1, quad.y2, quad.y3, quad.y4)
            boxes.append((min(xs), min(ys), max(xs), max(ys)))
    if boxes:
        return boxes
    rect = pdfium_c.FS_RECTF()
    if not pdfium_c.FPDFLink_GetAnnotRect(link, rect):
        return []
    return [
        (
            min(rect.left, rect.right),
            min(rect.top, rect.bottom),
            max(rect.left, rect.right),
            max(rect.top, rect.bottom),
        )
    ]


def extract_links(input_path: Path, page_list: Sequence[Page]) -> dict[int, list[LinkArea]]:
    """Return the areas linking to external URIs on each page, by page number starting at 1.

    Rotated pages are skipped, as for rules.
    """
    links_by_page: dict[int, list[LinkArea]] = {}
    pdf = pdfium.PdfDocument(input_path)
    try:
        for page_no, page_dict in enumerate(page_list, start=1):
            if page_dict.get('rotation', 0) or page_no > len(pdf):
                continue
            page = pdf[page_no - 1]
            try:
                # Mirror pdftext's mapping from PDF page space to its coordinates.
                left, bottom, _, top = page.get_bbox()
                height = math.ceil(abs(top - bottom))
                areas: list[LinkArea] = []
                position = ctypes.c_int(0)
                link = pdfium_c.FPDF_LINK()
                while pdfium_c.FPDFLink_Enumerate(page.raw, position, link):
                    target = link_target(pdf.raw, link)
                    boxes = link_boxes(link) if target else []
                    if target and boxes:
                        areas.append(
                            LinkArea(
                                tuple(
                                    (
                                        x1 - left,
                                        height - (y2 - bottom),
                                        x2 - left,
                                        height - (y1 - bottom),
                                    )
                                    for x1, y1, x2, y2 in boxes
                                ),
                                target,
                            )
                        )
            finally:
                page.close()
            if areas:
                links_by_page[page_no] = areas
    finally:
        pdf.close()
    return links_by_page


def link_at(areas: Sequence[LinkArea], x: float, y: float) -> str | None:
    """Return the target of the first link area containing a point."""
    for area in areas:
        if any(x1 <= x <= x2 and y1 <= y <= y2 for x1, y1, x2, y2 in area.boxes):
            return area.target
    return None


def continues_link(text: str, previous: LinkRange, start: int, target: str) -> bool:
    """Return whether a link to target starting at start continues the previous link.

    Pieces of a link broken across lines are separated by whitespace only.
    Within a word, characters between them may lie outside the link areas, as
    a hyphen at the line end or the dots of a DOI.
    """
    gap = text[previous.end : start]
    return (
        previous.target == target
        and previous.end <= start
        and (not gap.strip() or not any(char.isspace() for char in gap))
    )


def runs_of_targets(text: str, targets: dict[int, str]) -> list[LinkRange]:
    """Return link ranges covering the positions of text with the same target.

    Characters between positions of the same target, which pdftext may
    report without a box, belong to the link if continues_link joins them.
    """
    runs: list[LinkRange] = []
    for position in sorted(targets):
        target = targets[position]
        if runs and continues_link(text, runs[-1], position, target):
            runs[-1] = replace(runs[-1], end=position + 1)
        else:
            runs.append(LinkRange(position, position + 1, 'link', target))
    return runs


def shown_target_core(value: str) -> str:
    """Return a URI or the text showing it without the parts that may differ between them."""
    value = ''.join(unquote(value).split())
    return SHOWN_TARGET_PREFIX_PATTERN.sub('', value).rstrip('/').casefold()


def shows_target(text: str, target: str) -> bool:
    """Return whether link text is its own target, as a URL or DOI set out in the text."""
    shown = shown_target_core(text)
    return bool(shown) and shown == shown_target_core(target)


def trimmed_link_text(text: str, start: int, end: int) -> tuple[int, int]:
    """Return the edges of a link without surrounding whitespace and punctuation.

    Link areas often reach over punctuation following the linked words, such
    as a period or colon, or the brackets around them, as in `(online)`.
    A bracket or quotation mark moves outside if the link holds no
    counterpart for it, or if it encloses all of the link with its
    counterpart, and nothing else of their kind is within.
    """
    while True:
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        content = text[start:end]
        if not content:
            return start, end
        first, last = content[0], content[-1]
        if last in LINK_TRAILING_PUNCTUATION:
            end -= 1
        elif first in LINK_OPENERS and LINK_OPENERS[first] == last and len(content) > 1:
            inner = content[1:-1]
            if first in inner or last in inner:
                return start, end
            start, end = start + 1, end - 1
        elif first in LINK_OPENERS and LINK_OPENERS[first] not in content[1:]:
            start += 1
        elif last in LINK_CLOSERS and LINK_CLOSERS[last] not in content[:-1]:
            end -= 1
        else:
            return start, end


def resolve_links(value: AnnotatedText, markers: Iterable[int] = ()) -> list[LinkRange]:
    """Return the link ranges of text as Markdown renders them.

    Ranges of the same target that continue each other, as the pieces of a
    link broken across lines, are merged. Links lose whitespace and
    punctuation at their edges, and links whose text is their own target are
    dropped. The others are split at markers, the positions of inserted text
    such as page markers, and lose partly covered scripts. Links without
    letters or digits are dropped.
    """
    text = value.text
    merged: list[LinkRange] = []
    for run in sorted(
        (run for run in value.ranges if isinstance(run, LinkRange)), key=lambda run: run.start
    ):
        if merged and continues_link(text, merged[-1], run.start, run.target):
            merged[-1] = replace(merged[-1], end=max(merged[-1].end, run.end))
        elif not merged or run.start >= merged[-1].end:
            merged.append(run)
    pieces: list[LinkRange] = []
    for run in merged:
        start, end = trimmed_link_text(text, run.start, run.end)
        if shows_target(text[start:end], run.target):
            continue
        cuts = sorted(marker for marker in set(markers) if start < marker < end)
        edges = [start, *cuts, end]
        pieces.extend(replace(run, start=start, end=end) for start, end in pairwise(edges))
    scripts = merged_script_runs(value.ranges)
    links: list[LinkRange] = []
    for run in pieces:
        start, end = run.start, run.end
        for script in scripts:
            if script.start < start < script.end:
                start = script.end
            if script.start < end < script.end:
                end = script.start
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if any(char.isalnum() for char in text[start:end]):
            links.append(replace(run, start=start, end=end))
    return links
