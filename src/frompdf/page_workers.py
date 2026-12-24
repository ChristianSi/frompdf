"""Work on the pages of a PDF in parallel, in worker processes.

pdfium must not be called from several threads at once, so pages are worked
on in processes, each of which opens the document itself. Work is sent to
them by module-level functions, which they import by name, and its results
are copied back. Shorter documents are worked on in the calling process, as
starting the workers would take longer than their pages.
"""

import multiprocessing
import os
import sys
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ProcessPoolExecutor
from functools import partial
from multiprocessing.context import BaseContext
from pathlib import Path
from types import TracebackType
from typing import Self, TypeVar

import pypdfium2 as pdfium

# Documents with fewer pages than the first number are worked on in the
# calling process, or than the second where workers are started as new
# interpreters, which takes a few tenths of a second.
MIN_PARALLEL_PAGES = 2
MIN_SPAWNED_PARALLEL_PAGES = 16
# At most this many worker processes are started. More hardly help, as the
# calling process takes in the results of all of them.
MAX_WORKERS = 16
# Each worker has up to this many pages queued, so that it need not wait for
# the next one, while results not yet taken do not pile up.
QUEUED_PAGES_PER_WORKER = 2

Item = TypeVar('Item')
Result = TypeVar('Result')

# The document opened by a worker process.
worker_pdf: pdfium.PdfDocument | None = None


def open_worker_pdf(input_path: str) -> None:
    """Open the document for the worker process that this runs in."""
    global worker_pdf
    worker_pdf = pdfium.PdfDocument(input_path)


def call_with_worker_pdf(func: Callable[[pdfium.PdfDocument, Item], Result], item: Item) -> Result:
    """Return what a function gives for the document of the worker process and an item."""
    assert worker_pdf is not None
    return func(worker_pdf, item)


def available_cpus() -> int:
    """Return how many CPUs the calling process may run on."""
    if sys.version_info >= (3, 13):
        return os.process_cpu_count() or 1
    if hasattr(os, 'sched_getaffinity'):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def start_context() -> BaseContext:
    """Return how worker processes are started.

    On Linux, they are forked from the calling process, which has imported
    the modules they need already. Its executor starts them all at once,
    before it starts threads of its own; the threads of OpenBLAS, which
    NumPy loads, are prepared for forks. Elsewhere, forking is unsafe, and they
    are started as new interpreters, which import the main module of the
    program again, so it must guard its entry point by
    `if __name__ == '__main__'`.
    """
    return multiprocessing.get_context('fork' if sys.platform == 'linux' else 'spawn')


class PageWorkers:
    """Worker processes that each have a PDF open, or the calling process alone.

    pdf is the document as opened by the calling process. Without
    max_workers, as many workers are used as the CPUs and the length of the
    document allow.
    """

    def __init__(self, input_path: Path, max_workers: int | None = None) -> None:
        self.pdf = pdfium.PdfDocument(input_path)
        self.page_count = len(self.pdf)
        workers = min(
            available_cpus() if max_workers is None else max_workers,
            MAX_WORKERS,
            self.page_count,
        )
        self.queue_length = workers * QUEUED_PAGES_PER_WORKER
        self.executor: ProcessPoolExecutor | None = None
        context = start_context()
        min_pages = (
            MIN_PARALLEL_PAGES
            if context.get_start_method() == 'fork'
            else MIN_SPAWNED_PARALLEL_PAGES
        )
        if workers > 1 and self.page_count >= min_pages:
            self.executor = ProcessPoolExecutor(
                workers,
                mp_context=context,
                initializer=open_worker_pdf,
                initargs=(str(input_path),),
            )

    def imap(
        self, func: Callable[[pdfium.PdfDocument, Item], Result], items: Iterable[Item]
    ) -> Iterator[Result]:
        """Yield what a function gives for the document and each item, in order.

        The function must be defined at the top level of a module. In
        workers, it gets copies of the items, so changes it makes to them
        only reach the caller through its results.
        """
        if self.executor is None:
            for item in items:
                yield func(self.pdf, item)
            return
        call = partial(call_with_worker_pdf, func)
        pending: deque[Future[Result]] = deque()
        for item in items:
            pending.append(self.executor.submit(call, item))
            if len(pending) >= self.queue_length:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()

    def close(self) -> None:
        """Stop the workers and close the document."""
        if self.executor is not None:
            self.executor.shutdown(cancel_futures=True)
            self.executor = None
        self.pdf.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
