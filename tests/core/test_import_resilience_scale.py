"""CSV boundary and rollback regressions with independent record and source oracles."""

import csv
import hashlib
import os

import duckdb
import pytest

from fireblade.core import csv_chunks
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled


@pytest.mark.parametrize("heading", ["#TYPE analyst notes", "#TYPE Category"])
def test_a_single_column_type_label_keeps_the_first_observation(tmp_path, heading):
    source = tmp_path / "notes.csv"
    payload = (heading + '\r\n"routine, checked"\r\nrévisé\r\n').encode("utf-16")
    source.write_bytes(payload)
    target = tmp_path / "notes.timeline"
    case = Case(target, memory_mb=96, threads=1)
    try:
        info = case.import_csv(source, encoding="auto")
    finally:
        case.close()

    case = Case(target, read_only=True)
    try:
        assert case.headers == [heading]
        assert case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (1, "routine, checked"),
            (2, "révisé"),
        ]
        assert info["sha256"] == hashlib.sha256(payload).hexdigest()
    finally:
        case.close()


@pytest.mark.parametrize("route", ["ordinary", "single-pass", "checkpoints"])
@pytest.mark.parametrize("ending", [",", ',""'])
def test_late_extra_empty_field_cannot_disappear_in_a_narrower_schema(
    tmp_path, monkeypatch, route, ending
):
    source = tmp_path / "inspections.csv"
    prefix = b"Station,Ticket\r\n" + b"Montral,00034\r\n" * 28000
    payload = prefix + ("Zürich,00035" + ending).encode()  # last record has no line terminator
    source.write_bytes(payload)
    target = tmp_path / "inspections.timeline"
    case = Case(target, memory_mb=96, threads=1)
    if route != "ordinary":
        monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 32768)
    if route == "checkpoints":
        monkeypatch.setattr(case, "huge_threshold", lambda: 0)
    try:
        with pytest.raises((ValueError, duckdb.InvalidInputException)):
            case.import_csv(source, delimiter=",")
        assert case.db.execute("SHOW TABLES").fetchall() == []
        assert case.headers == [] and case.info == {}
        assert source.read_bytes() == payload
        retry = tmp_path / "corrected.csv"
        retry.write_bytes(b"Station,Ticket\r\nBergen,00036\r\n")
        assert case.import_csv(retry)["rows"] == 1
        assert case.db.execute("SELECT * FROM events").fetchall() == [(1, "Bergen", "00036")]
    finally:
        case.close()
    assert not list(tmp_path.glob(".fireblade-import-*"))


@pytest.mark.parametrize("route", ["ordinary", "single-pass", "checkpoints"])
@pytest.mark.parametrize("source_layout", ["bracketed-export", "partitioned-export"])
def test_scanner_indexes_the_selected_file_and_its_own_column_values(
    tmp_path, monkeypatch, route, source_layout
):
    if source_layout == "bracketed-export":
        directory = tmp_path / "intake"
        directory.mkdir()
        source = directory / "readings[12].csv"
        (directory / "readings1.csv").write_text("Region,Note\nOther,unrelated\n", encoding="utf-8")
    else:
        directory = tmp_path / "Region=Nord"
        directory.mkdir()
        source = directory / "readings.csv"
    # The analysis directory also flows into the temporary checkpoint paths.
    out = tmp_path / "Session [night]" / "Region=Sud"
    payload = 'Region,Note\r\n"Montréal","A, B"\r\n東京,"first\r\nsecond"\r\n'.encode()
    source.write_bytes(payload)
    target = out / "readings.timeline"
    case = Case(target, memory_mb=96, threads=1)
    if route != "ordinary":
        monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 24)
    if route == "checkpoints":
        monkeypatch.setattr(case, "huge_threshold", lambda: 0)
    try:
        info = case.import_csv(source)
    finally:
        case.close()

    case = Case(target, read_only=True)
    try:
        assert case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (1, "Montréal", "A, B"),
            (2, "東京", "first\r\nsecond"),
        ]
        assert case.info == info
        assert info["path"] == str(source) and info["sha256"] == hashlib.sha256(payload).hexdigest()
    finally:
        case.close()


