"""Independent collection invariants over ordinary disposable source files."""

import hashlib
import io
import threading
import time
import zipfile
from pathlib import Path

import duckdb
import pytest

from fireblade.core import archives, generic_files, textreader
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.errors import cancellation_scope
from fireblade.core.settings import Settings


def _collection(source, tmp_path, **kwargs):
    return Collection(
        source,
        tmp_path / "work",
        ToolPack(tmp_path / "readers"),
        settings=Settings(threads=1, memory_mb=256),
        **kwargs,
    )


def test_slow_archive_reports_processed_members_before_inventory_finishes(tmp_path, monkeypatch):
    source = tmp_path / "capture"
    source.mkdir()
    with zipfile.ZipFile(source / "members.zip", "w") as archive:
        for i in range(6):
            archive.writestr(f"rows{i}.csv", f"key,value\n{i},1\n")
    original = archives.ArchiveZipMembers.open

    def slow_open(self, info):
        time.sleep(0.22)
        return original(self, info)

    monkeypatch.setattr(archives.ArchiveZipMembers, "open", slow_open)
    messages = []
    report = _collection(source, tmp_path, progress=messages.append).parse()
    assert report["status"] == "complete"
    assert any(f"{n}/6 entries processed" in msg for n in range(1, 6) for msg in messages)
    assert any("6/6 entries processed" in msg and "members.zip" in msg for msg in messages)


@pytest.mark.parametrize("cancel_scan", [False, True])
def test_archive_scan_reports_progress_and_preserves_extensionless_nested_members(
    tmp_path, monkeypatch, cancel_scan
):
    source = tmp_path / "capture"
    source.mkdir()
    for i in range(48):
        (source / f"opaque-{i:02}").write_bytes(b"\0" + bytes([i]))
    nested = io.BytesIO()
    with zipfile.ZipFile(nested, "w") as archive:
        archive.writestr("records.csv", b"Id,Count\none,1\n")
    with zipfile.ZipFile(source / "without-extension", "w") as archive:
        archive.writestr("inside", nested.getvalue())

    cancel = threading.Event()
    seen, threads, messages = set(), set(), []
    lock = threading.Lock()
    real_open = Path.open

    def observe_open(path, mode="r", *args, **kwargs):
        if path.parent == source and mode == "rb":
            with lock:
                first = path not in seen
                seen.add(path)
                threads.add(threading.current_thread().name)
            if first:
                time.sleep(0.04)
        return real_open(path, mode, *args, **kwargs)

    def progress(text):
        if text.startswith("Checking archive signatures:"):
            messages.append(text)
            if cancel_scan and not text.startswith("Checking archive signatures: 0/"):
                cancel.set()

    collection = Collection(
        source,
        tmp_path / "case",
        ToolPack(tmp_path / "readers"),
        progress=progress,
        settings=Settings(threads=2, memory_mb=256),
    )
    monkeypatch.setattr(collection, "workers", lambda: 2)
    monkeypatch.setattr(Path, "open", observe_open)
    with cancellation_scope(cancel):
        report = collection.parse()
    assert messages and messages[0] == "Checking archive signatures: 0/49 files"
    assert any(not msg.startswith("Checking archive signatures: 0/") for msg in messages)
    assert any(name.startswith("fireblade-probe") for name in threads)
    if cancel_scan:
        assert report["status"] == "cancelled" and not report.get("inventory_complete")
        assert len(seen) < 49 and not report["documents"]
    else:
        assert report["status"] == "complete" and len(seen) == 49
        assert messages[-1] == "Checking archive signatures: 51/51 files"
        outputs = [item for item in report["files"] if item.get("kind") == "archive"]
        assert [Path(item["path"]).name for item in outputs] == ["without-extension", "inside"]
        assert any(
            item.get("label") == "without-extension!/inside!/records.csv"
            and item["status"] == "complete"
            for item in report["files"]
        )


