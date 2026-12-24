import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pypdfium2 as pdfium

from frompdf import page_workers
from frompdf.page_workers import PageWorkers

PAGE_WIDTHS = [100, 200, 300, 400, 500, 600, 700]


def write_pdf(path: Path) -> None:
    pdf = pdfium.PdfDocument.new()
    for width in PAGE_WIDTHS:
        pdf.new_page(width, 100).close()
    pdf.save(path)
    pdf.close()


def page_width(pdf: pdfium.PdfDocument, page_no: int) -> int:
    page = pdf[page_no]
    try:
        return round(page.get_width())
    finally:
        page.close()


class PageWorkerTests(unittest.TestCase):
    def widths(self, max_workers: int | None) -> tuple[list[int], bool]:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'pages.pdf'
            write_pdf(path)
            with PageWorkers(path, max_workers) as workers:
                return list(workers.imap(page_width, range(workers.page_count))), bool(
                    workers.executor
                )

    def test_works_on_pages_in_the_calling_process(self) -> None:
        self.assertEqual(self.widths(1), (PAGE_WIDTHS, False))

    def test_yields_the_results_of_workers_in_order(self) -> None:
        # Two workers with two pages queued each take in seven pages in turns.
        with (
            mock.patch.object(page_workers, 'MIN_PARALLEL_PAGES', 2),
            mock.patch.object(page_workers, 'MIN_SPAWNED_PARALLEL_PAGES', 2),
        ):
            self.assertEqual(self.widths(2), (PAGE_WIDTHS, True))


if __name__ == '__main__':
    unittest.main()