@pytest.mark.parametrize("restricted", [False, True])
def test_schema_probe_fallback_keeps_the_native_wide_export_column_names(tmp_path, restricted):
    source = tmp_path / "lab.csv"
    header = [" ID ", "id", "", "column02", "ID", "id_1", "É", "é", " ID_2 ", "Value", "", "Unit"]
    expected = [
        "ID",
        "id_1",
        "column02",
        "column02_1",
        "ID_2",
        "id_1_1",
        "É",
        "é",
        "ID_2_1",
        "Value",
        "column10",
        "Unit",
    ]
    values = ["0001", "0002", "未", "", "0005", "ABC", "A", "B", "C", "a,b\r\nnext", "", "°C"]
    with source.open("w", encoding="utf-8", newline="") as out:
        csv.writer(out).writerows([header, values])
    original = hashlib.sha256(source.read_bytes()).hexdigest()

    target = tmp_path / f"lab-{restricted}.timeline"
    case = Case(target, memory_mb=64, threads=1)
    native = case.db

    class ExhaustedSchemaProbe:
        def __getattr__(self, name):
            return getattr(native, name)

        def read_csv(self, *args, **kwargs):
            raise duckdb.OutOfMemoryException("native schema sample does not fit")

    if restricted:
        case.db = ExhaustedSchemaProbe()
    try:
        case.import_csv(source, delimiter=",")
    finally:
        case.close()
    case = Case(target, read_only=True)
    try:
        assert case.headers == expected
        assert case.info["sha256"] == original
        assert case.db.execute("SELECT * FROM events").fetchone() == (
            1,
            "0001",
            "0002",
            "未",
            None,
            "0005",
            "ABC",
            "A",
            "B",
            "C",
            "a,b\r\nnext",
            None,
            "°C",
        )
    finally:
        case.close()


@pytest.mark.parametrize("interruption", ["cancel", "io"])
def test_failed_checkpoint_after_three_commits_can_reopen_and_retry(
    tmp_path, monkeypatch, interruption
):
    source = tmp_path / "journée.csv"
    header = ["Sequence", "Note", "Unit"]
    with source.open("w", encoding="utf-16", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(header)
        for index in range(120):
            writer.writerow([f"{index:05d}", f'Commentaire {index} "validé"\r\n東京', "°C"])
    payload = source.read_bytes()
    target = tmp_path / "records.timeline"
    monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 256)
    monkeypatch.setattr(Case, "huge_threshold", lambda self: 0)
    case = Case(target, memory_mb=64, threads=1)
    committed_counts = []
    native = case.db

    class ReadInterruption:
        def __getattr__(self, name):
            return getattr(native, name)

        def read_csv(self, *args, **kwargs):
            if len(committed_counts) == 3:
                raise OSError("read interrupted during checkpoint")
            return native.read_csv(*args, **kwargs)

    def progress(message):
        if message.endswith(" enregistrements écrits…"):
            committed_counts.append(case.db.execute("SELECT COUNT(*) FROM events").fetchone()[0])
            if interruption == "cancel" and len(committed_counts) == 3:
                case.interrupt()

    if interruption == "io":
        case.db = ReadInterruption()
    try:
        expected = OperationCancelled if interruption == "cancel" else OSError
        with pytest.raises(expected):
            case.import_csv(source, encoding="auto", progress=progress)
        assert len(committed_counts) == 3 and 0 < committed_counts[-1] < 120
        assert not case.info and not case.db.execute("SHOW TABLES").fetchall()
    finally:
        case.close()

    case = Case(target, memory_mb=64, threads=1)
    try:
        assert not case.info and not case.db.execute("SHOW TABLES").fetchall()
        info = case.import_csv(source, encoding="auto")
        assert info["rows"] == 120 and info["sha256"] == hashlib.sha256(payload).hexdigest()
    finally:
        case.close()
    case = Case(target, read_only=True)
    try:
        with source.open(encoding="utf-16", newline="") as incoming:
            oracle = csv.reader(incoming, delimiter=";", strict=True)
            assert next(oracle) == case.headers == header
            assert case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
                (i, *row) for i, row in enumerate(oracle, 1)
            ]
    finally:
        case.close()
    assert source.read_bytes() == payload
    assert not list(tmp_path.glob("tmp*.csv"))
    assert not list(tmp_path.glob(".fireblade-import-*"))


def test_multibyte_field_separator_split_across_hash_reads_keeps_width_check(tmp_path):
    source = tmp_path / "measurements.csv"
    separator = "§".encode()
    header = b"Station" + separator + b"Comment\n"
    row = b"007" + separator + b"routine service record\n"
    last_prefix = b"008" + separator
    # The first UTF-8 byte of the extra separator is the final byte of a hash block.
    whole, padding = divmod(4 * 1024**2 - 1 - len(header) - len(last_prefix), len(row))
    payload = header + row * whole + last_prefix + b"x" * padding + separator + b"\n" + row
    source.write_bytes(payload)
    case = Case(tmp_path / "measurements.timeline", memory_mb=96, threads=1)
    try:
        with pytest.raises((ValueError, duckdb.InvalidInputException)):
            case.import_csv(source, delimiter="§")
        assert not case.info and not case.db.execute("SHOW TABLES").fetchall()
        assert source.read_bytes() == payload
    finally:
        case.close()


