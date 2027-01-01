"""Group the script glyphs of a visual line and nest the scripts within them.

Scripts are recognized glyph by glyph, against the ordinary text of their
line. Symbols set in other fonts, whose glyph boxes hide that they are
shifted, are missing then, and a script within a script is judged against
the wrong text. Glyphs of one size and level that follow each other closely
therefore form one script, and smaller glyphs shifted relative to them are
scripts within it, even where the extraction split them into several records.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from frompdf.line_scripts import (
    SCRIPT_MAX_SIZE_RATIO,
    ScriptGlyph,
    ScriptKind,
    positioned_glyphs,
    script_kind,
)
from frompdf.line_typography import Box
from frompdf.models import InlineRange
from frompdf.page_records import Line as PdfTextLine

# Distances are relative to the font size of the script. Words and operators
# in the exponent of lipics-51's `2^⌈c₁ log U⌉` lie 0.27 em apart, while its
# nested subscript touches its base. Glyphs overlap slightly where they are
# kerned; one starting further left is stacked with the script instead.
GROUP_MAX_GAP_EM = 0.5
NESTED_MAX_GAP_EM = 0.2
GROUP_MAX_OVERLAP_EM = 0.1
# Font sizes within this share of each other are the same.
SAME_SIZE_TOLERANCE = 0.08
# Glyphs of one level are centered at the same height within this share of
# their own height. The boxes of brackets and relations are taller than those
# of letters, but centered alike. Small capitals on the baseline after a
# superscript are off by more than half of it.
SAME_LEVEL_TOLERANCE = 0.15


@dataclass
class ScriptGroup:
    """Consecutive small glyphs of a visual line, set on one level, with their own scripts.

    Each glyph is given with the index of its line record. The kind is None
    until a glyph recognized as a script joins the group.
    """

    size: float
    kind: ScriptKind | None = None
    level: list[Box] = field(default_factory=list)
    glyphs: list[tuple[int, ScriptGlyph, ScriptKind | None]] = field(default_factory=list)

    def add(self, record: int, glyph: ScriptGlyph, kind: ScriptKind | None) -> bool:
        """Add the next glyph of the line, given its kind if it is a script of the line.

        Return whether the glyph belongs to the group.
        """
        box, size = glyph[3], glyph[4]
        if not self.glyphs:
            self.kind = kind
            self.level.append(box)
            self.glyphs.append((record, glyph, None))
            return True
        gap = box[0] - self.glyphs[-1][1][3][2]
        if not -GROUP_MAX_OVERLAP_EM * self.size <= gap <= GROUP_MAX_GAP_EM * self.size:
            return False
        reference = min(self.level, key=lambda other: abs(other[2] - box[0]))
        if (
            self.kind is not None
            and size <= self.size * SCRIPT_MAX_SIZE_RATIO
            and gap <= NESTED_MAX_GAP_EM * self.size
        ):
            nested = script_kind(box, reference)
            if nested is not None:
                self.glyphs.append((record, glyph, nested))
                return True
        offset = abs((box[1] + box[3]) - (reference[1] + reference[3])) / 2
        if (
            abs(size - self.size) > self.size * SAME_SIZE_TOLERANCE
            or offset > (reference[3] - reference[1]) * SAME_LEVEL_TOLERANCE
            or (kind is not None and self.kind is not None and kind != self.kind)
        ):
            return False
        self.kind = self.kind or kind
        self.level.append(box)
        self.glyphs.append((record, glyph, None))
        return True

    def ranges(self) -> list[tuple[int, InlineRange]]:
        """Return the script ranges of the group, each with the index of its line record.

        The range of the script itself comes before those nested in it, and
        covers the whitespace between its glyphs.
        """
        if self.kind is None:
            return []
        found: list[tuple[int, InlineRange]] = []
        for record in dict.fromkeys(record for record, _, _ in self.glyphs):
            glyphs: list[tuple[ScriptGlyph, ScriptKind | None]] = [
                (glyph, nested) for other, glyph, nested in self.glyphs if other == record
            ]
            found.append((record, InlineRange(glyphs[0][0][0], glyphs[-1][0][1], self.kind)))
            for glyph, nested in glyphs:
                if nested is not None:
                    found.append((record, InlineRange(glyph[0], glyph[1], nested)))
        return found


def grouped_script_ranges(
    records: Sequence[tuple[PdfTextLine, Sequence[InlineRange]]],
) -> list[tuple[InlineRange, ...]]:
    """Return the script ranges of each record of a visual line, grouped and nested.

    The records are given in the order of their text, each with the ranges of
    its glyphs recognized as scripts of the line. A script within a script of
    the same kind, as in `n^O(c²)`, is covered by two ranges of that kind.
    """
    if not any(scripts for _, scripts in records):
        return [() for _ in records]
    glyphs: list[tuple[int, ScriptGlyph, ScriptKind | None]] = []
    for index, (line_dict, scripts) in enumerate(records):
        kinds: dict[int, ScriptKind] = {
            run.start: run.kind for run in scripts if run.kind == 'sup' or run.kind == 'sub'
        }
        glyphs.extend((index, glyph, kinds.get(glyph[0])) for glyph in positioned_glyphs(line_dict))
    largest = max((glyph[4] for _, glyph, kind in glyphs if kind is None), default=0.0)

    groups: list[ScriptGroup] = []
    current: ScriptGroup | None = None
    for index, glyph, kind in glyphs:
        if current is not None and current.add(index, glyph, kind):
            continue
        current = None
        # A symbol not recognized as a script may still open one, as the
        # bracket in `2^⌈c₁ log U⌉`.
        if kind is not None or glyph[4] <= largest * SCRIPT_MAX_SIZE_RATIO:
            current = ScriptGroup(glyph[4])
            current.add(index, glyph, kind)
            groups.append(current)

    ranges: list[list[InlineRange]] = [[] for _ in records]
    for group in groups:
        for index, run in group.ranges():
            ranges[index].append(run)
    return [tuple(found) for found in ranges]
