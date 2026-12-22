import ctypes
import tempfile
import unittest
from pathlib import Path
from typing import cast

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from frompdf.font_sizes import fits_better, plausible_size, restore_font_sizes
from frompdf.page_records import Char as PdfTextChar
from frompdf.page_records import Page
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


class RestoreFontSizesTests(unittest.TestCase):
    def test_sizes_scaled_by_the_text_matrix_are_restored(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / 'scaled.pdf'
            write_pdf(path)
            page_list = extract_pages(path)
            # pdftext reports the font size of the text objects only.
            self.assertTrue(all(span['font']['size'] <= 1.0 for span in spans(page_list)))

            restore_font_sizes(path, page_list)

        sizes = {span['text'].strip(): span['font']['size'] for span in spans(page_list)}
        self.assertAlmostEqual(sizes['Chapter'], 12.0, places=1)
        self.assertAlmostEqual(sizes['10'], 30.0, places=1)
        char_sizes = {char['font']['size'] for span in spans(page_list) for char in span['chars']}
        self.assertEqual({round(size) for size in char_sizes}, {12, 30})

    def test_real_sizes_scaled_by_the_text_matrix_are_restored(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / 'scaled-down.pdf'
            write_scaled_down_pdf(path)
            page_list = extract_pages(path)
            sizes = {span['text'].strip(): span['font']['size'] for span in spans(page_list)}
            self.assertAlmostEqual(sizes['scanned'], 60.0, places=1)

            restore_font_sizes(path, page_list)

        sizes = {span['text'].strip(): span['font']['size'] for span in spans(page_list)}
        self.assertAlmostEqual(sizes['scanned'], 9.0, places=1)
        # Text that its matrix does not scale keeps its size.
        self.assertAlmostEqual(sizes['plain'], 12.0, places=1)

    def test_real_size_must_fit_the_glyphs_better_than_the_reported_one(self) -> None:
        self.assertTrue(fits_better(10.0, 9.0, 60.0))
        self.assertFalse(fits_better(10.0, 30.0, 12.0))
        # Even a better fit must be plausible.
        self.assertFalse(fits_better(10.0, 30.0, 100.0))

    def test_size_must_fit_the_box_of_its_glyph(self) -> None:
        char = cast(PdfTextChar, {'char': 'a', 'bbox': [0, 0, 5, 12], 'rotation': 0})
        space = cast(PdfTextChar, {'char': ' ', 'bbox': [0, 0, 5, 0], 'rotation': 0})

        self.assertTrue(plausible_size(char, 10.0))
        self.assertFalse(plausible_size(char, 30.0))
        self.assertFalse(plausible_size(char, 5.0))
        self.assertTrue(plausible_size(space, 30.0))


if __name__ == '__main__':
    unittest.main()