def test_checkpoint_memory_restart_then_failed_fallback_removes_both_attempts(
    tmp_path, monkeypatch
):
    source = tmp_path / "samples.tsv"
    payload = ("ID\tNote\n" + "".join(f"{i:04d}\tStation {i % 7}\n" for i in range(220))).encode()
    source.write_bytes(payload)
    monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 256)
    monkeypatch.setattr(Case, "huge_threshold", lambda self: 0)
    target = tmp_path / "samples.timeline"
    case = Case(target, memory_mb=64, threads=1)
    native = case.db
    committed_counts, fallback_counts = [], []

    class FailBothReads:
        def __getattr__(self, name):
            return getattr(native, name)

        def read_csv(self, *args, **kwargs):
            if case.streaming_chunks == 3:
                raise duckdb.OutOfMemoryException("next native batch cannot fit")
            return native.read_csv(*args, **kwargs)

        def execute(self, statement, *args):
            if statement.startswith("INSERT INTO events SELECT") and "unnest(" in statement:
                existing = native.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                if existing:
                    fallback_counts.append(existing)
                    raise OSError("fallback storage write interrupted")
            return native.execute(statement, *args)

    def progress(message):
        if message.endswith(" enregistrements écrits…") and case.streaming_chunks:
            committed_counts.append(native.execute("SELECT COUNT(*) FROM events").fetchone()[0])

    case.db = FailBothReads()
    try:
        with pytest.raises(OSError, match="fallback storage"):
            case.import_csv(source, delimiter="\t", progress=progress)
        assert len(committed_counts) == 3 and 0 < committed_counts[-1] < 220
        assert fallback_counts == [64]
        assert case.db.execute("SHOW TABLES").fetchall() == []
    finally:
        case.close()

    case = Case(target, memory_mb=64, threads=1)
    try:
        assert not case.info and not case.db.execute("SHOW TABLES").fetchall()
        assert case.import_csv(source)["sha256"] == hashlib.sha256(payload).hexdigest()
    finally:
        case.close()
    case = Case(target, read_only=True)
    try:
        assert case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (i + 1, f"{i:04d}", f"Station {i % 7}") for i in range(220)
        ]
    finally:
        case.close()
    assert source.read_bytes() == payload
    assert not list(tmp_path.glob(".fireblade-import-*"))


@pytest.mark.skipif(os.name != "posix", reason="a backslash can be a POSIX basename character")
@pytest.mark.parametrize("route", ["ordinary", "checkpoints"])
def test_posix_backslash_and_brackets_keep_the_literal_directory(tmp_path, monkeypatch, route):
    selected = tmp_path / r"Site\North[1]"
    selected.mkdir()
    sibling = tmp_path / "Site" / "North[1]"
    sibling.mkdir(parents=True)
    source = selected / "readings.csv"
    payload = b"Station,Value\n001,23\n002,24\n003,25\n"
    source.write_bytes(payload)
    (sibling / source.name).write_bytes(b"Station,Value\n099,99\n")
    target = selected / "analysis.timeline"
    case = Case(target, memory_mb=96, threads=1)
    if route == "checkpoints":
        monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 24)
        monkeypatch.setattr(case, "huge_threshold", lambda: 0)
    try:
        info = case.import_csv(source)
        assert info["sha256"] == hashlib.sha256(payload).hexdigest()
    finally:
        case.close()

    case = Case(target, read_only=True)
    try:
        assert case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (1, "001", "23"),
            (2, "002", "24"),
            (3, "003", "25"),
        ]
    finally:
        case.close()


def test_late_nonempty_width_error_removes_previously_committed_chunks(tmp_path, monkeypatch):
    source = tmp_path / "meters.csv"
    header = b"Meter,Reading\n"
    good_rows = b"".join(f"{i:06d},{i % 79}.24\n".encode() for i in range(30000))
    payload = header + good_rows + b"030000,2.25,missing heading\n"
    source.write_bytes(payload)
    monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 32768)
    monkeypatch.setattr(Case, "huge_threshold", lambda self: 0)
    target = tmp_path / "meters.timeline"
    case = Case(target, memory_mb=96, threads=1)
    counts = []

    def progress(message):
        if message.endswith(" enregistrements écrits…"):
            counts.append(case.db.execute("SELECT COUNT(*) FROM events").fetchone()[0])

    try:
        with pytest.raises(ValueError, match="30002"):
            case.import_csv(source, delimiter=",", progress=progress)
        assert len(counts) >= 3 and 0 < counts[-1] < 30000
        assert case.db.execute("SHOW TABLES").fetchall() == []
    finally:
        case.close()

    case = Case(target, memory_mb=96, threads=1)
    try:
        assert not case.info and not case.db.execute("SHOW TABLES").fetchall()
        corrected = tmp_path / "reissued.csv"
        corrected.write_bytes(header + good_rows)
        assert case.import_csv(corrected)["rows"] == 30000
        assert case.db.execute("SELECT * FROM events WHERE __row_id = 30000").fetchone() == (
            30000,
            "029999",
            f"{29999 % 79}.24",
        )
    finally:
        case.close()
    assert source.read_bytes() == payload
    assert not list(tmp_path.glob(".fireblade-import-*"))
