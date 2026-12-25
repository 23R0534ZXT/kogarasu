"""The text layer of a PDF, when there is one: no OCR, and nothing invented.

A PDF in a seizure is often the readable form of the evidence: a signed contract, an
exported mail, a scanned invoice with a text layer left by the scanner. Reading that
layer costs one optional dependency and saves the examiner from opening a second tool.

What this module refuses to do matters as much: a page with no text layer is reported
as a scan, not turned into empty rows, and when the dependency is absent the reader
says so instead of failing halfway through a file.
"""

import csv
from pathlib import Path

from fireblade.core.encodings import filesystem_display

HEADERS = ("Source", "Page", "Horodatage", "Texte", "Lien")

# A document is read page by page; the cap keeps a 4000-page bundle from becoming a
# timeline nobody asked for. Lines are capped like every other reader.
LIMIT_PAGES = 2000
LIMIT_LINES = 200000


def backend():
    """The reader class when pypdf is installed, None otherwise."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    return PdfReader


def available():
    return backend() is not None


def rows(path, limit_pages=LIMIT_PAGES, limit_lines=LIMIT_LINES):
    """One row per text line, with the page it came from, and what the file gave."""
    reader_class = backend()
    if reader_class is None:
        return [], dict(kind="pdf", status="missing", pages=0, text_pages=0, warnings=[])
    path = Path(path)
    try:
        with path.open("rb") as stream:
            return _stream_rows(
                stream, reader_class, filesystem_display(path), limit_pages, limit_lines
            )
    except OSError as error:
        return [], dict(
            kind="pdf", status="unreadable", pages=0, text_pages=0, warnings=[str(error)]
        )


def _stream_rows(stream, reader_class, source, limit_pages, limit_lines):
    from fireblade.core.textreader import stamp_of

    try:
        document = reader_class(stream)
        if getattr(document, "is_encrypted", False):
            # Reading it would need a password: say so instead of returning a scan.
            return [], dict(kind="pdf", status="encrypted", pages=0, text_pages=0, warnings=[])
        pages = len(document.pages)
    except Exception as error:  # truncated, empty or not a PDF at all
        return [], dict(
            kind="pdf", status="unreadable", pages=0, text_pages=0, warnings=[str(error)]
        )
    produced, text_pages, warnings = [], 0, []
    if not pages:
        return [], dict(kind="pdf", status="empty", pages=0, text_pages=0, warnings=[])
    read = 0
    failed = 0
    if pages > limit_pages:
        warnings.append(f"Only the first {limit_pages} of {pages} PDF pages were read")
    from fireblade.core.errors import OperationCancelled, job_cancelled

    for number in range(1, min(pages, limit_pages) + 1):
        if job_cancelled():
            raise OperationCancelled()
        read += 1
        try:
            text = document.pages[number - 1].extract_text() or ""
        except OperationCancelled:
            raise
        except Exception as error:  # a damaged page must not lose the readable ones
            warnings.append("Page %d : %s" % (number, error))
            failed += 1
            continue
        if job_cancelled():
            raise OperationCancelled()
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if lines:
            text_pages += 1
        for line in lines:
            if len(produced) >= limit_lines:
                warnings.append("Texte arrêté à %d lignes" % limit_lines)
                return produced, dict(
                    kind="pdf",
                    status="partial",
                    pages=pages,
                    pages_read=read,
                    text_pages=text_pages,
                    warnings=warnings,
                )
            produced.append((source, number, stamp_of(line), line, ""))
    if warnings and produced:
        status = "partial"
    elif failed >= read and failed:
        status = "unreadable"
    elif warnings:
        status = "partial"
    elif text_pages:
        status = "ok"
    else:
        status = "scanned"
    return produced, dict(
        kind="pdf",
        status=status,
        pages=pages,
        pages_read=read,
        text_pages=text_pages,
        warnings=warnings,
    )


def write_csv(path, target, limit_pages=LIMIT_PAGES):
    """Write the reader's rows to a CSV the importer accepts, and report what it saw."""
    produced, info = rows(path, limit_pages)
    target = Path(target)
    with target.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(HEADERS)
        writer.writerows(produced)
    return dict(rows=len(produced), csv=str(target), **info)
