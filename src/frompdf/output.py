import csv
import re
import unicodedata
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from frompdf.emphasis import caption_emphasis, render_inline, resolve_emphasis
from frompdf.escaping import escape_markdown, is_thematic_break, link_destination, shift_index
from frompdf.footnotes import is_symbol_label, label_rank
from frompdf.models import (
    HARD_LINE_BREAK,
    Block,
    BlockQuote,
    Caption,
    Footnote,
    Heading,
    Image,
    Line,
    Listing,
    ListItem,
    PageNumber,
    Paragraph,
    StrongParagraph,
    Table,
    TableCell,
    TextFragment,
)
from frompdf.scripts import AnnotatedText, join_annotated_texts


def dump_csv(line_list: list[Line], output_path: Path) -> None:
    """Write line records as CSV with a header row."""
    # Word positions would bloat the CSV, which shows line geometry.
    field_names = [name for name in Line.__dataclass_fields__ if name != 'words']
    with output_path.open('w', encoding='utf-8', newline='') as output_file:
        writer = csv.DictWriter(output_file, fieldnames=field_names, extrasaction='ignore')
        writer.writeheader()
        for line_obj in line_list:
            writer.writerow(asdict(line_obj))


def build_csv_output_path(input_path: Path) -> Path:
    """Return the default CSV output path for the line dump."""
    return input_path.with_name(f'{input_path.stem}-lines.csv')


def build_pagenos_output_path(input_path: Path) -> Path:
    """Return the default CSV output path for visible page numbers."""
    return input_path.with_name(f'{input_path.stem}-pagenos.csv')


def build_text_output_path(input_path: Path) -> Path:
    """Return the default Markdown output path."""
    return input_path.with_suffix('.md')


def backup_existing_file(output_path: Path) -> None:
    """Move an existing output file aside before writing."""
    if output_path.exists():
        output_path.replace(output_path.with_name(f'{output_path.name}.bak'))


def dump_page_numbers(page_number_list: list[PageNumber], output_path: Path) -> None:
    """Write raw and visible page numbers as CSV with a header row."""
    with output_path.open('w', encoding='utf-8', newline='') as output_file:
        writer = csv.DictWriter(output_file, fieldnames=['raw', 'visible'])
        writer.writeheader()
        for page_number in page_number_list:
            writer.writerow(
                {
                    'raw': page_number.raw,
                    'visible': page_number.visible if page_number.visible is not None else '?',
                }
            )


def format_page_marker(page_number: PageNumber) -> str:
    """Format a Markdown page marker from raw and visible page numbers."""
    visible_suffix = (
        f'|VISIBLE:{page_number.visible}'
        if page_number.visible is not None and page_number.visible != str(page_number.raw)
        else ''
    )
    return f'[[PAGE:{page_number.raw}{visible_suffix}]]'


def render_fragments(
    block_obj: Block,
    previous_page: PageNumber | None,
    page_markers: bool = False,
    opening: str = '',
) -> str:
    """Render escaped block text, adding page markers where its fragments change pages.

    The opening markup, if any, follows the first page marker, so markers stay
    outside inline markup enclosing the whole block. Emphasis within the block
    is closed before and reopened after later page markers.
    """
    fragments = block_obj.fragments or [
        TextFragment(block_obj.text, block_obj.start_page, ranges=block_obj.ranges)
    ]
    # Escape the whole block at once, as syntax depends on line starts and
    # neighboring characters across fragment boundaries.
    joined = join_annotated_texts(
        AnnotatedText(fragment.separator) + AnnotatedText(fragment.text, fragment.ranges)
        for fragment in fragments
    )
    markers: dict[int, str] = {}
    offset = 0
    for fragment in fragments:
        offset += len(fragment.separator)
        if page_markers and (previous_page is None or fragment.page.raw != previous_page.raw):
            markers[offset] = markers.get(offset, '') + format_page_marker(fragment.page)
        offset += len(fragment.text)
        previous_page = fragment.page
    inserts = dict(markers)
    if opening:
        first = len(fragments[0].separator)
        inserts[first] = inserts.get(first, '') + opening

    if isinstance(block_obj, Caption):
        joined = caption_emphasis(joined)
    heading = isinstance(block_obj, Heading)
    resolved = resolve_emphasis(
        joined,
        markers,
        display=isinstance(block_obj, Heading | StrongParagraph),
        strong=isinstance(block_obj, StrongParagraph),
    )
    escaped, insertions = escape_markdown(
        resolved,
        heading=heading,
        block_line_start=not opening,
        # Opening markup separates the first page marker from the text.
        markers=frozenset(markers.keys() - ({len(fragments[0].separator)} if opening else set())),
    )
    text = render_inline(
        escaped,
        {shift_index(insertions, position): marker for position, marker in inserts.items()},
    )
    # A backslash at the end of a line is CommonMark's portable hard line break.
    return text.replace(HARD_LINE_BREAK, '\\')


