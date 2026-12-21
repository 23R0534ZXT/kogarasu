"""Direct journal reads avoid a duplicate source copy while retaining reader guards."""

import csv
import gzip
import hashlib
import io
import json
import tarfile
import threading
from pathlib import Path

import pytest

from fireblade.core import catscale, collection, linux_logs
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.errors import OperationCancelled, cancellation_scope
from tests.core.test_catscale_journal_reuse import shared_journal

RAW = '{"MESSAGE":["hello"],"_PID":["42"]}'
TIMES = [
    "2026-11-03T12:00:00.123456+00:00",
    "2026-11-03T12:00:00.123457+00:00",
    "2026-11-03T12:00:00.123458+00:00",
]


@pytest.fixture
def spool_writes(monkeypatch):
    """Observe bytes written to real spools, without replacing their behavior."""
    writes = []
    original = catscale.SpooledTemporaryFile

    def observe(*args, **kwargs):
        spool = original(*args, **kwargs)
        write = spool.write

        def observed_write(data):
            writes.append(len(data))
            return write(data)

        spool.write = observed_write
        return spool

    monkeypatch.setattr(catscale, "SpooledTemporaryFile", observe)
    return writes


def source_file(tmp_path, content, suffix="system.journal"):
    source = tmp_path / "catscale_out" / "Logs" / ("reference-20261103-1200-" + suffix)
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(content)
    return source


def parse_file(source, output):
    output.mkdir()
    report = catscale.parse(source, output)
    rows = []
    for item in report["outputs"]:
        with Path(item["csv"]).open(encoding="utf-8", newline="") as stream:
            rows.extend(csv.DictReader(stream))
    return report, rows


def assert_journal_rows(rows, offsets, label):
    assert len(rows) == 3
    assert [row["Horodatage"] for row in rows] == TIMES
    assert [row["Horodatage UTC"] for row in rows] == TIMES
    assert [row["Offset"] for row in rows] == [str(offset) for offset in offsets]
    assert [row["Événement"] for row in rows] == ["1", "2", "3"]
    assert all(row["Texte brut"] == RAW for row in rows)
    assert all(row["Détail"] == "hello" and row["PID"] == "42" for row in rows)
    assert all(row["Source"] == label and row["Lecture"] == "Structured" for row in rows)
    assert [json.loads(row["Champs"]) for row in rows] == [
        {
            "fields": {"MESSAGE": ["hello"], "_PID": ["42"]},
            "monotonic_us": 123 + index,
            "boot_id": "0" * 32,
        }
        for index in range(3)
    ]


def test_plain_journal_avoids_full_source_spool_reads_and_writes(
    tmp_path, spool_writes, monkeypatch
):
    content, _, offsets = shared_journal()
    # Unreferenced file padding must count towards the physical source budget,
    # but must not cause another complete read/write copy before object decoding.
    content += b"\0" * (2 * 1024 * 1024)
    source = source_file(tmp_path, content)
    before = hashlib.sha256(content).digest()
    source_reads = []
    original_open = Path.open

    class ObservedSource:
        def __init__(self, stream):
            self.stream = stream

        def read(self, size=-1):
            data = self.stream.read(size)
            source_reads.append(len(data))
            return data

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return self.stream.__exit__(*exc)

    def observe_source(path, *args, **kwargs):
        stream = original_open(path, *args, **kwargs)
        return ObservedSource(stream) if path == source and args == ("rb",) else stream

    monkeypatch.setattr(Path, "open", observe_source)

    report, rows = parse_file(source, tmp_path / "out")

    assert_journal_rows(rows, offsets, str(source))
    assert report["structured"] == 3 and report["raw"] == 0
    assert report["members"][0]["status"] == "complete"
    assert sum(source_reads) < 16 * 1024
    assert hashlib.sha256(source.read_bytes()).digest() == before
    assert sum(spool_writes) == 0


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("compression", [0, 1, 2, 4])
def test_direct_journal_preserves_standard_compact_and_compressed_data_fields(
    tmp_path, compact, compression, spool_writes
):
    content, _, offsets = shared_journal(compact=compact, compression=compression)
    source = source_file(tmp_path, content)

    report, rows = parse_file(source, tmp_path / "out")

    assert_journal_rows(rows, offsets, str(source))
    assert report["structured"] == 3 and report["warnings"] == []
    assert sum(spool_writes) == 0


@pytest.mark.parametrize("route", ["tar", "gzip", "nonseekable"])
def test_archived_compressed_and_nonseekable_journals_still_spool(
    tmp_path, route, spool_writes, monkeypatch
):
    content, _, offsets = shared_journal()
    source = source_file(tmp_path, content)
    label = str(source)
    if route == "tar":
        source = tmp_path / "catscale_reference-20261103-1200.tar"
        member = "catscale_out/Logs/system.journal"
        with tarfile.open(source, "w") as archive:
            item = tarfile.TarInfo(member)
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))
        label = f"{source}[entry 1]!/{member}"
    elif route == "gzip":
        source = source_file(tmp_path, gzip.compress(content), "system.journal.gz")
        label = str(source) + "!/" + source.name.removesuffix(".gz")
    else:
        original_open = Path.open

        class Nonseekable:
            def __init__(self, stream):
                self.stream = stream

            def seekable(self):
                return False

            def __getattr__(self, name):
                return getattr(self.stream, name)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return self.stream.__exit__(*exc)

        def open_source(path, *args, **kwargs):
            stream = original_open(path, *args, **kwargs)
            return Nonseekable(stream) if path == source and args == ("rb",) else stream

        monkeypatch.setattr(Path, "open", open_source)

    report, rows = parse_file(source, tmp_path / "out")

    assert_journal_rows(rows, offsets, label)
    assert report["structured"] == 3 and report["warnings"] == []
    assert sum(spool_writes) == len(content)


