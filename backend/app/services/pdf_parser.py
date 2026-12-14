"""Supervise an isolated worker without giving it paths, application state or secrets."""

import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event
from time import monotonic

from anyio import CancelScope

from app.core.exceptions import DocumentFailure

if sys.platform == "linux":
    from app.services.pdf_worker import EXIT_ERRORS


class PDFParser:
    def __init__(self, settings):
        self.timeout = settings.pdf_parser_timeout_seconds
        self.memory = settings.pdf_parser_memory_mib * 1024**2
        self.cpu = settings.pdf_parser_cpu_seconds
        self.max_input = settings.max_file_size_mb * 1024**2
        self.max_output = settings.pdf_parser_max_output_bytes
        self.max_pages = settings.pdf_parser_max_pages
        self.max_page_characters = settings.pdf_parser_max_page_characters
        self.max_total_characters = settings.pdf_parser_max_total_characters

    def _command(self, text_limit=None):
        worker = Path(__file__).with_name("pdf_worker.py").resolve()
        limits = (os.getpid(), self.max_input, self.max_output, self.memory, self.cpu, self.max_pages,
                  self.max_page_characters, self.max_total_characters if text_limit is None else text_limit)
        return [sys.executable, "-IB", str(worker), *map(str, limits)]

    def _decode(self, output, text_limit):
        data = output.read(self.max_output + 1)
        if len(data) > self.max_output:
            raise DocumentFailure("pdf_parser_limit")
        try:
            count, pages = json.loads(data)
            if type(count) is not int or not 0 <= count <= self.max_pages or not isinstance(pages, list):
                raise ValueError
            last = -1
            characters = 0
            for page, text in pages:
                if type(page) is not int or not last < page < count or not isinstance(text, str) or not text.strip():
                    raise ValueError
                last = page
                characters += len(text)
                if len(text) > self.max_page_characters or characters > text_limit:
                    raise ValueError
        except (ValueError, TypeError, RecursionError):
            raise DocumentFailure("pdf_parser_unavailable") from None
        return pages, count

    def extract(self, open_source, stop=None, *, text_limit=None):
        """Blocking supervisor. Call off the event loop for requests."""
        if sys.platform != "linux" or not hasattr(os, "memfd_create"):
            raise DocumentFailure("pdf_parser_unavailable")
        deadline = monotonic() + self.timeout
        text_limit = self.max_total_characters if text_limit is None else min(text_limit, self.max_total_characters)
        try:
            with open_source() as source:
                fd = os.memfd_create("docmind-pdf-output", os.MFD_CLOEXEC)
                with os.fdopen(fd, "rb") as output:
                    if stop is not None and stop.is_set():
                        raise DocumentFailure("pdf_parser_cancelled")
                    with subprocess.Popen(
                        self._command(text_limit), stdin=source, stdout=output, stderr=subprocess.DEVNULL,
                        env={}, cwd="/", close_fds=True,
                    ) as worker:
                        try:
                            while True:
                                if stop is not None and stop.is_set():
                                    raise DocumentFailure("pdf_parser_cancelled")
                                remaining = deadline - monotonic()
                                if remaining <= 0:
                                    raise DocumentFailure("pdf_parser_timeout")
                                try:
                                    code = worker.wait(timeout=min(remaining, 0.05))
                                    break
                                except subprocess.TimeoutExpired:
                                    continue
                        finally:
                            if worker.poll() is None:
                                worker.kill()
                                worker.wait()
                    if code in {-signal.SIGXCPU, -signal.SIGXFSZ}:
                        raise DocumentFailure("pdf_parser_limit")
                    if code:
                        raise DocumentFailure(EXIT_ERRORS.get(code, "pdf_parser_unavailable"))
                    if monotonic() >= deadline:
                        raise DocumentFailure("pdf_parser_timeout")
                    output.seek(0)
                    return self._decode(output, text_limit)
        except FileNotFoundError:
            raise DocumentFailure("missing_pdf") from None
        except OSError:
            raise DocumentFailure("pdf_parser_unavailable") from None

    async def extract_async(self, open_source, cancelled, disconnect=None, *, text_limit=None):
        """Join the supervisor before giving up the caller's storage and index claims."""
        stop = Event()
        work = asyncio.create_task(asyncio.to_thread(self.extract, open_source, stop, text_limit=text_limit))
        listeners = [asyncio.create_task(cancelled.wait())]
        if disconnect is not None:
            listeners.append(asyncio.create_task(disconnect()))
        try:
            done, _ = await asyncio.wait([work, *listeners], return_when=asyncio.FIRST_COMPLETED)
            for listener in listeners:
                if listener in done:
                    listener.result()  # Preserve request admission errors from receive().
                    raise DocumentFailure("pdf_parser_cancelled")
            return work.result()
        finally:
            stop.set()
            for listener in listeners:
                listener.cancel()
            # Shield an AnyIO cancel scope and avoid propagating caller
            # cancellation down to the task that owns the worker.
            with CancelScope(shield=True):
                joined = asyncio.gather(work, *listeners, return_exceptions=True)
                interrupted = None
                while not joined.done():
                    try:
                        await asyncio.shield(joined)
                    except asyncio.CancelledError as exc:
                        if interrupted is None:
                            interrupted = exc
                if interrupted is not None:
                    raise interrupted
