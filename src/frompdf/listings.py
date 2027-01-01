"""Recognize listings of code, such as algorithms, whose lines are numbered.

The lines of a listing carry consecutive numbers aligned in a column of their
own, and their text starts at several levels of indentation to the right of it.
The entries of numbered lists and bibliographies instead share one left edge,
and the numbered lines of a manuscript mostly fill their measure. Lines without
a number, such as comments and the rest of wrapped lines, may come in between.
Listings without line numbers are not recognized.
"""

import re
from dataclasses import dataclass, field
from itertools import pairwise
from statistics import median

from frompdf.continuations import line_separator
from frompdf.line_features import close_font_size, same_physical_line
from frompdf.models import Line
from frompdf.scripts import AnnotatedText, plain_scripts

# The number of a line, as `7` in lipics-51's Algorithm 1, or `7:` as set by
# LaTeX's algorithmic packages. Blank lines of code may hold only a number.
LINE_NUMBER_PATTERN = re.compile(r'(\d{1,3}):?(?:\s+|$)')

# A listing has at least this many numbered lines with text.
MIN_LISTING_LINES = 5
# At most this many lines in a row have no number.
MAX_UNNUMBERED_LINES = 3
# Line numbers share their left or right edge, and the lines of one level of
# indentation their left edge, within this many ems.
ALIGNMENT_EM = 0.5
# Levels of indentation are at least this many ems apart. This is more than
# the width of a digit, by which text may shift after longer numbers.
MIN_LEVEL_STEP_EM = 0.8
# Lines share their levels, unlike centered text: there are at most this many
# levels for each numbered line.
MAX_LEVELS_SHARE = 0.6
# Lines of code follow each other within this many ems, including some space
# set around nested blocks.
MAX_LISTING_ADVANCE_EM = 2.5
# Lines of running text, as in a manuscript with line numbers, are at least this
# many ems long and end within so many ems of the rightmost line end, without
# wide gaps, as before comments set flush right. They make up at most this
# share of the numbered lines of a listing.
MIN_FULL_LINE_WIDTH_EM = 15.0
FULL_LINE_SLACK_EM = 2.0
MAX_WORD_GAP_EM = 1.0
MAX_FULL_LINES_SHARE = 0.2
# The last line of a listing continues only in lines indented past its start
# by this many ems, at most this much further down than the usual line.
MIN_WRAPPED_INDENT_EM = 0.4
MAX_WRAPPED_ADVANCE_RATIO = 1.3

# The smallest step between levels is written as this many spaces. One space
# stands for a width between these limits, in ems.
SPACES_PER_LEVEL = 4
MIN_SPACE_EM = 0.25
MAX_SPACE_EM = 0.7


@dataclass(frozen=True)
class CodeLine:
    """A visual line that may belong to a listing, with its line number, if any.

    label is the number as set, including a colon. content is the text after
    it, starting at text_x1, which is None if there is no text.
    """

    pieces: list[Line]
    label: str
    number: int | None
    number_x1: float
    number_x2: float
    content: AnnotatedText
    text_x1: float | None
    font_size: float

    @property
    def page_no(self) -> int:
        return self.pieces[0].page_no

    @property
    def top(self) -> float:
        return self.pieces[0].y1 or 0.0

    @property
    def right(self) -> float:
        return max(piece.x2 or 0.0 for piece in self.pieces)


@dataclass
class Listings:
    """Recognized listings.

    first_line maps the ID of each line record of a listing to that of the
    first one on the same page. texts maps the ID of the record starting each
    visual line to its text, with its line number and indentation.
    """

    first_line: dict[int, int] = field(default_factory=dict)
    texts: dict[int, str] = field(default_factory=dict)

    def text(self, line_list: list[Line]) -> str:
        """Return the text of lines of a listing."""
        return '\n'.join(self.texts[id(line)] for line in line_list if id(line) in self.texts)


def continues_visual_line(left: Line, right: Line) -> bool:
    """Return whether a record continues the visual line of the record before it.

    Besides records at the same height, these are raised or lowered ones
    mostly overlapping with it, such as scripts.
    """
    if left.page_no != right.page_no:
        return False
    if same_physical_line(left, right):
        return True
    if (
        left.x2 is None
        or left.y1 is None
        or left.y2 is None
        or right.x1 is None
        or right.y1 is None
        or right.y2 is None
    ):
        return False
    overlap = min(left.y2, right.y2) - max(left.y1, right.y1)
    font_size = max(left.font_size or 0.0, right.font_size or 0.0, 1.0)
    return (
        right.x1 >= left.x2 - font_size * 0.25
        and overlap > min(left.y2 - left.y1, right.y2 - right.y1) / 2
    )