def test_changed_prefetched_file_is_reprobed_before_archive_routing(tmp_path, monkeypatch):
    from fireblade.core import collection as module

    source = tmp_path / "capture"
    source.mkdir()
    for i in range(20):
        (source / f"payload{i:02}").write_bytes(b"first observation")
    changed = source / "payload11"
    original_probe = module._read_archive_prefix

    def replace_after_probe(path):
        result = original_probe(path)
        if path == changed:
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("records.csv", b"Id,Count\none,1\n")
        return result

    monkeypatch.setattr(module, "_read_archive_prefix", replace_after_probe)
    collection = Collection(
        source,
        tmp_path / "case",
        ToolPack(tmp_path / "readers"),
        settings=Settings(threads=2, memory_mb=256),
    )
    monkeypatch.setattr(collection, "workers", lambda: 2)
    report = collection.parse()
    assert report["status"] == "complete"
    [container] = [item for item in report["files"] if item.get("kind") == "archive"]
    assert Path(container["path"]) == changed
    assert container["sha256"] == hashlib.sha256(changed.read_bytes()).hexdigest()
    assert any(
        item.get("label") == "payload11!/records.csv" and item["status"] == "complete"
        for item in report["files"]
    )


@pytest.mark.parametrize("tool", ["EvtxECmd", "RECmd", "Shellbags", "Hayabusa", "context"])
def test_generated_reader_csv_is_not_reinterpreted_with_source_csv_options(tmp_path, tool):
    source = tmp_path / "source.dat"
    source.write_bytes(b"Ordinary synthetic source")
    converted = tmp_path / "parser.csv"
    converted.write_text("Record,Label\n0007,Été\n0020,日本\n", encoding="utf-8")
    collection = _collection(source, tmp_path, delimiter=";", encoding="cp1252")
    document = collection.import_result(
        converted,
        tool,
        register=False,
        evidence={
            "path": str(source),
            "size": source.stat().st_size,
            "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "artifact": str(source),
            "parser": tool,
        },
    )
    with duckdb.connect(document["path"], read_only=True) as database:
        assert database.execute("SELECT c0,c1 FROM events ORDER BY __row_id").fetchall() == [
            ("0007", "Été"),
            ("0020", "日本"),
        ]
    assert document["source"]["headers"][:2] == ["Record", "Label"]
    assert document["source"]["rows"] == 2


def test_raw_csv_still_uses_the_explicit_delimiter_and_encoding(tmp_path):
    source = tmp_path / "notes.csv"
    source.write_bytes("ID;Label\n0007;Été\n".encode("cp1252"))
    collection = _collection(source, tmp_path, delimiter=";", encoding="cp1252")
    document = collection.import_result(source, "native", register=False)
    with duckdb.connect(document["path"], read_only=True) as database:
        assert database.execute("SELECT c0,c1 FROM events").fetchall() == [("0007", "Été")]


def test_archive_reader_cannot_replace_an_already_recorded_source_hash(tmp_path):
    source = tmp_path / "capture.zip"
    with zipfile.ZipFile(source, "w") as bundle:
        bundle.writestr("data.csv", "Name,Value\nfirst,01\n")
    entry = {
        "path": str(source),
        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "size": source.stat().st_size,
    }
    expected = entry.copy()
    # A normal update to a disposable source, before its recorded acquisition
    # copy is read. It must not be mistaken for the already fingerprinted file.
    with zipfile.ZipFile(source, "w") as bundle:
        bundle.writestr("data.csv", "Name,Value\nsecond,02\n")
    collection = _collection(source, tmp_path)
    target = tmp_path / "decoded"
    with pytest.raises(ValueError, match="changed"):
        collection._read_archive(source, target, "capture.zip", archives.ExtractionBudget(), entry)
    assert entry["sha256"] == expected["sha256"]
    assert entry["size"] == expected["size"]
    assert not target.exists() or not list(target.iterdir())


