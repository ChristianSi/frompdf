from pathlib import Path
from typing import NamedTuple

import pypdfium2 as pdfium

from frompdf.advent_fonts import decode_advent_math_glyphs
from frompdf.blocks import lines_to_markdown_blocks
from frompdf.captions import find_table_captions
from frompdf.detached_scripts import (
    attach_stacked_scripts,
    attach_stray_scripts,
    merge_split_denominators,
)
from frompdf.figures import find_figures
from frompdf.glyph_repairs import (
    collapse_delimiter_pieces,
    decode_double_struck_letters,
    decode_math_extension_glyphs,
    normalize_detached_diacritics,
    plain_math_italic_letters,
    remove_icon_glyphs,
)
from frompdf.glyph_weight import find_heavy_fonts
from frompdf.images import write_images
from frompdf.line_typography import drop_dominant_emphasis
from frompdf.lines import iter_lines
from frompdf.links import LinkArea, extract_links
from frompdf.models import Block, Line
from frompdf.ocr_models import OcrLayout, OcrLine
from frompdf.ocr_text import fit_text_layers, measure_text_layer
from frompdf.output import (
    build_csv_output_path,
    build_pagenos_output_path,
    dump_csv,
    dump_page_numbers,
)
from frompdf.page_edges import (
    build_page_number_map,
    complete_page_numbers,
    remove_headers_and_footers,
)
from frompdf.page_records import Page
from frompdf.page_workers import PageWorkers
from frompdf.reading_order import order_lines_for_reading
from frompdf.regrouping import regroup_pages
from frompdf.rules import Drawing, Rule, extract_drawings, extract_rules
from frompdf.tables import find_tables
from frompdf.text_extraction import read_page
from frompdf.word_spaces import drop_spaces_after_scripts, insert_missing_word_spaces


class PageContent(NamedTuple):
    """What is read from a page of a PDF: its text, links, rules, and drawings.

    measured is what measure_text_layer gives for the OCR text layer.
    Rotated pages have no links, rules, and drawings.
    """

    page: Page
    measured: tuple[list[OcrLine], OcrLayout]
    links: list[LinkArea]
    rules: list[Rule]
    drawings: list[Drawing]


class PageLinesTask(NamedTuple):
    """A page whose lines are to be built, with what is needed to do so.

    page_no starts at 1. has_text_layer tells whether the page is a scan with
    an OCR text layer, heavy_fonts are the fonts recognized as bold by their
    glyphs.
    """

    page: Page
    page_no: int
    has_text_layer: bool
    heavy_fonts: frozenset[str]
    links: list[LinkArea]


def read_page_content(pdf: pdfium.PdfDocument, page_index: int) -> PageContent:
    """Read a page, with its text regrouped and its OCR text layer measured."""
    page = read_page(pdf, page_index)
    regroup_pages([page])
    plain_math_italic_letters([page])
    measured = measure_text_layer(pdf, page, page_index)
    if page['rotation']:
        return PageContent(page, measured, [], [], [])
    pdf_page = pdf[page_index]
    try:
        return PageContent(
            page,
            measured,
            extract_links(pdf, pdf_page),
            extract_rules(pdf_page),
            extract_drawings(pdf, pdf_page),
        )
    finally:
        pdf_page.close()


def build_page_lines(_pdf: pdfium.PdfDocument, task: PageLinesTask) -> list[Line]:
    """Return the line records of a page, after repairing its glyphs in place."""
    pages = [task.page]
    normalize_detached_diacritics(pages)
    skipped_pages = {1} if task.has_text_layer else set()
    insert_missing_word_spaces(pages, skipped_pages)
    drop_spaces_after_scripts(pages, skipped_pages)
    remove_icon_glyphs(pages)
    decode_math_extension_glyphs(pages)
    collapse_delimiter_pieces(pages)
    decode_double_struck_letters(pages)
    attach_stray_scripts(pages)
    attach_stacked_scripts(pages)
    merge_split_denominators(pages)
    return iter_lines(
        pages, task.heavy_fonts, {task.page_no: task.links}, first_page_no=task.page_no
    )


def extract_markdown(
    input_file_name: str | Path,
    dump_lines: bool = False,
    dump_pagenos: bool = False,
    notes_title: str = 'Notes',
    image_dir: Path | None = None,
) -> list[Block]:
    """Extract Markdown blocks from a PDF.

    The pictures of the document are written as images into image_dir and
    referenced from the blocks. Without it, they are left out, like the text
    shown by them.
    """
    input_path = Path(input_file_name)
    # The same workers read the pages, build their lines, and render the pictures.
    with PageWorkers(input_path) as workers:
        contents = list(workers.imap(read_page_content, range(workers.page_count)))
        page_list = [content.page for content in contents]
        ocr_layout = fit_text_layers(workers, page_list, [content.measured for content in contents])
        decode_advent_math_glyphs(page_list, input_path)
        heavy_fonts = find_heavy_fonts(input_path, page_list)
        # From here on, only the sizes of the pages are used, as workers
        # change copies of them.
        tasks = (
            PageLinesTask(
                content.page, page_no, page_no in ocr_layout.pages, heavy_fonts, content.links
            )
            for page_no, content in enumerate(contents, start=1)
        )
        line_list = [
            line for page_lines in workers.imap(build_page_lines, tasks) for line in page_lines
        ]
        drop_dominant_emphasis(line_list)

        if dump_lines:
            dump_csv(line_list, build_csv_output_path(input_path))

        # pdftext can report whitespace-only lines, which would otherwise end up as
        # empty blocks or trailing empty lines within blocks.
        line_list = [line_obj for line_obj in line_list if line_obj.text]
        filtered_lines, detected_page_number_list = remove_headers_and_footers(line_list, page_list)
        filtered_lines = order_lines_for_reading(filtered_lines)
        page_number_list = complete_page_numbers(len(page_list), detected_page_number_list)

        if dump_pagenos:
            dump_page_numbers(page_number_list, build_pagenos_output_path(input_path))

        page_number_map = build_page_number_map(len(page_list), page_number_list)
        # Rotated pages are left out, as neither rules nor drawings are read there.
        upright = {
            page_no: content
            for page_no, content in enumerate(contents, start=1)
            if not content.page['rotation']
        }
        tables = find_tables(
            filtered_lines, {page_no: content.rules for page_no, content in upright.items()}
        )
        page_sizes = {
            page_no: (page['bbox'][2] - page['bbox'][0], page['bbox'][3] - page['bbox'][1])
            for page_no, page in enumerate(page_list, start=1)
        }
        figures = find_figures(
            filtered_lines,
            {page_no: content.drawings for page_no, content in upright.items()},
            tables,
            page_sizes,
        )
        find_table_captions(
            filtered_lines,
            tables,
            {id(line) for figure in figures for line in [*figure.lines, *figure.caption_lines]},
        )
        if image_dir is not None:
            write_images(workers, figures, image_dir)
    return lines_to_markdown_blocks(
        filtered_lines, page_number_map, notes_title, tables, figures, ocr_layout
    )
