"""Scaling contracts for large folder imports, independent of machine speed."""

import concurrent.futures
import csv
import hashlib
import json
import threading
from pathlib import Path

import pytest

from fireblade.core import generic_files
from fireblade.core.collection import Collection, ToolPack, atomic_json
from fireblade.core.errors import OperationCancelled, cancellation_scope
from fireblade.core.settings import Settings


def collection(tmp_path, threads=2):
    source = tmp_path / "source"
    source.mkdir()
    return Collection(
        source, tmp_path / "work", ToolPack(tmp_path / "pack"), Settings(threads=threads)
    )


def test_large_receipt_batches_preserve_every_record(tmp_path):
    target = tmp_path / "collection.json"
    receipt = {
        "format": "fireblade-collection",
        "files": [dict(path=f"Fichier №{index}", size=index, runs=[]) for index in range(1100)],
        "documents": [],
        "status": "complete",
    }
    atomic_json(target, receipt)
    assert json.loads(target.read_text(encoding="utf-8")) == receipt
    assert not list(tmp_path.glob("*.partial"))


def test_parallel_scheduler_bounds_pending_private_receipts(tmp_path, monkeypatch):
    work = collection(tmp_path)
    monkeypatch.setattr(work, "workers", lambda: 2)
    pending = [(Path(f"file-{i:04}"), dict(path=f"file-{i:04}")) for i in range(200)]
    outstanding = 0
    peak = 0
    merged = []

    class Future:
        def __init__(self, function, args):
            self.function, self.args = function, args

        def result(self):
            nonlocal outstanding
            outstanding -= 1
            return self.function(*self.args)

    class Executor:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def submit(self, function, *args):
            nonlocal outstanding, peak
            outstanding += 1
            peak = max(outstanding, peak)
            return Future(function, args)

    def parse(source, entry):
        entry["status"] = "complete"
        return []

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", Executor)
    monkeypatch.setattr(work, "_parse_entry", parse)
    monkeypatch.setattr(work, "_merge", lambda entry, docs: merged.append(entry["path"]))
    work._run_entries(pending)
    assert merged == [entry["path"] for _, entry in pending]
    assert all(entry["status"] == "complete" for _, entry in pending)
    assert outstanding == 0
    assert peak <= 8


@pytest.mark.parametrize("duplicate_size", [False, True])
def test_large_fresh_archive_member_can_start_early_but_is_merged_in_order(
    tmp_path, monkeypatch, duplicate_size
):
    work = collection(tmp_path)
    monkeypatch.setattr(work, "workers", lambda: 2)
    pending = []
    for i in range(20):
        source = work.root / f"part-{i:02}"
        size = 100 * 1024**2 if i == 17 or (duplicate_size and i == 18) else 1024
        pending.append((source, {"path": str(source), "size": size, "container": "archive"}))
    work._fresh_archive_roots[work.root] = ("archive", frozenset(p for p, _ in pending))
    observed = []
    merged = []
    big_started = threading.Event()

    def parse(source, entry):
        if source == pending[17][0]:
            big_started.set()
        if source == pending[0][0]:
            observed.append(big_started.wait(0.5))
        entry["status"] = "complete"
        return []

    monkeypatch.setattr(work, "_parse_entry", parse)
    monkeypatch.setattr(work, "_merge", lambda entry, docs: merged.append(entry["path"]))
    work._run_entries(pending)
    assert observed == [not duplicate_size]
    assert merged == [str(path) for path, _ in pending]
    assert all(entry["status"] == "complete" for _, entry in pending)


def test_early_archive_worker_is_accounted_for_when_cancelled_before_its_window(
    tmp_path, monkeypatch
):
    work = collection(tmp_path)
    monkeypatch.setattr(work, "workers", lambda: 2)
    pending = [
        (work.root / str(i), {"path": str(work.root / str(i)), "size": 500, "container": "zip"})
        for i in range(25)
    ]
    large, receipt = pending[-1]
    receipt["size"] = 100 * 1024**2
    work._fresh_archive_roots[work.root] = ("zip", frozenset(p for p, _ in pending))
    stop = threading.Event()
    large_started = threading.Event()

    def parse(source, entry):
        if source == large:
            entry["sha256"] = "retained identity"
            large_started.set()
            assert stop.wait(3)
            raise OperationCancelled()
        assert large_started.wait(3)
        stop.set()
        raise OperationCancelled()

    monkeypatch.setattr(work, "_parse_entry", parse)
    with cancellation_scope(stop), pytest.raises(OperationCancelled):
        work._run_entries(pending)
    assert receipt["status"] == "cancelled"
    assert receipt["sha256"] == "retained identity"


