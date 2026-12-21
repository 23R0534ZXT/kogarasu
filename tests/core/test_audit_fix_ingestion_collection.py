"""Regression checks for independent source identity, recovery and inventory."""

import hashlib
import json
import os
import shutil
import sqlite3
import threading
from pathlib import Path

import pytest

from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.import_index import load as read_index
from fireblade.core.import_journal import read as read_journal
from fireblade.core.settings import Settings


def collection(tmp_path, source, name="work", *, host=True, threads=1, **options):
    result = Collection(
        source,
        tmp_path / name,
        ToolPack(tmp_path / "pack"),
        settings=Settings(threads=threads),
        **options,
    )
    result.read_everything = host
    return result


def markers(report, field="Marker"):
    results = []
    for document in report["documents"]:
        case = Case(document["path"])
        try:
            if field in case.headers:
                column = case.column(list(case.headers).index(field))
                results.extend(
                    row[0]
                    for row in case.db.execute(
                        f"SELECT {column} FROM events ORDER BY __row_id"
                    ).fetchall()
                )
        finally:
            case.close()
    return results


def entry_for(report, path):
    return next(item for item in report["files"] if item["path"] == str(path))


def sqlite_acquisition(folder, value):
    folder.mkdir()
    source = folder / "evidence.sqlite"
    live = folder / "writer.sqlite"
    connection = sqlite3.connect(live)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE records (Marker TEXT)")
        connection.commit()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute("INSERT INTO records VALUES (?)", (value,))
        connection.commit()
        shutil.copyfile(live, source)
        shutil.copyfile(live.with_name(live.name + "-wal"), source.with_name(source.name + "-wal"))
    finally:
        connection.close()
    live.unlink()
    return source


