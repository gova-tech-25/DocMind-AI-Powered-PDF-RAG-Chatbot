"""One-shot Linux PDF worker. The only inputs are an open PDF and numeric limits."""

import json
import os
import resource
import signal
import stat
import sys

PAGE_LIMIT = 15
PAGE_TEXT_LIMIT = 16
TOTAL_TEXT_LIMIT = 17
EXIT_ERRORS = {
    10: "empty_pdf",
    11: "invalid_pdf",
    12: "encrypted_pdf",
    13: "pdf_parser_limit",
    14: "pdf_parser_unavailable",
    PAGE_LIMIT: "pdf_page_limit",
    PAGE_TEXT_LIMIT: "pdf_page_text_limit",
    TOTAL_TEXT_LIMIT: "pdf_total_text_limit",
}


class _ExtractionLimit(MemoryError):
    # pypdf propagates MemoryError from nested forms but can swallow other
    # exceptions raised while extracting their content.
    def __init__(self, exit_code):
        self.exit_code = exit_code


class _TextBudget:
    """Count trimmed page text across pypdf's extraction callbacks."""

    def __init__(self, page_limit, remaining):
        self.page_limit = page_limit
        self.remaining = remaining
        self.characters = 0
        self.trailing_space = 0

    def check(self, characters):
        if characters > self.page_limit:
            raise _ExtractionLimit(PAGE_TEXT_LIMIT)
        if characters > self.remaining:
            raise _ExtractionLimit(TOTAL_TEXT_LIMIT)

    def observe(self, text, *_):
        if not self.characters:
            text = text.lstrip()
        meaningful = len(text.rstrip())
        if meaningful:
            self.characters += self.trailing_space + meaningful
            self.trailing_space = 0
            self.check(self.characters)
        self.trailing_space += len(text) - meaningful


def _parse(max_input, max_pages, max_page_characters, max_total_characters):
    from pypdf import PdfReader

    class BoundedReader(PdfReader):
        pages_seen = 0

        def _flatten_leaf_page(self, **kwargs):
            # pypdf 7.3.1 counts actual leaves via this hook. The PDF's
            # declared /Count is untrusted and can differ from the page tree.
            if self.pages_seen >= max_pages:
                raise _ExtractionLimit(PAGE_LIMIT)
            self.pages_seen += 1
            return super()._flatten_leaf_page(**kwargs)

    info = os.fstat(0)
    if not stat.S_ISREG(info.st_mode) or info.st_size > max_input:
        return 13
    with os.fdopen(0, "rb") as source:
        signature = source.read(5)
        if not signature:
            return 10
        if signature != b"%PDF-":
            return 11
        source.seek(0)
        reader = BoundedReader(source)
        if reader.is_encrypted:
            return 12
        count = len(reader.pages)
        if count > max_pages:
            return PAGE_LIMIT
        extracted = []
        characters = 0
        for index, page in enumerate(reader.pages):
            budget = _TextBudget(max_page_characters, max_total_characters - characters)
            text = (page.extract_text(visitor_text=budget.observe) or "").strip()
            budget.check(len(text))
            if text:
                characters += len(text)
                extracted.append([index, text])
    # ASCII JSON preserves all Unicode code units, including lone surrogates.
    json.dump([count, extracted], sys.stdout, separators=(",", ":"))
    sys.stdout.flush()
    return 0


def main(parent, max_input, max_output, memory, cpu, max_pages, max_page_characters, max_total_characters):
    try:
        import ctypes

        # Kill the worker if its spawning Linux thread disappears. The second
        # check covers a parent exit before the death signal was installed.
        libc = ctypes.CDLL(None, use_errno=True)
        pr_set_pdeathsig = 1
        pr_set_no_new_privs = 38
        if (libc.prctl(pr_set_pdeathsig, signal.SIGKILL, 0, 0, 0) or os.getppid() != parent
                or libc.prctl(pr_set_no_new_privs, 1, 0, 0, 0)):
            return 14
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (max_output, max_output))
    except (AttributeError, OSError, ValueError):
        return 14
    try:
        return _parse(max_input, max_pages, max_page_characters, max_total_characters)
    except _ExtractionLimit as exc:
        return exc.exit_code
    except (MemoryError, RecursionError):
        return 13
    except OSError as exc:
        import errno

        return 13 if exc.errno == errno.EFBIG else 14
    except Exception:
        return 11


if __name__ == "__main__":
    # No Python shutdown flush of partial output after a failed parse.
    os._exit(main(*map(int, sys.argv[1:])))