def test_memory_reservations_are_aggregate_and_cancellable(tmp_path):
    work = collection(tmp_path)
    work._import_memory_limit = 128
    stop = threading.Event()
    waiting = threading.Event()

    def reserve():
        with cancellation_scope(stop):
            waiting.set()
            with work._reserve_import_memory(64):
                pytest.fail("reservation exceeded the collection ceiling")

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        with work._reserve_import_memory(128):
            future = executor.submit(reserve)
            assert waiting.wait(2)
            assert not future.done()
            stop.set()
            with pytest.raises(OperationCancelled):
                future.result(timeout=2)
            assert work._import_memory_used == 128
    assert work._import_memory_used == 0
    with work._reserve_import_memory(64), work._reserve_import_memory(64):
        assert work._import_memory_used == 128


def test_inventory_weights_real_bytes_before_reading(tmp_path, monkeypatch):
    work = collection(tmp_path, threads=1)
    (work.root / "small.bin").write_bytes(b"a")
    (work.root / "large.bin").write_bytes(bytes(1024 * 1024))
    captured = []

    def process(pending):
        captured.extend(entry["size"] for _, entry in pending)

    monkeypatch.setattr(work, "_run_entries", process)
    work.parse()
    assert sorted(captured) == [1, 1024 * 1024]
    assert work.progress_state.total_weight == 1024 * 1024 + 1


def test_parallel_binary_inventory_keeps_order_and_hashes(tmp_path):
    paths = []
    digests = {}
    for index in range(23):
        path = tmp_path / f"file-{index:02}.bin"
        payload = bytes([index]) * (1000 + index)
        path.write_bytes(payload)
        paths.append(path)
        digests[str(path)] = hashlib.sha256(payload).hexdigest()
    observed = []
    target = tmp_path / "inventory.csv"
    assert generic_files.write_inventory(
        paths, target, workers=4, on_row=lambda path, row: observed.append(path)
    ) == len(paths)
    assert observed == paths
    with target.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["Path"] for row in rows] == list(map(str, paths))
    assert {row["Path"]: row["SHA-256"] for row in rows} == digests


def test_native_csv_reuses_initial_hash_and_keeps_final_verification(tmp_path, monkeypatch):
    from fireblade.core import collection as collection_module
    from fireblade.core import csv_chunks
    from fireblade.core.engine import Case
    from fireblade.core.models import View

    work = collection(tmp_path, threads=1)
    source = work.root / "evidence.csv"
    payload = b'Name,Value\n"record, with commas",007\n'
    source.write_bytes(payload)
    inspected = []
    verified = []
    original_inspect = csv_chunks.inspect_source
    original_hash = collection_module.sha256

    def inspect(path, *args):
        inspected.append(Path(path))
        return original_inspect(path, *args)

    def verify(path):
        verified.append(Path(path))
        return original_hash(path)

    monkeypatch.setattr(csv_chunks, "inspect_source", inspect)
    monkeypatch.setattr(collection_module, "sha256", verify)
    report = work.parse()
    [document] = report["documents"]
    assert inspected == [source]  # the engine did not re-read the initial SHA pass
    assert verified == [source]  # the collection still verifies its source after import
    assert document["source"]["sha256"] == hashlib.sha256(payload).hexdigest()
    case = Case(document["path"], read_only=True)
    try:
        assert case.page(View()) == [(1, "record, with commas", "007")]
    finally:
        case.close()


def test_csv_refuses_fingerprint_from_changed_source(tmp_path):
    from fireblade.core.csv_chunks import inspect_source
    from fireblade.core.engine import Case

    source = tmp_path / "evidence.csv"
    source.write_bytes(b"Name,Value\nold,007\n")
    fingerprint = inspect_source(source, None, lambda: None)
    source.write_bytes(b"Name,Value\nnew,008\n")
    case = Case(tmp_path / "target.timeline")
    try:
        with pytest.raises(ValueError, match="changé"):
            case.import_csv(source, source_fingerprint=fingerprint)
        assert not case.info
        assert not case.db.execute("SHOW TABLES").fetchall()
    finally:
        case.close()