def test_distinct_sqlite_wals_are_separate_evidence(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    first = sqlite_acquisition(root / "a", "first")
    second = sqlite_acquisition(root / "b", "second")
    third = root / "c" / first.name
    third.parent.mkdir()
    for suffix in ("", "-wal"):
        shutil.copyfile(first.with_name(first.name + suffix), third.with_name(third.name + suffix))
    assert first.read_bytes() == second.read_bytes()
    assert (
        first.with_name(first.name + "-wal").read_bytes()
        != second.with_name(second.name + "-wal").read_bytes()
    )
    before = {item: item.read_bytes() for item in root.rglob("*") if item.is_file()}

    report = collection(tmp_path, root, index_folder=tmp_path / "index").parse()
    assert sorted(markers(report)) == ["first", "second"]
    assert entry_for(report, first)["status"] == "complete"
    assert entry_for(report, second)["status"] == "complete"
    assert entry_for(report, third)["status"] == "duplicate"
    wal = first.with_name(first.name + "-wal")
    assert (
        entry_for(report, first)["companions"][str(wal)] == hashlib.sha256(before[wal]).hexdigest()
    )
    assert {item: item.read_bytes() for item in before} == before
    # The persisted index also keeps the two distinct companion groups.
    retry = collection(tmp_path, root, "retry", index_folder=tmp_path / "index").parse()
    assert entry_for(retry, first)["status"] == "duplicate"
    assert entry_for(retry, second)["status"] == "duplicate"


def test_changed_wal_during_read_prevents_publication(tmp_path, monkeypatch):
    source = sqlite_acquisition(tmp_path / "first", "original")
    other = sqlite_acquisition(tmp_path / "second", "updated")
    wal = source.with_name(source.name + "-wal")
    from fireblade.core import generic_files

    original = generic_files.parse

    def changed(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if path == source:
            shutil.copyfile(other.with_name(other.name + "-wal"), wal)
        return result

    monkeypatch.setattr(generic_files, "parse", changed)
    report = collection(tmp_path, source).parse()
    entry = entry_for(report, source)
    assert entry["status"] == "error"
    assert entry.get("reason") or entry.get("error")
    assert not report["documents"]


def test_registry_companions_qualify_the_identity(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    root.mkdir()
    for folder, marker in ((root / "a", "first journal"), (root / "b", "second journal")):
        folder.mkdir()
        (folder / "hive.dat").write_bytes(b"regf" + b"sample" * 40)
        (folder / "hive.dat.LOG1").write_text(marker)
    pack = tmp_path / "pack"
    (pack / "RECmd").mkdir(parents=True)
    (pack / "RECmd" / "RECmd.dll").touch()
    (pack / "RECmd" / "BatchExamples").mkdir()
    (pack / "RECmd" / "BatchExamples" / "Kroll_Batch.reb").touch()
    (pack / "dotnet").mkdir()
    (pack / "dotnet" / ("dotnet.exe" if os.name == "nt" else "dotnet")).touch()

    # Only the external engine is doubled. It returns the ordinary reader CSV
    # reflecting the benign companion the command was invoked on.
    def read_companion(command, cwd, log, timeout=3600):
        hive = Path(command[command.index("-f") + 1])
        marker = hive.with_name(hive.name + ".LOG1").read_text()
        Path(log).write_text("Done")
        (Path(log).parent / "records.csv").write_text("Marker\n" + marker + "\n")

    monkeypatch.setattr("fireblade.core.collection.execute", read_companion)
    report = collection(tmp_path, root).parse()
    assert sorted(markers(report)) == ["first journal", "second journal"]
    assert all(
        entry_for(report, root / folder / "hive.dat")["status"] == "complete"
        for folder in ("a", "b")
    )


def test_failed_index_receipt_does_not_block_corrected_encoding(tmp_path):
    source = tmp_path / "notes.csv"
    source.write_bytes("Marker,Note\nRenée,bonjour\n".encode("cp1252"))
    options = {"index_folder": tmp_path / "index", "host": False}
    failed = collection(tmp_path, source, "failed", encoding="utf-8", **options).parse()
    assert not failed["documents"] and entry_for(failed, source)["status"] == "attention"
    corrected = collection(tmp_path, source, "corrected", encoding="cp1252", **options).parse()
    assert markers(corrected) == ["Renée"]
    assert entry_for(corrected, source)["status"] == "complete"
    repeat = collection(tmp_path, source, "repeat", encoding="cp1252", **options).parse()
    assert entry_for(repeat, source)["status"] == "duplicate"
    assert all(
        record["status"] == "complete" for record in read_index(options["index_folder"]).values()
    )


@pytest.mark.parametrize("threads", [1, 2])
def test_a_failed_first_duplicate_still_allows_a_successful_second_read(
    tmp_path, monkeypatch, threads
):
    root = tmp_path / "evidence"
    root.mkdir()
    for name in ("a.csv", "b.csv"):
        (root / name).write_text("Marker\nrecord\n")
    lock = threading.Lock()
    attempted = False
    original = Collection.import_result

    def fail_once(self, *args, **kwargs):
        nonlocal attempted
        with lock:
            fail = not attempted
            attempted = True
        if fail:
            raise ValueError("simulated ordinary parser failure")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Collection, "import_result", fail_once)
    report = collection(tmp_path, root, host=False, threads=threads).parse()
    assert markers(report) == ["record"]
    assert sorted(entry["status"] for entry in report["files"]) == ["attention", "complete"]


def test_inventory_permission_failure_does_not_hide_neighbor(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    root.mkdir()
    good, bad = root / "good.csv", root / "unreadable.md"
    good.write_text("Marker\nrecord\n")
    bad.write_text("notes")
    original = Path.open

    def open_file(path, *args, **kwargs):
        if path == bad:
            raise PermissionError("Synthetic permission failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    work = collection(tmp_path, root)
    report = work.parse()
    assert markers(report) == ["record"]
    assert entry_for(report, bad)["status"] in ("attention", "error")
    assert "permission failure" in (
        entry_for(report, bad).get("reason") or entry_for(report, bad).get("error")
    )
    assert Collection.reopen(work.output, work.pack).report["status"] == "complete"
    assert read_journal(work.output / "journal.jsonl")[-1]["kind"] == "operation.finished"


def test_inventory_read_failure_after_classification_is_not_complete(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    root.mkdir()
    source = root / "binary.dat"
    source.write_bytes(b"\x00\x01" * 32)
    from fireblade.core import generic_files

    original = generic_files.inventory_row

    def fail(path, **kwargs):
        if path == source:
            raise OSError("Synthetic late read failure")
        return original(path, **kwargs)

    monkeypatch.setattr(generic_files, "inventory_row", fail)
    report = collection(tmp_path, root).parse()
    entry = entry_for(report, source)
    assert entry["status"] in ("attention", "error")
    assert "read failure" in (entry.get("reason") or entry.get("error"))


def test_reconstruction_refuses_changed_source(tmp_path):
    source = tmp_path / "notes.csv"
    source.write_text("Marker\noriginal\n")
    work = collection(tmp_path, source)
    report = work.parse()
    original_hash = entry_for(report, source)["sha256"]
    Path(report["documents"][0]["path"]).unlink()
    source.write_text("Marker\nchanged\n")
    restored = Collection.reopen(work.output, work.pack, settings=Settings(threads=1))
    report = restored.resume()
    assert not report["documents"]
    entry = entry_for(report, source)
    assert entry["sha256"] == original_hash
    assert entry["status"] in ("attention", "error")
    assert entry.get("reason") or entry.get("error")


def test_reconstruction_refuses_changed_companion(tmp_path):
    source = sqlite_acquisition(tmp_path / "first", "original")
    other = sqlite_acquisition(tmp_path / "second", "changed")
    work = collection(tmp_path, source)
    report = work.parse()
    wal = source.with_name(source.name + "-wal")
    original_hash = hashlib.sha256(wal.read_bytes()).hexdigest()
    assert markers(report) == ["original"]
    Path(report["documents"][0]["path"]).unlink()
    shutil.copyfile(other.with_name(other.name + "-wal"), wal)
    restored = Collection.reopen(work.output, work.pack, settings=Settings(threads=1))
    restored.read_everything = True
    report = restored.resume()
    assert not report["documents"]
    entry = entry_for(report, source)
    assert entry["companions"][str(wal)] == original_hash
    assert entry["status"] in ("attention", "error")
    assert entry.get("error") or entry.get("reason")


@pytest.mark.skipif(os.name != "posix", reason="POSIX filenames are arbitrary bytes")
def test_non_utf8_filename_roundtrips_without_hiding_neighbor(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    legacy = root / os.fsdecode(b"notes-\xe9.md")
    escaped = root / r"notes-\udce9.md"
    legacy.write_text("legacy note")
    escaped.write_text("literal note")
    (root / "good.csv").write_text("Marker\nrecord\n")
    work = collection(tmp_path, root)
    report = work.parse()
    assert markers(report) == ["record"]
    assert sorted(markers(report, "Text")) == ["legacy note", "literal note"]
    reopened = Collection.reopen(work.output, work.pack).report
    assert entry_for(reopened, legacy)["status"] == "complete"
    assert os.fsencode(entry_for(reopened, legacy)["path"]) == os.fsencode(legacy)
    assert any(
        event.get("path") == str(legacy) for event in read_journal(work.output / "journal.jsonl")
    )
    labels = [doc["source"].get("label") for doc in reopened["documents"]]
    assert len(set(labels)) == 3


@pytest.mark.skipif(os.name != "posix", reason="POSIX filenames are arbitrary bytes")
@pytest.mark.parametrize("organization", ["artifacts", "combined"])
@pytest.mark.parametrize("threads", [1, 2])
def test_non_utf8_filename_joins_merged_grids_with_its_display_path(
    tmp_path, organization, threads
):
    # One undecodable name used to abort every family grid of the import:
    # its raw surrogate path could not be sent to DuckDB as a source value.
    root = tmp_path / "evidence"
    root.mkdir()
    legacy = root / os.fsdecode(b"table-\xff.csv")
    legacy.write_text("Marker\nlegacy\n")
    (root / "good.csv").write_text("Marker\nrecord\n")
    work = collection(tmp_path, root, threads=threads, organization=organization)
    report = work.parse()
    assert report["status"] == "complete"
    assert sorted(markers(report)) == ["legacy", "record"]
    assert len(report["raw_documents"]) == 2
    origins = set(markers(report, "Fichier source"))
    assert "[filesystem bytes] " + repr(os.fsencode(legacy)) in origins
    assert str(root / "good.csv") in origins
    assert entry_for(report, legacy)["status"] == "complete"


def test_multivolume_selections_are_read_even_without_shared_parent(tmp_path, monkeypatch):
    a, b = tmp_path / "first-volume", tmp_path / "second-volume"
    a.mkdir()
    b.mkdir()
    first, second = a / "notes.csv", b / "notes.csv"
    first.write_text("Marker\nfirst\n")
    second.write_text("Marker\nsecond\n")
    # Model Windows' commonpath ValueError, which leaves the first volume's folder
    # as the fallback display root; actual reads use only these temporary files.
    monkeypatch.setattr("fireblade.core.collection.common_root", lambda _: a)
    work = collection(tmp_path, [first, second])
    report = work.parse()
    assert sorted(markers(report)) == ["first", "second"]
    assert work.label_for(first) != work.label_for(second)
    assert entry_for(report, second)["status"] == "complete"


def test_legacy_failed_index_receipt_is_ignored(tmp_path):
    source = tmp_path / "notes.csv"
    source.write_text("Marker\nrecord\n")
    index = tmp_path / "index"
    index.mkdir()
    body = {
        "format": "fireblade-import-index",
        "version": 1,
        "files": {
            hashlib.sha256(source.read_bytes()).hexdigest(): {
                "path": str(source),
                "import_path": str(source),
                "collection": str(tmp_path / "failed"),
                "status": "attention",
            }
        },
    }
    (index / "import-index.json").write_text(json.dumps(body))
    report = collection(tmp_path, source, index_folder=index).parse()
    assert markers(report) == ["record"]
    assert entry_for(report, source)["status"] == "complete"


def test_prior_index_receipt_with_missing_analysis_can_be_read_again(tmp_path):
    source = tmp_path / "notes.csv"
    source.write_text("Marker\nrecord\n")
    index = tmp_path / "index"
    work = collection(tmp_path, source, index_folder=index)
    original = work.parse()
    Path(original["documents"][0]["path"]).unlink()
    retry = collection(tmp_path, source, "retry", index_folder=index).parse()
    assert entry_for(retry, source)["status"] == "complete"
    assert markers(retry) == ["record"]
    assert all(
        Path(path).is_file() for record in read_index(index).values() for path in record["analyses"]
    )


@pytest.mark.skipif(os.name != "posix", reason="POSIX filenames are arbitrary bytes")
@pytest.mark.parametrize("suffix", [b".txt", b".csv", b".log"])
def test_non_utf8_name_is_read_in_each_text_reader(tmp_path, suffix):
    source = tmp_path / os.fsdecode(b"legacy-\xe9" + suffix)
    if suffix == b".csv":
        source.write_text("Marker\nrecord\n")
        field, expected = "Marker", ["record"]
    elif suffix == b".log":
        source.write_text("Jan  1 12:00:00 host service[7]: normal note\n")
        field, expected = "Texte brut", ["Jan  1 12:00:00 host service[7]: normal note"]
    else:
        source.write_text("normal note\n")
        field, expected = "Text", ["normal note"]
    report = collection(tmp_path, source).parse()
    assert entry_for(report, source)["status"] == "complete"
    assert markers(report, field) == expected


def test_generic_reader_count_mismatch_is_visible_in_receipt(tmp_path, monkeypatch):
    source = tmp_path / "notes.md"
    source.write_text("first\nsecond\n")
    from fireblade.core import generic_files

    original = generic_files.parse

    def incorrect_count(*args, **kwargs):
        result = original(*args, **kwargs)
        result["outputs"][0]["rows"] = 3  # mock the ordinary boundary's row-count discrepancy
        return result

    monkeypatch.setattr(generic_files, "parse", incorrect_count)
    report = collection(tmp_path, source).parse()
    assert markers(report, "Text") == ["first", "second"]
    assert entry_for(report, source)["status"] == "attention"
    assert report["documents"][0]["verification"]["status"] == "mismatch"


def test_sqlite_companion_with_case_variant_name_is_retained(tmp_path):
    source = sqlite_acquisition(tmp_path / "evidence", "committed")
    wal = source.with_name(source.name + "-wal")
    variant = source.with_name(source.name + "-WAL")
    if wal == variant:
        pytest.skip("Filesystem already handles case-insensitive name")
    wal.rename(variant)
    report = collection(tmp_path, source).parse()
    assert markers(report) == ["committed"]
    assert (
        entry_for(report, source)["companions"][str(variant)]
        == hashlib.sha256(variant.read_bytes()).hexdigest()
    )


def test_cancelled_reconstruction_preflight_preserves_receipt(tmp_path):
    from fireblade.core.errors import cancellation_scope

    source = tmp_path / "notes.csv"
    source.write_text("Marker\nrecord\n")
    work = collection(tmp_path, source)
    report = work.parse()
    entry = entry_for(report, source)
    prior = json.loads(json.dumps(entry))
    Path(report["documents"][0]["path"]).unlink()
    stop = threading.Event()
    stop.set()
    with cancellation_scope(stop):
        result = work.resume()
    assert result["status"] == "cancelled"
    assert entry_for(result, source) == prior
    assert work.resumable() == 1


def test_atomic_receipt_writes_do_not_share_a_temporary_path(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from fireblade.core.collection import atomic_json

    target = tmp_path / "collection.json"
    original = Path.write_text
    barrier = threading.Barrier(2)

    def write(path, *args, **kwargs):
        # In the old single-name implementation both writers populated the
        # same .partial path before the first could rename it.
        result = original(path, *args, **kwargs)
        if path == target.with_name(target.name + ".partial"):
            barrier.wait(timeout=3)
        return result

    monkeypatch.setattr(Path, "write_text", write)
    with ThreadPoolExecutor(2) as executor:
        futures = [
            executor.submit(atomic_json, target, {"receipt": marker}) for marker in ("a", "b")
        ]
        for future in futures:
            future.result()
    assert json.loads(target.read_text()) in ({"receipt": "a"}, {"receipt": "b"})
    assert list(tmp_path.iterdir()) == [target]


def test_damaged_legacy_index_location_never_refuses_a_read(tmp_path):
    source = tmp_path / "notes.csv"
    source.write_text("Marker\nrecord\n")
    index = tmp_path / "index"
    index.mkdir()
    body = {
        "format": "fireblade-import-index",
        "version": 1,
        "files": {
            hashlib.sha256(source.read_bytes()).hexdigest(): {
                "path": str(source),
                "collection": ["invalid"],
                "status": "complete",
            }
        },
    }
    (index / "import-index.json").write_text(json.dumps(body))
    report = collection(tmp_path, source, index_folder=index).parse()
    assert markers(report) == ["record"]


def test_index_concurrent_updates_preserve_distinct_receipts(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from fireblade.core import import_index

    folder = tmp_path / "index"
    folder.mkdir()
    analyses = [tmp_path / name for name in ("a.timeline", "b.timeline")]
    for path in analyses:
        path.write_bytes(b"receipt output")
    original_load = import_index.load
    first_loaded, second_loaded, release_first, second_started = (
        threading.Event() for _ in range(4)
    )
    first_thread = []

    def load(path):
        data = original_load(path)
        if threading.get_ident() == first_thread[0]:
            first_loaded.set()
            assert release_first.wait(5)
        else:
            second_loaded.set()
        return data

    def update_first():
        first_thread.append(threading.get_ident())
        return import_index.update(
            folder, {"a": {"status": "complete", "analyses": [str(analyses[0])]}}
        )

    def update_second():
        second_started.set()
        return import_index.update(
            folder / ".", {"b": {"status": "complete", "analyses": [str(analyses[1])]}}
        )

    monkeypatch.setattr(import_index, "load", load)
    with ThreadPoolExecutor(2) as executor:
        first = executor.submit(update_first)
        try:
            assert first_loaded.wait(5)
            second = executor.submit(update_second)
            assert second_started.wait(5)
            # On the old unprotected merge, the second writer reads stale state
            # while the first writer is paused. With locking it cannot enter.
            second_loaded.wait(0.5)
        finally:
            release_first.set()
        assert first.result() == second.result() == 1
    assert set(original_load(folder)) == {"a", "b"}
    assert [path.name for path in folder.iterdir()] == ["import-index.json"]


def test_historical_analysis_without_recorded_digest_is_not_reconstructed(tmp_path):
    source = tmp_path / "notes.csv"
    source.write_text("Marker\noriginal\n")
    work = collection(tmp_path, source)
    report = work.parse()
    item = entry_for(report, source)
    # Model an older receipt with an analysis reference but missing SHA.
    item.pop("sha256")
    Path(report["documents"][0]["path"]).unlink()
    source.write_text("Marker\nchanged\n")
    work.save()
    restored = Collection.reopen(work.output, work.pack, settings=Settings(threads=1))
    report = restored.resume()
    assert not report["documents"]
    entry = entry_for(report, source)
    assert entry["status"] == "error"
    assert "fingerprint" in (entry.get("reason") or entry.get("error"))
    assert "sha256" not in entry and entry["runs"]


def test_never_read_cancelled_source_without_digest_can_resume(tmp_path):
    from fireblade.core.errors import cancellation_scope

    source = tmp_path / "notes.csv"
    source.write_text("Marker\nrecord\n")
    work = collection(tmp_path, source)
    stop = threading.Event()
    work.emit_text = lambda message: stop.set() if message.startswith("Collecte") else None
    with cancellation_scope(stop):
        result = work.parse()
    assert result["status"] == "cancelled"
    entry = entry_for(result, source)
    assert not entry.get("sha256") and not entry.get("runs")
    restored = Collection.reopen(work.output, work.pack, settings=Settings(threads=1))
    report = restored.resume()
    assert entry_for(report, source)["status"] == "complete"
    assert markers(report) == ["record"]