def test_direct_journal_export_keeps_its_verified_spool(tmp_path, spool_writes):
    content = b"__REALTIME_TIMESTAMP=1793707200123456\n_PID=42\nMESSAGE=hello\n\n"
    source = source_file(tmp_path, content, "export.txt")

    report, rows = parse_file(source, tmp_path / "out")

    assert report["structured"] == 1
    assert rows[0]["Horodatage"] == TIMES[0]
    assert rows[0]["PID"] == "42" and rows[0]["Détail"] == "hello"
    assert sum(spool_writes) == len(content)


def test_direct_journal_charges_complete_physical_source_before_decode(tmp_path, monkeypatch):
    content, _, _ = shared_journal()
    content += b"\0" * (2 * 1024 * 1024)
    source = source_file(tmp_path, content)
    monkeypatch.setattr(catscale, "MAX_EXPANDED", len(content) - 1)

    report, rows = parse_file(source, tmp_path / "out")

    assert rows == [] and report["structured"] == 0
    assert report["members"][0]["status"] == "error"
    assert any("limite de données décompressées" in warning for warning in report["warnings"])


def test_direct_journal_charges_decoded_rows_after_physical_source(tmp_path, monkeypatch):
    content, _, _ = shared_journal()
    source = source_file(tmp_path, content)
    monkeypatch.setattr(catscale, "MAX_EXPANDED", len(content) + 3 * len(RAW.encode()) - 1)

    report, rows = parse_file(source, tmp_path / "out")

    assert len(rows) == report["structured"] == 2
    assert [row["Horodatage"] for row in rows] == TIMES[:2]
    assert report["members"][0]["status"] == "error"
    assert any("limite de données décompressées" in warning for warning in report["warnings"])


def test_direct_journal_retains_per_entry_data_expansion_limit(tmp_path, monkeypatch):
    content, _, _ = shared_journal(payloads=[b"MESSAGE=" + b"x" * 100], entries=[[0], [0, 0, 0]])
    source = source_file(tmp_path, content)
    monkeypatch.setattr(linux_logs, "MAX_OBJECT", 256)

    report, rows = parse_file(source, tmp_path / "out")

    assert len(rows) == report["structured"] == 1
    assert rows[0]["Détail"] == "x" * 100
    assert report["members"][0]["status"] == "error"
    assert any("Entrée journal développée" in warning for warning in report["warnings"])


def test_corrupt_compression_footer_is_rejected_before_journal_decoding(tmp_path, monkeypatch):
    content, _, _ = shared_journal()
    encoded = bytearray(gzip.compress(content + b"\0" * (2 * 1024 * 1024)))
    encoded[-8] ^= 1
    source = source_file(tmp_path, encoded, "system.journal.gz")
    calls = []
    original = linux_logs.journal_rows

    def observed_decode(stream):
        calls.append(True)
        yield from original(stream)

    monkeypatch.setattr(linux_logs, "journal_rows", observed_decode)

    report, rows = parse_file(source, tmp_path / "out")

    assert calls == [] and rows == []
    assert report["structured"] == 0
    assert any("CRC" in warning for warning in report["warnings"])


def test_direct_journal_cancellation_keeps_completed_rows_and_closes_outputs(tmp_path, monkeypatch):
    content, _, offsets = shared_journal()
    source = source_file(tmp_path, content)
    cancellation = threading.Event()
    original = linux_logs.journal_rows

    def cancel_after_first(stream):
        for row in original(stream):
            yield row
            cancellation.set()

    monkeypatch.setattr(linux_logs, "journal_rows", cancel_after_first)
    output = tmp_path / "out"
    output.mkdir()

    with cancellation_scope(cancellation), pytest.raises(OperationCancelled):
        catscale.parse(source, output)

    with next(output.glob("*.csv")).open(encoding="utf-8", newline="") as stream:
        (row,) = list(csv.DictReader(stream))
    assert row["Offset"] == str(offsets[0]) and row["Texte brut"] == RAW
    assert source.read_bytes() == content


@pytest.mark.parametrize("mutate", [False, True])
def test_collection_still_hashes_direct_journal_before_and_after_acquisition(
    tmp_path, mutate, monkeypatch
):
    content, _, _ = shared_journal()
    source = source_file(tmp_path, content)
    checks = []
    original_hash = collection.sha256
    original_rows = linux_logs.journal_rows

    def observed_hash(path):
        if Path(path) == source:
            checks.append(True)
        return original_hash(path)

    def mutate_after_first(stream):
        for index, row in enumerate(original_rows(stream)):
            yield row
            if mutate and index == 0:
                with source.open("ab") as output:
                    output.write(b"changed")

    monkeypatch.setattr(collection, "sha256", observed_hash)
    monkeypatch.setattr(linux_logs, "journal_rows", mutate_after_first)
    report = Collection(source, tmp_path / "work", ToolPack(tmp_path / "no-tools")).parse()

    assert len(checks) == 2
    (entry,) = report["files"]
    if mutate:
        assert entry["status"] == "error" and "Source modifiée" in entry["reason"]
        assert report["documents"] == []
        assert entry["runs"][0]["outputs"] == []
    else:
        assert entry["status"] == "complete"
        (document,) = report["documents"]
        assert document["source"]["rows"] == 3
        assert document["verification"]["status"] == "ok"
        assert source.read_bytes() == content
