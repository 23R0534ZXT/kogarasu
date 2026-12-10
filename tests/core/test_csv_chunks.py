import csv
import hashlib

import duckdb
import pytest

from fireblade.core import csv_chunks
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled
from fireblade.core.models import View


def test_generated_csv_preserves_a_record_above_the_native_sniffer_limit(tmp_path):
    source = tmp_path / "generated.csv"
    text = "é" * 1_018_400
    with source.open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerows([["Line", "Text"], ["1", text]])
    case = Case(tmp_path / "analysis.timeline")
    try:
        info = case.import_csv(
            source, delimiter=",", provenance={"working_path": str(source), "parser": "Files"}
        )
        assert info["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
        assert info["rows"] == 1
        assert case.db.execute("SELECT __row_id,c0,c1,c2 FROM events").fetchone() == (
            1,
            "1",
            text,
            "Files",
        )
    finally:
        case.close()


@pytest.mark.parametrize("generated", [True, False])
def test_long_csv_retry_preserves_chunk_and_direct_import_limits(tmp_path, monkeypatch, generated):
    source = tmp_path / "long.csv"
    source.write_bytes(b"Line,Text\n1," + b"x" * 2_036_800 + b"\n")
    provenance = {"working_path": str(source)} if generated else None
    if generated:
        monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 2_000_000)
    case = Case(tmp_path / "analysis.timeline")
    try:
        with pytest.raises(duckdb.InvalidInputException, match="Maximum line size"):
            case.import_csv(source, delimiter=",", provenance=provenance)
        assert case.db.execute("SHOW TABLES").fetchall() == []
    finally:
        case.close()


def test_wide_unicode_records_are_flushed_without_accumulating_hundreds_of_rows(tmp_path):
    source = tmp_path / "wide.csv"
    values = [[str(i), 'élève-日本語 "texte"\n' * 1200] for i in range(20)]
    with source.open("w", encoding="utf-8", newline="") as outgoing:
        writer = csv.writer(outgoing)
        writer.writerow(["ID", "Value"])
        writer.writerows(values)
    actual = []
    for path, count in csv_chunks.csv_chunks(
        source, ["ID", "Value"], ",", tmp_path, 8192, lambda: None
    ):
        # A single oversized logical record is indivisible; it must be flushed
        # immediately rather than accumulated with the next 255 records.
        assert count == 1
        with path.open(encoding="utf-8", newline="") as incoming:
            reader = csv.reader(incoming)
            assert next(reader) == ["ID", "Value"]
            actual.extend(reader)
    assert actual == values
    assert not list(tmp_path.glob(".fireblade-import-*"))


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
def test_chunked_import_preserves_dialect_duplicates_multiline_and_record_order(
    tmp_path, monkeypatch, delimiter
):
    monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 8192)
    # These tests exercise the chunked path; the one-pass path has its own.
    monkeypatch.setattr(Case, "single_pass_limit", lambda self: 0)
    source = tmp_path / "source.csv"
    values = [
        [str(i), f'"élève"{delimiter}日本語\r\nseconde ligne {i}', "", "0009007199254740993"]
        for i in range(1300)
    ]
    with source.open("w", encoding="cp1252", newline="", errors="xmlcharrefreplace") as out:
        writer = csv.writer(out, delimiter=delimiter)
        writer.writerow(["A", "A", "__row_id", "ID"])
        writer.writerows(values)
    # The independently decoded source is the reference, including CRLF cells.
    with source.open(encoding="cp1252", newline="") as incoming:
        reader = csv.reader(incoming, delimiter=delimiter)
        next(reader)
        expected = [[v or None for v in row] for row in reader]
    case = Case(tmp_path / "analysis.timeline")
    try:
        case.import_csv(source, encoding="cp1252")
        actual = case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall()
        assert actual == [(i + 1, *row) for i, row in enumerate(expected)]
        target = tmp_path / "export.csv"
        case.export(target, View())
        with target.open(encoding="utf-8-sig", newline="") as incoming:
            reader = csv.reader(incoming)
            assert next(reader) == case.headers
            assert [[v or None for v in row] for row in reader] == expected
        assert not list(tmp_path.glob(".fireblade-import-*"))
    finally:
        case.close()


def test_cancel_after_written_batch_rolls_back_and_cleans_up(tmp_path, monkeypatch):
    monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 8192)
    # These tests exercise the chunked path; the one-pass path has its own.
    monkeypatch.setattr(Case, "single_pass_limit", lambda self: 0)
    source = tmp_path / "source.csv"
    source.write_text("A,B\n" + "".join(f"{i},value-{i}\n" for i in range(5000)), encoding="utf-8")
    digest = hashlib.sha256(source.read_bytes()).digest()
    case = Case(tmp_path / "analysis.timeline")
    observed = []

    def progress(message):
        if message.endswith(" enregistrements écrits…"):
            observed.append(case.db.execute("SELECT count(*) FROM events").fetchone()[0])
            case.interrupt()

    try:
        with pytest.raises(OperationCancelled):
            case.import_csv(source, progress=progress)
        assert observed and 0 < observed[0] < 5000
        assert case.db.execute("SHOW TABLES").fetchall() == []
        assert case.headers == []
        assert not list(tmp_path.glob(".fireblade-import-*"))
        assert hashlib.sha256(source.read_bytes()).digest() == digest
        assert case.import_csv(source)["rows"] == 5000
    finally:
        case.close()


def test_late_invalid_width_rolls_back_all_batches(tmp_path, monkeypatch):
    monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 8192)
    # These tests exercise the chunked path; the one-pass path has its own.
    monkeypatch.setattr(Case, "single_pass_limit", lambda self: 0)
    source = tmp_path / "source.csv"
    # The invalid record is beyond the native 20,480-record sniff sample.
    source.write_text("A,B\n" + "valid,value\n" * 24000 + "invalid,value,extra\n", encoding="utf-8")
    case = Case(tmp_path / "analysis.timeline")
    try:
        with pytest.raises((ValueError, __import__("duckdb").InvalidInputException)):
            case.import_csv(source)
        assert case.db.execute("SHOW TABLES").fetchall() == []
        assert not list(tmp_path.glob(".fireblade-import-*"))
    finally:
        case.close()


def test_native_import_rejects_an_unterminated_final_quoted_record(tmp_path):
    source = tmp_path / "truncated.csv"
    source.write_text(
        "Id,Value\n" + "".join(f"{i},ok\n" for i in range(100000)) + '100000,"unfinished\n'
    )
    case = Case(tmp_path / "truncated.timeline")
    try:
        with pytest.raises(ValueError, match="CSV|quote|end of data"):
            case.import_csv(source)
    finally:
        case.close()