def build_code_line(pieces: list[Line], numbered: bool = True) -> CodeLine | None:
    """Build the record of a visual line, or return None if its position is unknown.

    Unless numbered, digits starting the line belong to its text.
    """
    first = pieces[0]
    if first.x1 is None or first.x2 is None or first.y1 is None:
        return None
    text = AnnotatedText(first.text, first.ranges)
    for left, right in pairwise(pieces):
        # Pieces too far apart to be running text, such as a comment set flush
        # right, still belong to the line.
        separator = line_separator(left, right).replace('\n', ' ')
        text += AnnotatedText(separator) + AnnotatedText(right.text, right.ranges)
    font_size = max(piece.font_size or 0.0 for piece in pieces) or 1.0
    match = LINE_NUMBER_PATTERN.match(text.text) if numbered else None
    if match is None:
        return CodeLine(pieces, '', None, first.x1, first.x1, text, first.x1, font_size)
    label = match.group().rstrip()
    content = text.slice(match.end())
    if not content.text:
        text_x1 = None
    elif len(first.text.rstrip()) > len(label):
        text_x1 = first.second_word_x1
    else:
        text_x1 = pieces[1].x1
    if content.text and text_x1 is None:
        return None
    number_x2 = first.words[0].x2 if first.words else first.x1
    return CodeLine(
        pieces, label, int(match.group(1)), first.x1, number_x2, content, text_x1, font_size
    )


def text_starts(lines: list[CodeLine]) -> list[float]:
    """Return where the text of the numbered lines starts."""
    return [line.text_x1 for line in lines if line.number is not None and line.text_x1 is not None]


def indentation_levels(starts: list[float], font_size: float) -> list[float]:
    """Return the left edges of the levels of indentation, from left to right."""
    levels: list[float] = []
    for start in sorted(starts):
        if not levels or start - levels[-1] >= font_size * MIN_LEVEL_STEP_EM:
            levels.append(start)
    return levels


def follows(previous: CodeLine, line: CodeLine) -> bool:
    """Return whether a line is set closely below another, or starts the next page."""
    if previous.page_no != line.page_no:
        return line.page_no == previous.page_no + 1
    font_size = max(previous.font_size, line.font_size)
    return 0 < line.top - previous.top <= font_size * MAX_LISTING_ADVANCE_EM


def same_type_size(line: CodeLine, other: CodeLine) -> bool:
    """Return whether two lines are set in the same size, as far as they have text."""
    return (
        line.text_x1 is None
        or other.text_x1 is None
        or close_font_size(line.font_size, other.font_size)
    )


def continues_numbers(last: CodeLine, line: CodeLine) -> bool:
    """Return whether a line carries the next number, aligned with the last one."""
    tolerance = max(last.font_size, line.font_size) * ALIGNMENT_EM
    return (
        last.number is not None
        and line.number == last.number + 1
        and last.label.endswith(':') == line.label.endswith(':')
        and (
            abs(line.number_x1 - last.number_x1) <= tolerance
            or abs(line.number_x2 - last.number_x2) <= tolerance
        )
        and same_type_size(last, line)
    )


def is_full_line(line: CodeLine, right: float) -> bool:
    """Return whether a line reads like running text filling its measure up to a right edge."""
    if (
        line.text_x1 is None
        or line.right - line.text_x1 < line.font_size * MIN_FULL_LINE_WIDTH_EM
        or line.right < right - line.font_size * FULL_LINE_SLACK_EM
    ):
        return False
    words = [word for piece in line.pieces for word in piece.words if word.x1 >= line.text_x1 - 1.0]
    return all(
        following.x1 - word.x2 < line.font_size * MAX_WORD_GAP_EM
        for word, following in pairwise(words)
    )


