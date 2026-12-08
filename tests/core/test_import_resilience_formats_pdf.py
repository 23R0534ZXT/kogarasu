"""Public PDF reader boundaries with compressed, rotated pages and interrupted extraction."""

import csv
import hashlib
import threading
from io import BytesIO

import pytest
from pdf_sample import build_pdf

from fireblade.core import pdfreader
from fireblade.core.errors import OperationCancelled, cancellation_scope


def rotated_pdf(source):
    pypdf = pytest.importorskip("pypdf")
    reader = pypdf.PdfReader(
        BytesIO(build_pdf(["first page", None, "2024-12-01 09:10 Étape"], pages=3))
    )
    writer = pypdf.PdfWriter()
    for page, degrees in zip(reader.pages, [90, 0, 270]):
        saved = writer.add_page(page)
        saved.rotate(degrees)
        saved.compress_content_streams()
    writer.write(source)
    writer.close()
    reader.close()


def test_rotated_compressed_pages_keep_source_page_ids_and_timestamps(tmp_path):
    source = tmp_path / "carnet.pdf"
    rotated_pdf(source)
    before = hashlib.sha256(source.read_bytes()).digest()
    target = tmp_path / "page-text.csv"
    result = pdfreader.write_csv(source, target)
    assert result["status"] == "ok" and not result["warnings"]
    assert (result["pages_read"], result["text_pages"], result["rows"]) == (3, 2, 2)
    with target.open(encoding="utf-8", newline="") as stream:
        assert list(csv.reader(stream)) == [
            ["Source", "Page", "Horodatage", "Texte", "Lien"],
            [str(source), "1", "", "first page", ""],
            [str(source), "3", "2024-12-01 09:10", "2024-12-01 09:10 Étape", ""],
        ]
    assert hashlib.sha256(source.read_bytes()).digest() == before


def test_cancellation_during_final_real_pdf_page_never_publishes_a_complete_table(
    tmp_path, monkeypatch
):
    pypdf = pytest.importorskip("pypdf")
    source = tmp_path / "note.pdf"
    source.write_bytes(build_pdf("last page"))
    target = tmp_path / "note.csv"
    event = threading.Event()
    real_extract = pypdf.PageObject.extract_text

    def extract(page, *args, **kwargs):
        result = real_extract(page, *args, **kwargs)
        event.set()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(pypdf.PageObject, "extract_text", extract)
        with cancellation_scope(event), pytest.raises(OperationCancelled):
            pdfreader.write_csv(source, target)
    assert not target.exists()
    assert pdfreader.write_csv(source, target)["rows"] == 1