# Tables are padded to aligned columns unless that makes their rows longer
# than this. Padding long cells would only bloat the source.
MAX_PADDED_TABLE_WIDTH = 120


def cell_page_markers(
    cell: TableCell, previous_page: PageNumber
) -> tuple[dict[int, str], PageNumber]:
    """Return page markers where a cell's text starts on a new page, and its last page."""
    markers: dict[int, str] = {}
    offset = 0
    for fragment in cell.fragments:
        offset += len(fragment.separator)
        if fragment.page.raw != previous_page.raw:
            markers[offset] = format_page_marker(fragment.page)
        offset += len(fragment.text)
        previous_page = fragment.page
    return markers, previous_page


def render_cell(cell: TableCell, header: bool, markers: dict[int, str] | None = None) -> str:
    """Render the text of a table cell for a pipe table, inserting page markers at given offsets.

    Header cells drop bold, which renderers apply to them anyway, but keep
    italics, as of variables. Parts of the text set apart by rules are
    separated by HTML line breaks, as cells cannot contain line breaks.
    """
    markers = markers or {}
    positions = frozenset(markers)
    ranges = tuple(run for run in cell.ranges if not header or run.kind != 'bold')
    resolved = resolve_emphasis(AnnotatedText(cell.text, ranges), positions)
    escaped, insertions = escape_markdown(resolved, block_line_start=False, markers=positions)
    text = render_inline(
        escaped,
        {shift_index(insertions, position): marker for position, marker in markers.items()},
    )
    # Pipes would separate cells, even within inline markup and page markers.
    return text.replace(HARD_LINE_BREAK, '<br>').replace('|', '\\|')


def spans_split_below(
    table: Table, cell: TableCell, covering: dict[tuple[int, int], TableCell]
) -> bool:
    """Return whether a header row below a cell spanning columns divides them among cells."""
    columns = range(cell.column, cell.column + cell.column_span)
    return any(
        len({id(covering[(row, column)]) for column in columns}) > 1
        for row in range(cell.row + cell.row_span, table.header_rows)
    )