def test_unsupported_source_receipt_retains_fingerprint_for_later_read(tmp_path):
    source = tmp_path / "review.data"
    source.write_text("Ordinary initial record\n")
    collection = _collection(source, tmp_path)
    report = collection.parse()
    [receipt] = report["files"]
    assert receipt["status"] == "unsupported"
    assert receipt["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert receipt["size"] == source.stat().st_size
    source.write_text("A later version of the disposable record\n")
    with pytest.raises(ValueError, match="changé|changed"):
        collection.analyse_single(source, "text")
    assert not collection.report["documents"]


def test_manually_parsed_data_is_not_published_when_source_changes_during_read(
    tmp_path, monkeypatch
):
    source = tmp_path / "review.data"
    source.write_text("First independent record\nSecond record\n")
    expected = hashlib.sha256(source.read_bytes()).hexdigest()
    collection = _collection(source, tmp_path)
    collection.parse()
    read = textreader.write_csv

    def read_then_normal_edit(path, *args, **kwargs):
        result = read(path, *args, **kwargs)
        Path(path).write_text("An editor saved a new version after the read\n")
        return result

    monkeypatch.setattr(textreader, "write_csv", read_then_normal_edit)
    receipt = collection.analyse_single(source, "text")
    assert receipt["sha256"] == expected
    assert receipt["status"] in ("attention", "error")
    assert receipt["runs"][-1]["status"] == "error"
    assert not receipt["runs"][-1]["outputs"]
    assert not collection.report["documents"]


def test_automatic_read_retires_unverified_derived_outputs_if_source_changes(tmp_path, monkeypatch):
    source = tmp_path / "observations.csv"
    source.write_text("Host,Count\nLAB,0007\n")
    expected = hashlib.sha256(source.read_bytes()).hexdigest()
    collection = _collection(source, tmp_path)
    import_result = collection.import_result
    produced = []

    def import_then_normal_edit(*args, **kwargs):
        document = import_result(*args, **kwargs)
        produced.append(Path(document["path"]))
        source.write_text("Host,Count\nOTHER,0009\n")
        return document

    monkeypatch.setattr(collection, "import_result", import_then_normal_edit)
    report = collection.parse()
    [receipt] = report["files"]
    assert receipt["status"] == "error" and receipt["sha256"] == expected
    assert not report["documents"] and produced
    assert all(run["status"] == "error" and not run["outputs"] for run in receipt["runs"])
    assert all(not path.exists() for path in produced)


def test_successful_manual_read_replaces_obsolete_unrecognized_reason(tmp_path):
    source = tmp_path / "review.data"
    source.write_text("First independent observation\nSecond observation\n")
    collection = _collection(source, tmp_path)
    [entry] = collection.parse()["files"]
    assert entry["status"] == "unsupported" and entry["reason"]
    entry = collection.analyse_single(source, "text")
    assert entry["status"] == "complete" and not entry.get("reason")
    assert len(collection.report["documents"]) == 1


@pytest.mark.parametrize("changed", [False, True])
def test_cancelled_binary_inventory_can_be_restarted_with_all_original_rows(
    tmp_path, monkeypatch, changed
):
    source = tmp_path / "capture"
    source.mkdir()
    payloads = {"first.bin": b"\0\1\2", "second.bin": b"\0\2\3"}
    for name, content in payloads.items():
        (source / name).write_bytes(content)
    collection = _collection(source, tmp_path)
    collection.read_everything = True
    cancel = threading.Event()
    original = generic_files.inventory_row

    def stop_after_first(path, **kwargs):
        row = original(path, **kwargs)
        cancel.set()
        return row

    with monkeypatch.context() as patch:
        patch.setattr(generic_files, "inventory_row", stop_after_first)
        with cancellation_scope(cancel):
            receipt = collection.parse()
    assert receipt["status"] == "cancelled" and not receipt.get("inventory_complete")
    if changed:
        (source / "first.bin").write_bytes(b"\0\3\4\5")
    reopened = Collection.reopen(collection.output, collection.pack)
    result = reopened.parse(restart_inventory=True)
    assert result["status"] == "complete"
    [inventory] = result["documents"]
    with duckdb.connect(inventory["path"], read_only=True) as db:
        headers = inventory["source"]["headers"]
        columns = [f"c{headers.index(name)}" for name in ("Name", "SHA-256")]
        rows = db.execute("SELECT " + ",".join(columns) + " FROM events").fetchall()
    expected = {name: hashlib.sha256(content).hexdigest() for name, content in payloads.items()}
    if changed:
        [rejected] = [entry for entry in result["files"] if Path(entry["path"]).name == "first.bin"]
        assert rejected["status"] == "error" and rejected["sha256"] == expected["first.bin"]
        expected["first.bin"] = None
        assert (source / "first.bin").read_bytes() == b"\0\3\4\5"
    else:
        assert (source / "first.bin").read_bytes() == payloads["first.bin"]
    assert dict(rows) == expected
    assert (source / "second.bin").read_bytes() == payloads["second.bin"]