def is_listing(lines: list[CodeLine]) -> bool:
    """Return whether lines with consecutive numbers form a listing."""
    numbered = [line for line in lines if line.number is not None and line.text_x1 is not None]
    if len(numbered) < MIN_LISTING_LINES:
        return False
    font_size = median(line.font_size for line in numbered)
    starts = text_starts(numbered)
    levels = indentation_levels(starts, font_size)
    if not 2 <= len(levels) <= len(numbered) * MAX_LEVELS_SHARE:
        return False
    # Code starts at its outermost level, unlike the indented first line of a
    # paragraph. Only the rest of a listing may start further right.
    if numbered[0].number == 1 and starts[0] - levels[0] > font_size * ALIGNMENT_EM:
        return False
    with_letters = sum(any(char.isalpha() for char in line.content.text) for line in numbered)
    if with_letters * 2 < len(numbered):
        return False
    right = max(line.right for line in numbered)
    full = sum(is_full_line(line, right) for line in numbered)
    return full <= len(numbered) * MAX_FULL_LINES_SHARE


def wrapped_end(lines: list[CodeLine], following: list[CodeLine]) -> list[CodeLine]:
    """Return the lines without numbers that continue the last line of a listing."""
    last = lines[-1]
    if last.text_x1 is None:
        return []
    advances = [
        line.top - previous.top
        for previous, line in pairwise(lines)
        if previous.page_no == line.page_no
    ]
    if not advances:
        return []
    wrapped: list[CodeLine] = []
    previous = last
    for line in following:
        if (
            line.page_no != previous.page_no
            or line.text_x1 is None
            or line.text_x1 < last.text_x1 + last.font_size * MIN_WRAPPED_INDENT_EM
            or line.top - previous.top > median(advances) * MAX_WRAPPED_ADVANCE_RATIO
        ):
            break
        wrapped.append(line)
        previous = line
    return wrapped


def render_lines(lines: list[CodeLine]) -> list[str]:
    """Return the text of the lines of a listing, with aligned numbers and indentation."""
    starts = text_starts(lines)
    font_size = median(line.font_size for line in lines if line.text_x1 is not None)
    levels = indentation_levels(starts, font_size)
    step = min(right - left for left, right in pairwise(levels))
    space = min(
        max(step / SPACES_PER_LEVEL, font_size * MIN_SPACE_EM),
        font_size * MAX_SPACE_EM,
    )
    label_width = max(len(line.label) for line in lines)
    texts: list[str] = []
    for line in lines:
        left = line.text_x1 if line.text_x1 is not None else levels[0]
        if line.number is not None:
            # Small shifts within a level, as of glyphs centered in the cells of
            # a typewriter grid, are no indentation.
            left = max(level for level in levels if level <= left)
        indent = max(0, round((left - levels[0]) / space))
        content = plain_scripts(line.content.text, line.content.ranges)
        texts.append(f'{line.label:>{label_width}} {" " * indent}{content}'.rstrip())
    return texts


def find_listings(line_list: list[Line]) -> Listings:
    """Find the listings among ordered lines.

    A listing may continue on the next page, where its lines form another group.
    """
    listings = Listings()
    run: list[CodeLine] = []
    # Lines without numbers after the last numbered one of the run.
    pending: list[CodeLine] = []

    def close_run() -> None:
        if is_listing(run):
            lines = run + wrapped_end(run, pending)
            first_of_page: dict[int, int] = {}
            for line, text in zip(lines, render_lines(lines), strict=True):
                first_id = first_of_page.setdefault(line.page_no, id(line.pieces[0]))
                listings.texts[id(line.pieces[0])] = text
                listings.first_line.update((id(piece), first_id) for piece in line.pieces)
        run.clear()
        pending.clear()

    visual_lines: list[list[Line]] = []
    for line_obj in line_list:
        if visual_lines and continues_visual_line(visual_lines[-1][-1], line_obj):
            visual_lines[-1].append(line_obj)
        else:
            visual_lines.append([line_obj])

    for pieces in visual_lines:
        line = build_code_line(pieces)
        if line is None:
            close_run()
            continue
        if run and follows((pending or run)[-1], line):
            last = run[-1]
            if continues_numbers(last, line):
                run.extend(pending)
                pending.clear()
                run.append(line)
                continue
            starts = text_starts(run)
            # Digits may also start a comment or the rest of a wrapped line.
            unnumbered = build_code_line(pieces, numbered=False)
            if (
                unnumbered is not None
                and starts
                and len(pending) < MAX_UNNUMBERED_LINES
                and unnumbered.number_x1 >= min(starts) - line.font_size * ALIGNMENT_EM
                and same_type_size(last, unnumbered)
            ):
                pending.append(unnumbered)
                continue
        close_run()
        if line.number is not None:
            run.append(line)
    close_run()
    return listings