def table_rows(table: Table, marker: str = '', page_markers: bool = False) -> list[list[str]]:
    """Return the rendered cells of a table as a single header row and body rows.

    Header rows are combined into one, joining the labels of each column. The
    label of a header cell spanning columns divided further below applies to
    each of them. Otherwise, a cell spanning rows or columns is rendered in its
    first row and column only. The given page marker starts the first header
    cell. With page_markers, further markers precede body text starting on
    another page, in the order of rows and columns.
    """
    covering = {
        (row, column): cell
        for cell in table.cells
        for row in range(cell.row, cell.row + cell.row_span)
        for column in range(cell.column, cell.column + cell.column_span)
    }
    header: list[str] = []
    for column in range(table.column_count):
        labels: list[str] = []
        for row in range(table.header_rows):
            cell = covering[(row, column)]
            if cell.row != row or (
                cell.column != column and not spans_split_below(table, cell, covering)
            ):
                continue
            label = render_cell(
                cell,
                header=True,
                markers={0: marker} if marker and not labels and not column else None,
            )
            if label:
                labels.append(label)
        if not labels and not column and marker:
            labels.append(marker)
        header.append(' '.join(labels))
    previous_page = table.start_page
    body: list[list[str]] = []
    for row in range(table.header_rows, table.row_count):
        body.append([])
        for column in range(table.column_count):
            cell = covering[(row, column)]
            if cell.row != row or cell.column != column:
                body[-1].append('')
                continue
            markers, previous_page = cell_page_markers(cell, previous_page)
            body[-1].append(
                render_cell(cell, header=False, markers=markers if page_markers else None)
            )
    return [header, *body]


def display_width(text: str) -> int:
    """Return the number of monospace columns text takes up."""
    return sum(
        0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in 'WF' else 1
        for char in text
    )


def render_table(table: Table, marker: str = '', page_markers: bool = False) -> str:
    """Render a table as a pipe table, starting with an optional page marker.

    With page_markers, markers also precede text continuing on other pages.
    """
    rows = table_rows(table, marker, page_markers)
    widths = [
        max(3, *(display_width(row[column]) for row in rows))
        for column in range(table.column_count)
    ]
    padded = sum(widths) + 3 * len(widths) + 1 <= MAX_PADDED_TABLE_WIDTH

    def format_row(cells: list[str]) -> str:
        if padded:
            cells = [
                cell + ' ' * (width - display_width(cell))
                for cell, width in zip(cells, widths, strict=True)
            ]
        return '| ' + ' | '.join(cells) + ' |'

    delimiter = ['-' * width if padded else '---' for width in widths]
    return '\n'.join([format_row(rows[0]), format_row(delimiter), *map(format_row, rows[1:])])


def render_listing(text: str) -> str:
    """Render a listing as a fenced code block, with a fence longer than any in its text."""
    longest = max((len(run) for run in re.findall('`+', text)), default=0)
    fence = '`' * max(3, longest + 1)
    return f'{fence}\n{text}\n{fence}'


def footnote_prefix(label: str) -> str:
    """Return the list marker of a note: its number, or a bullet before its symbol.

    An asterisk is escaped, as it would start a nested list.
    """
    if is_symbol_label(label):
        escaped = label.replace('*', '\\*')
        return f'- {escaped} '
    return f'{label}. '


def list_family(block_obj: Block) -> str | None:
    """Return the marker type of a list block: `-`, or the delimiter of numbered items."""
    if isinstance(block_obj, Footnote):
        return '-' if is_symbol_label(block_obj.label) else '.'
    if isinstance(block_obj, ListItem):
        return block_obj.marker[-1] if block_obj.number is not None else '-'
    return None


def continues_list(previous_block: Block, block_obj: Block) -> bool:
    """Return whether a list item continues the list of the preceding item."""
    if not isinstance(previous_block, ListItem) or not isinstance(block_obj, ListItem):
        return False
    if list_family(previous_block) != list_family(block_obj):
        return False
    previous_number = previous_block.number
    return previous_number is None or block_obj.number == previous_number + 1


def render_image(target: str) -> str:
    """Render a Markdown image without alternative text, referencing a path.

    Paths with whitespace or brackets are enclosed in angle brackets.
    """
    return f'![]({link_destination(target)})'


