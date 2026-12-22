import ctypes
import tempfile
import unittest
from pathlib import Path
from typing import cast

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from frompdf.page_records import Page, Span
from frompdf.pdf_chars import span_font
from frompdf.text_extraction import extract_pages


def add_text(
    pdf: pdfium.PdfDocument,
    page: pdfium.PdfPage,
    text: str,
    scale: float,
    x: float,
    font_size: float = 1.0,
) -> None:
    """Add text set at a font size, by default 1, scaled by its matrix, at a position."""
    font = pdfium_c.FPDFText_LoadStandardFont(pdf.raw, b'Helvetica')
    text_object = pdfium_c.FPDFPageObj_CreateTextObj(pdf.raw, font, font_size)
    encoded = ctypes.create_string_buffer(text.encode('utf-16-le') + b'\0\0')
    pdfium_c.FPDFText_SetText(
        text_object, ctypes.cast(encoded, ctypes.POINTER(pdfium_c.FPDF_WCHAR))
    )
    pdfium_c.FPDFPageObj_Transform(text_object, scale, 0, 0, scale, x, 100)
    pdfium_c.FPDFPage_InsertObject(page.raw, text_object)


def write_pdf(path: Path) -> None:
    """Write a PDF of one page with text at font size 1, scaled to 12 and 30 points."""
    pdf = pdfium.PdfDocument.new()
    page = pdf.new_page(400, 200)
    add_text(pdf, page, 'Chapter', 12.0, 20)
    add_text(pdf, page, '10', 30.0, 80)
    pdfium_c.FPDFPage_GenerateContent(page.raw)
    pdf.save(path)
    pdf.close()


def write_scaled_down_pdf(path: Path) -> None:
    """Write a PDF of one page with text set at size 60 scaled to 9 points, and at 12 points."""
    pdf = pdfium.PdfDocument.new()
    page = pdf.new_page(400, 200)
    add_text(pdf, page, 'scanned', 0.15, 20, font_size=60.0)
    add_text(pdf, page, 'plain', 1.0, 200, font_size=12.0)
    pdfium_c.FPDFPage_GenerateContent(page.raw)
    pdf.save(path)
    pdf.close()


def spans(page_list: list[Page]) -> list[dict]:
    return [
        span
        for page in page_list
        for block in page['blocks']
        for line in block['lines']
        for span in line['spans']
        if span['text'].strip()
    ]


class DrawnFontSizeTests(unittest.TestCase):
    def test_sizes_scaled_by_the_text_matrix_are_drawn_sizes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / 'scaled.pdf'
            write_pdf(path)
            page_list = extract_pages(path)

        sizes = {span['text'].strip(): span['font']['size'] for span in spans(page_list)}
        self.assertAlmostEqual(sizes['Chapter'], 12.0, places=1)
        self.assertAlmostEqual(sizes['10'], 30.0, places=1)
        char_sizes = {char['font']['size'] for span in spans(page_list) for char in span['chars']}
        self.assertEqual({round(size) for size in char_sizes}, {12, 30})

    def test_sizes_scaled_down_by_the_text_matrix_are_drawn_sizes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / 'scaled-down.pdf'
            write_scaled_down_pdf(path)
            page_list = extract_pages(path)

        sizes = {span['text'].strip(): span['font']['size'] for span in spans(page_list)}
        self.assertAlmostEqual(sizes['scanned'], 9.0, places=1)
        # Text that its matrix does not scale keeps its size.
        self.assertAlmostEqual(sizes['plain'], 12.0, places=1)


class SpanFontTests(unittest.TestCase):
    def span(self, sizes: list[tuple[str, float]]) -> Span:
        font = {'name': 'Helvetica', 'size': 1.0}
        chars = [
            {'char': char, 'font': {**font, 'size': size}, 'bbox': [0, 0, 1, 1], 'rotation': 0}
            for char, size in sizes
        ]
        return cast(Span, {'text': '', 'font': font, 'chars': chars, 'bbox': [], 'rotation': 0})

    def test_span_takes_the_largest_size_of_its_visible_characters(self) -> None:
        span = self.span([('C', 11.0), (' ', 40.0), ('1', 30.0), ('0', 30.0)])

        self.assertEqual(span_font(span), {'name': 'Helvetica', 'size': 30.0})

    def test_span_without_visible_characters_keeps_its_font(self) -> None:
        span = self.span([(' ', 11.0)])

        self.assertIs(span_font(span), span['font'])


if __name__ == '__main__':
    unittest.main()
