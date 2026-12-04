"""Recognize tables of contents whose page references are set in a column of their own."""

import re
from itertools import groupby

from frompdf.line_features import same_physical_line
from frompdf.models import Line
from frompdf.page_context import near

# A page reference ending an entry: a page number or range of pages, in
# Arabic or lower-case Roman numerals, as "9 - 14" in cc-style-guide.
PAGE_REFERENCE_PATTERN = re.compile(r'(?<!\S)(?:\d+|[ivxlc]+)(?:\s*[-–]\s*(?:\d+|[ivxlc]+))?\s*$')

# A page reference is set apart from the text of its entry by at least this
# many ems, as by a tab, unlike a number ending a line of prose.
MIN_REFERENCE_GAP_EM = 3.0

# The text of an entry before its page reference has at least this many
# letters, unlike a row of numbers in a table.
MIN_ENTRY_LETTERS = 3

# A table of contents has at least this many entries with page references
# starting or ending at a shared position, so that they form a column.
MIN_CONTENTS_ENTRIES = 3


def page_reference_start(line_obj: Line) -> float | None:
    """Return where the page reference ending an entry starts, if it is set apart.

    The entry must have words before its reference.
    """
    match = PAGE_REFERENCE_PATTERN.search(line_obj.text)
    if (
        match is None
        or line_obj.font_size is None
        or sum(character.isalpha() for character in line_obj.text[: match.start()])
        < MIN_ENTRY_LETTERS
    ):
        return None
    words = line_obj.words
    for index, word in enumerate(words):
        if word.start == match.start():
            if index == 0:
                return None
            gap = word.x1 - words[index - 1].x2
            return word.x1 if gap >= line_obj.font_size * MIN_REFERENCE_GAP_EM else None
    return None


def reference_column(entries: list[Line], starts: dict[int, float]) -> float | None:
    """Return the left edge of the page references of entries, if they form a column.

    The references must share their left or their right edge, as page numbers
    of differing widths are aligned at one of them.
    """
    font_size = max(entry.font_size or 0.0 for entry in entries)
    lefts = [starts[id(entry)] for entry in entries]
    rights = [entry.x2 for entry in entries]
    if all(near(left, lefts[0], font_size) for left in lefts) or all(
        right is not None and near(right, rights[0] or 0.0, font_size) for right in rights
    ):
        return min(lefts)
    return None


def page_contents_lines(page_lines: list[Line]) -> list[Line]:
    """Return the lines of a table of contents on a page, if there is one.

    It starts with the first entry with a page reference and ends with the
    last one, as long as all lines in between end before the column of the
    references. After the last reference, it continues over lines that start
    where lines of the table do and also end before that column, such as the
    entries of sections whose chapters alone show their pages.
    """
    starts = {
        id(line_obj): start
        for line_obj in page_lines
        if (start := page_reference_start(line_obj)) is not None
    }
    entries = [line_obj for line_obj in page_lines if id(line_obj) in starts]
    if len(entries) < MIN_CONTENTS_ENTRIES:
        return []
    column = reference_column(entries, starts)
    if column is None:
        return []
    first = page_lines.index(entries[0])
    last = page_lines.index(entries[-1])
    contents = page_lines[first : last + 1]
    if any(
        id(line_obj) not in starts and (line_obj.x2 is None or line_obj.x2 >= column)
        for line_obj in contents
    ):
        return []
    font_size = max(entry.font_size or 0.0 for entry in entries)
    lefts = {line_obj.x1 for line_obj in contents if line_obj.x1 is not None}
    for line_obj in page_lines[last + 1 :]:
        if (
            line_obj.x1 is None
            or line_obj.x2 is None
            or line_obj.x2 >= column
            or not any(near(line_obj.x1, left, font_size) for left in lefts)
        ):
            break
        contents.append(line_obj)
    return contents


def find_contents_lines(line_list: list[Line]) -> dict[int, int]:
    """Map the IDs of lines of tables of contents to the ID of their table's first line."""
    contents_of_line: dict[int, int] = {}
    for _, page_lines in groupby(line_list, key=lambda line_obj: line_obj.page_no):
        contents = page_contents_lines(list(page_lines))
        contents_of_line.update((id(line_obj), id(contents[0])) for line_obj in contents)
    return contents_of_line


def contents_break_ids(line_list: list[Line]) -> set[int]:
    """Return the IDs of lines of a table of contents followed by a line break.

    Each entry starts a new line, unlike pieces of one visual line.
    """
    return {
        id(left)
        for left, right in zip(line_list, line_list[1:], strict=False)
        if not same_physical_line(left, right)
    }