def block_separator(previous_block: Block, block_obj: Block) -> str:
    """Return the text separating two consecutive blocks."""
    if isinstance(previous_block, BlockQuote) and isinstance(block_obj, BlockQuote):
        return '\n>\n'
    if isinstance(previous_block, Footnote) and isinstance(block_obj, Footnote):
        # Restarted groups may share a Notes section. Separate their
        # lists so Markdown renderers retain the new starting number.
        other_kind = is_symbol_label(block_obj.label) != is_symbol_label(previous_block.label)
        if other_kind or label_rank(block_obj.label) <= label_rank(previous_block.label):
            return '\n\n<!-- -->\n\n'
        return '\n'
    if continues_list(previous_block, block_obj):
        return '\n'
    family = list_family(previous_block)
    if family is not None and family == list_family(block_obj):
        # A blank line alone would continue the list, as a loose one.
        return '\n\n<!-- -->\n\n'
    return '\n\n'


def thematic_break_text(block_obj: Block) -> str | None:
    """Return the text of a paragraph to render as a thematic break, if it reads like one.

    Such paragraphs are ornaments, which stay unescaped so Markdown renders
    them as horizontal rules. A rule cannot carry emphasis, but superscripts,
    as of note signs, are not ornaments.
    """
    if (
        not isinstance(block_obj, Paragraph)
        or isinstance(block_obj, StrongParagraph)
        or len(block_obj.fragments) > 1
        or any(run.is_script for run in block_obj.ranges)
        or not is_thematic_break(block_obj.text)
    ):
        return None
    return block_obj.text.strip(' \t')


def markdown_to_text(
    block_list: list[Block], output_file: TextIO, page_markers: bool = False
) -> None:
    """Write Markdown blocks as readable plain text."""
    previous_page: PageNumber | None = None

    for block_index, block_obj in enumerate(block_list):
        if block_index:
            output_file.write(block_separator(block_list[block_index - 1], block_obj))

        new_page = previous_page is None or block_obj.start_page.raw != previous_page.raw
        marker = format_page_marker(block_obj.start_page) if page_markers and new_page else ''
        if isinstance(block_obj, Table):
            output_file.write(render_table(block_obj, marker, page_markers))
            previous_page = block_obj.end_page
            continue
        if isinstance(block_obj, Image):
            output_file.write(marker + render_image(block_obj.target))
            previous_page = block_obj.end_page
            continue
        if isinstance(block_obj, Listing):
            # A page marker on the same line would turn the fence into inline code.
            listing = render_listing(block_obj.text)
            output_file.write(f'{marker}\n\n{listing}' if marker else listing)
            previous_page = block_obj.end_page
            continue
        thematic_break = thematic_break_text(block_obj)
        if thematic_break is not None:
            # A page marker on the same line would turn the rule into literal text.
            output_file.write(f'{marker}\n\n{thematic_break}' if marker else thematic_break)
            previous_page = block_obj.end_page
            continue
        if isinstance(block_obj, StrongParagraph):
            text = render_fragments(block_obj, previous_page, page_markers, opening='**') + '**'
        else:
            text = render_fragments(block_obj, previous_page, page_markers)
        if isinstance(block_obj, Footnote | ListItem):
            prefix = (
                footnote_prefix(block_obj.label)
                if isinstance(block_obj, Footnote)
                else f'{block_obj.marker} '
            )
            text_lines = text.split('\n')
            output_file.write(
                prefix
                + '\n'.join(
                    text_lines[:1]
                    + [' ' * len(prefix) + line if line else line for line in text_lines[1:]]
                )
            )
        elif isinstance(block_obj, Heading):
            output_file.write(f'{"#" * block_obj.level} {text}')
        elif isinstance(block_obj, BlockQuote):
            output_file.write('\n'.join(f'> {line}' if line else '>' for line in text.split('\n')))
        else:
            output_file.write(text)
        previous_page = block_obj.end_page
    output_file.write('\n')


def dump_text(block_list: list[Block], output_path: Path, page_markers: bool = False) -> None:
    """Write Markdown blocks as readable plain text."""
    backup_existing_file(output_path)
    with output_path.open('w', encoding='utf-8') as output_file:
        markdown_to_text(block_list, output_file, page_markers=page_markers)
