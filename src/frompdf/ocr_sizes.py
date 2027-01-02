"""Give the measured lines of OCR text layers their sizes.

Heights measured from a scan scatter by a few percent, so the sizes of a
document are grouped around their most common values. The text layer
places the lines of a document consistently: measurements far from its
typical placement are remeasured or estimated.
"""

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

import numpy as np

from frompdf.ocr_models import InkLine, OcrLine, Placement, Scan
from frompdf.ocr_scan import measure_line
from frompdf.ocr_words import find_space_changes

# Measured sizes within this ratio of a more common size are taken as that
# size. Real steps between sizes of type are larger, while the measured
# heights of lines in the same size scatter by up to about this much.
SIZE_GROUP_RATIO = 1.1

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
    order: list[int] = np.argsort([size for size, _ in sizes], kind='stable').tolist()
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
        result[index] = float(grouped[position])
    return result


def nearest_group(size: float, groups: Sequence[float]) -> float:
    """Return the group size within the group ratio of a size, or the size itself."""
    near = [group for group in groups if abs(math.log(group / size)) <= math.log(SIZE_GROUP_RATIO)]
    return min(near, key=lambda group: abs(math.log(group / size))) if near else round(size, 1)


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
