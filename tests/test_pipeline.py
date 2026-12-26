import unittest

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from frompdf.pipeline import PageContent, read_page_content
from frompdf.rules import Rule


def read_ruled_page(rotation: int) -> PageContent:
    """Read a page of 200 by 300 points, turned by an angle, with a rule 100 points from its top."""
    pdf = pdfium.PdfDocument.new()
    try:
        page = pdf.new_page(200, 300)
        rule = pdfium_c.FPDFPageObj_CreateNewPath(20, 200)
        pdfium_c.FPDFPath_LineTo(rule, 180, 200)
        pdfium_c.FPDFPath_SetDrawMode(rule, pdfium_c.FPDF_FILLMODE_NONE, True)
        pdfium_c.FPDFPage_InsertObject(page.raw, rule)
        pdfium_c.FPDFPage_GenerateContent(page.raw)
        page.set_rotation(rotation)
        page.close()
        return read_page_content(pdf, 0)
    finally:
        pdf.close()


class ReadPageContentTests(unittest.TestCase):
    def test_reads_rules_and_drawings_along_with_the_text(self) -> None:
        content = read_ruled_page(0)

        self.assertEqual(content.page['blocks'], [])
        self.assertEqual(content.links, [])
        self.assertEqual(content.rules, [Rule(True, 100.0, 20.0, 180.0)])
        self.assertEqual([drawing.kind for drawing in content.drawings], ['path'])

    def test_rotated_pages_have_no_rules_or_drawings(self) -> None:
        content = read_ruled_page(90)

        self.assertEqual(content.page['rotation'], 90)
        self.assertEqual((content.links, content.rules, content.drawings), ([], [], []))


if __name__ == '__main__':
    unittest.main()
