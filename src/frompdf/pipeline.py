from pathlib import Path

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
from frompdf.links import extract_links
from frompdf.models import Block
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
from frompdf.rules import extract_drawings, extract_rules
from frompdf.tables import find_tables
from frompdf.text_extraction import read_page
from frompdf.word_spaces import insert_missing_word_spaces


def read_page_text(
    pdf: pdfium.PdfDocument, page_no: int
) -> tuple[Page, tuple[list[OcrLine], OcrLayout]]:
    """Return the text of a page, regrouped, and its OCR text layer measured.

    See measure_text_layer for the measurement.
    """
    page = read_page(pdf, page_no)
    regroup_pages([page])
    plain_math_italic_letters([page])
    return page, measure_text_layer(pdf, page, page_no)


def read_pages(workers: PageWorkers) -> tuple[list[Page], OcrLayout]:
    """Return the text of all pages of a PDF, with OCR text layers fitted to their scans.

    The pages are read in parallel, see PageWorkers. Return which pages are
    scans with text layers, and the rules printed on them, too.
    """
    read = list(workers.imap(read_page_text, range(workers.page_count)))
    page_list = [page for page, _ in read]
    return page_list, fit_text_layers(workers, page_list, [measured for _, measured in read])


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
    # The workers reading the pages are kept to render the pictures.
    with PageWorkers(input_path) as workers:
        page_list, ocr_layout = read_pages(workers)
        decode_advent_math_glyphs(page_list, input_path)
        normalize_detached_diacritics(page_list)
        insert_missing_word_spaces(page_list, ocr_layout.pages)
        remove_icon_glyphs(page_list)
        decode_math_extension_glyphs(page_list)
        collapse_delimiter_pieces(page_list)
        decode_double_struck_letters(page_list)
        attach_stray_scripts(page_list)
        attach_stacked_scripts(page_list)
        merge_split_denominators(page_list)
        line_list = iter_lines(
            page_list, find_heavy_fonts(input_path, page_list), extract_links(input_path, page_list)
        )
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
        tables = find_tables(filtered_lines, extract_rules(input_path, page_list))
        page_sizes = {
            page_no: (page['bbox'][2] - page['bbox'][0], page['bbox'][3] - page['bbox'][1])
            for page_no, page in enumerate(page_list, start=1)
        }
        figures = find_figures(
            filtered_lines, extract_drawings(input_path, page_list), tables, page_sizes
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
