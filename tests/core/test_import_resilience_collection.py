"""Collection receipts survive interrupted workers and ordinary storage failures."""

import errno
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
from fireblade.core.errors import cancellation_scope
from fireblade.core.import_index import load as read_index
from fireblade.core.import_journal import read as read_journal
from fireblade.core.settings import Settings


def collection(tmp_path, sources, *, threads=2, organization="files"):
    return Collection(
        sources,
        tmp_path / "work",
        ToolPack(tmp_path / "pack"),
        settings=Settings(threads=threads),
        organization=organization,
    )


def reopen(work):
    return Collection.reopen(work.output, work.pack, settings=work.settings)


def entry_for(report, source):
    return next(entry for entry in report["files"] if entry["path"] == str(source))


def values(report, header):
    result = []
    for doc in report["documents"]:
        case = Case(doc["path"], read_only=True)
        try:
            if header in case.headers:
                column = case.column(case.headers.index(header))
                result.extend(
                    row[0]
                    for row in case.db.execute(
                        f"SELECT {column} FROM events ORDER BY __row_id"
                    ).fetchall()
                )
        finally:
            case.close()
    return result


def test_parallel_stop_retains_fingerprint_before_replaying_changed_file(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_bytes(b"Marker\noriginal\n")
    b.write_bytes(b"Marker\nneighbor\n")
    digest = hashlib.sha256(a.read_bytes()).hexdigest()
    work = collection(tmp_path, [a, b])
    stop = threading.Event()
    work.emit_text = lambda text: stop.set() if text == "Chargement Fireblade : a.csv" else None
    with cancellation_scope(stop):
        assert work.parse()["status"] == "cancelled"
    retry = reopen(work)
    a.write_bytes(b"Marker\nreplaced\n")
    report = retry.resume()
    assert values(report, "Marker") == ["neighbor"]
    entry = entry_for(report, a)
    assert entry["status"] == "error" and entry["sha256"] == digest
    assert b.read_bytes() == b"Marker\nneighbor\n"


def test_replay_with_no_valid_grids_retires_stale_session(tmp_path):
    source = tmp_path / "record.csv"
    source.write_bytes(b"Marker\noriginal\n")
    work = collection(tmp_path, source)
    doc = work.parse()["documents"][0]
    session = work.output / "collection.fireblade-session"
    assert json.loads(session.read_text())["documents"][0]["path"] == doc["path"]
    Path(doc["path"]).unlink()
    source.write_bytes(b"Marker\nreplaced\n")
    report = reopen(work).resume()
    assert report["documents"] == []
    assert not session.exists()
    assert (
        entry_for(reopen(work).report, source)["sha256"]
        == hashlib.sha256(b"Marker\noriginal\n").hexdigest()
    )


@pytest.mark.parametrize("folder", [False, True], ids=["selected-file", "selected-folder"])
def test_disappeared_selection_is_reported_beside_readable_neighbor(tmp_path, folder):
    missing = tmp_path / "gone"
    if folder:
        missing.mkdir()
    else:
        missing.write_text("ordinary file")
    good = tmp_path / "records.csv"
    good.write_bytes(b"Marker\nneighbor\n")
    work = collection(tmp_path, [missing, good])
    missing.rename(tmp_path / "moved")
    work.parse()
    report = reopen(work).report
    assert values(report, "Marker") == ["neighbor"]
    assert report["summary"]["files"] == 2
    entry = entry_for(report, missing)
    assert entry["status"] == "error" and entry["reason"]


def test_parallel_case_distinct_databases_keep_their_own_wal(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    lower, upper = root / "case.db", root / "CASE.db"
    lower.touch()
    if upper.exists():
        pytest.skip("Case-sensitive filesystem required")
    live = tmp_path / "writer.sqlite"
    wal = root / "case.db-wal"
    with sqlite3.connect(live) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE evidence (Marker TEXT)")
        writer.execute("INSERT INTO evidence VALUES ('base')")
        writer.commit()
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        shutil.copyfile(live, lower)
        shutil.copyfile(live, upper)
        writer.execute("INSERT INTO evidence VALUES ('wal-only')")
        writer.commit()
        shutil.copyfile(live.with_name("writer.sqlite-wal"), wal)
    writer.close()
    snapshots = {
        path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (lower, upper, wal)
    }
    work = collection(tmp_path, [lower, upper])
    work.read_everything = True
    work.parse()
    report = reopen(work).report
    assert entry_for(report, upper)["companions"] == {}
    assert entry_for(report, lower)["companions"] == {str(wal): snapshots[wal]}
    assert [entry_for(report, path)["status"] for path in (lower, upper)] == [
        "complete",
        "complete",
    ]
    assert values(report, "Marker") == ["base", "wal-only", "base"]
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in snapshots} == snapshots


@pytest.mark.parametrize("operation", ["parse", "resume"])
@pytest.mark.parametrize("fault", [errno.ENOSPC, errno.EIO, errno.EACCES])
@pytest.mark.parametrize("filename", ["collection.json", "collection.fireblade-session"])
def test_unwritable_final_receipt_cannot_claim_durable_success(
    tmp_path, monkeypatch, operation, fault, filename
):
    source = tmp_path / "records.csv"
    source.write_bytes(b"Marker\noriginal\n")
    index = tmp_path / "index"
    work = collection(tmp_path, source)
    work.index_folder = index
    if operation == "resume":
        stop = threading.Event()
        work.emit_text = lambda text: stop.set() if text.startswith("Collecte :") else None
        with cancellation_scope(stop):
            assert work.parse()["status"] == "cancelled"
        work = Collection.reopen(work.output, work.pack, settings=work.settings, index_folder=index)
    replace = os.replace

    def fail_final_receipt(partial, target):
        if target == work.output / filename and work.report["status"] == "complete":
            raise OSError(fault, os.strerror(fault))
        return replace(partial, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_final_receipt)
        with pytest.raises(OSError) as exc:
            getattr(work, operation)()
    assert exc.value.errno == fault
    assert reopen(work).report["status"] != "complete"
    assert not list(work.output.glob("*.partial"))
    assert not read_index(index)
    journal = read_journal(work.output / "journal.jsonl")
    assert not any(
        event["kind"] == "operation.finished" and event["status"] == "complete" for event in journal
    )
    retry = Collection.reopen(work.output, work.pack, settings=work.settings, index_folder=index)
    assert values(retry.resume(), "Marker") == ["original"]
    assert (
        entry_for(reopen(retry).report, source)["sha256"]
        == hashlib.sha256(source.read_bytes()).hexdigest()
    )
    assert len(read_index(index)) == 1


@pytest.mark.parametrize("legacy", [False, True], ids=["current-receipt", "older-receipt"])
def test_cancelled_additional_reader_keeps_existing_annotated_analysis(tmp_path, legacy):
    source = tmp_path / "records.csv"
    source.write_bytes(b"Marker\noriginal\n")
    work = collection(tmp_path, source)
    doc = work.parse()["documents"][0]
    case = Case(doc["path"])
    try:
        case.bookmark(1, "checked original", 0)
    finally:
        case.close()
    stop = threading.Event()
    work.emit_text = lambda text: stop.set() if text.startswith("Chargement Fireblade :") else None
    from fireblade.core.errors import OperationCancelled

    with cancellation_scope(stop), pytest.raises(OperationCancelled):
        work.analyse_single(source, "text")
    if legacy:
        receipt = work.output / "collection.json"
        data = json.loads(receipt.read_text())
        data["files"][0]["status"] = "cancelled"
        data["files"][0]["runs"][-1].pop("reason", None)
        receipt.write_text(json.dumps(data))
    retry = reopen(work)
    report = retry.resume()
    assert values(report, "Marker") == ["original"]
    assert [item["path"] for item in report["documents"]] == [doc["path"]]
    entry = entry_for(reopen(work).report, source)
    assert [run["status"] for run in entry["runs"]] == ["complete", "cancelled"]
    case = Case(doc["path"], read_only=True)
    try:
        assert case.db.execute("SELECT * FROM bookmarks").fetchall() == [(1, 0, "checked original")]
    finally:
        case.close()


@pytest.mark.parametrize("layout", ["artifacts", "combined"])
def test_resume_after_organized_checkpoint_keeps_annotated_grid(tmp_path, layout):
    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    first.write_bytes(b"Marker\nfirst\n")
    second.write_bytes(b"Marker\nsecond\n")
    work = collection(tmp_path, [first, second], organization=layout)
    stop = threading.Event()
    work.emit_text = lambda text: stop.set() if text.endswith("Grid ready") else None
    with cancellation_scope(stop):
        assert work.parse()["status"] == "cancelled"
    retry = reopen(work)
    doc = retry.report["documents"][0]
    case = Case(doc["path"])
    try:
        column = case.headers.index("Marker")
        case.bookmark(2, "second source", column)
    finally:
        case.close()
    report = retry.resume()
    assert values(report, "Marker") == ["first", "second"]
    case = Case(report["documents"][0]["path"], read_only=True)
    try:
        assert case.db.execute("SELECT * FROM bookmarks").fetchall() == [
            (2, column, "second source")
        ]
    finally:
        case.close()


def test_many_file_workers_deduplicate_only_equivalent_interpretations(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    snapshots = {}
    for number in range(6):
        label = f"{number:03}"
        for suffix, payload in (
            ("json", f'{{"Marker":"json-{label}"}}\n'),
            ("copy.json", f'{{"Marker":"json-{label}"}}\n'),
            ("md", f'{{"Marker":"json-{label}"}}\n'),
            ("csv", f"Marker\ncsv-{label}\n"),
        ):
            path = root / f"{label}.{suffix}"
            path.write_bytes(payload.encode("ascii"))
            snapshots[path] = hashlib.sha256(path.read_bytes()).hexdigest()
    work = collection(tmp_path, root, threads=4)
    work.read_everything = True
    work.parse()
    report = reopen(work).report
    assert report["summary"] == {"files": 24, "analyses": 18, "complete": 18, "duplicate": 6}
    assert sorted(values(report, "Marker")) == [
        f"{family}-{n:03}" for family in ("csv", "json") for n in range(6)
    ]
    assert sorted(values(report, "Text")) == [f'{{"Marker":"json-{n:03}"}}' for n in range(6)]
    for path, digest in snapshots.items():
        assert (
            entry_for(report, path)["sha256"]
            == digest
            == hashlib.sha256(path.read_bytes()).hexdigest()
        )


def test_index_deduplicates_equivalent_structured_text_suffixes(tmp_path):
    data = b"Name|Badge\nAda|001\nBen|002\n"
    markdown, text = tmp_path / "literal.md", tmp_path / "roster.txt"
    for path in (markdown, text):
        path.write_bytes(data)
    index = tmp_path / "index"
    for path, name in ((markdown, "first"), (text, "second")):
        work = Collection(path, tmp_path / name, ToolPack(tmp_path / "pack"), index_folder=index)
        work.read_everything = True
        report = work.parse()
        if path == markdown:
            assert values(report, "Text") == ["Name|Badge", "Ada|001", "Ben|002"]
            assert values(report, "Badge") == [None, "001", "002"]
        else:
            assert entry_for(report, path)["status"] == "duplicate"
            assert not report["documents"]
        assert entry_for(report, path)["sha256"] == hashlib.sha256(data).hexdigest()
    assert len(read_index(index)) == 1


@pytest.mark.parametrize(
    "directory",
    [
        "region=north",
        "intake [12]",
        pytest.param(
            r"Site\North[1]", marks=pytest.mark.skipif(os.name != "posix", reason="POSIX filename")
        ),
    ],
)
def test_wide_combined_grid_reopens_from_literal_case_directory(tmp_path, monkeypatch, directory):
    from fireblade.core import collection_organization

    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    first.write_bytes(b"Marker\n001\n")
    second.write_bytes(b"Other\n002\n")
    work = collection(tmp_path / directory, [first, second], organization="combined")
    monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
    report = work.parse()
    assert report["status"] == "complete"
    persisted = reopen(work).report
    assert len(persisted["documents"]) == 1
    assert values(persisted, "Marker") == ["001", None]
    assert values(persisted, "Other") == [None, "002"]


@pytest.mark.parametrize("damage", ["switched-analysis", "missing-row", "missing-final-row"])
def test_dense_merge_refuses_inconsistent_original_grid(tmp_path, damage):
    from fireblade.core.collection_organization import organize

    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    first.write_bytes(b"Marker\none\ntwo\n")
    second.write_bytes(b"Marker\nthree\nfour\n")
    work = collection(tmp_path, [first, second])
    originals = work.parse()["documents"]
    if damage == "switched-analysis":
        shutil.copyfile(originals[1]["path"], originals[0]["path"])
    else:
        case = Case(originals[0]["path"])
        try:
            case.db.execute(
                "DELETE FROM events WHERE __row_id=?", [1 if damage == "missing-row" else 2]
            )
        finally:
            case.close()
    work.report["organization"] = "combined"
    with pytest.raises(ValueError):
        organize(work)
    assert work.report["documents"] == originals
    assert not list((work.output / "results").glob("organisation-*"))
    assert [first.read_bytes(), second.read_bytes()] == [
        b"Marker\none\ntwo\n",
        b"Marker\nthree\nfour\n",
    ]


def test_failed_merged_metadata_write_retires_only_staged_analysis(tmp_path, monkeypatch):
    from fireblade.core import collection_organization

    source = tmp_path / "records.csv"
    source.write_bytes(b"Marker\n001\n")
    work = collection(tmp_path, source)
    originals = work.parse()["documents"]
    analyses = work.output / "analyses"
    before = set(analyses.glob("*.timeline"))
    work.report["organization"] = "combined"

    def open_case(path, **options):
        if not options.get("read_only") and Path(path) not in before:
            raise OSError(errno.ENOSPC, "Synthetic merged metadata write failure")
        return Case(path, **options)

    with monkeypatch.context() as patch:
        patch.setattr(collection_organization, "Case", open_case)
        with pytest.raises(OSError):
            collection_organization.organize(work)
    assert set(analyses.glob("*.timeline")) == before
    assert not list((work.output / "results").glob("organisation-*"))
    assert work.report["documents"] == originals and values(work.report, "Marker") == ["001"]


@pytest.mark.parametrize("interrupt", [False, True], ids=["direct-repair", "retry-after-eio"])
def test_recovering_one_missing_sqlite_table_keeps_sibling_annotations(
    tmp_path, monkeypatch, interrupt
):
    source = tmp_path / "records.sqlite"
    writer = sqlite3.connect(source)
    try:
        for table, field, value in (("badges", "Badge", "001"), ("people", "Name", "Ada")):
            writer.execute(f"CREATE TABLE {table} ({field} TEXT)")
            writer.execute(f"INSERT INTO {table} VALUES (?)", [value])
        writer.commit()
    finally:
        writer.close()
    work = collection(tmp_path, source)
    work.read_everything = True
    report = work.parse()
    docs = {doc["source"]["reader_table"]: doc for doc in report["documents"]}
    case = Case(docs["people"]["path"])
    try:
        case.bookmark(1, "verified name", 0)
    finally:
        case.close()
    Path(docs["badges"]["path"]).unlink()
    retry = reopen(work)
    if interrupt:
        original = Path.open

        def read_table(path, mode="r", *args, **kwargs):
            if path.name == "000-badges.csv" and "r" in mode:
                raise OSError(errno.EIO, "Synthetic table read failure")
            return original(path, mode, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", read_table)
            interrupted = retry.resume()
        assert values(interrupted, "Name") == ["Ada"]
        retry = reopen(work)
        assert retry.resumable() == 1
    report = retry.resume()
    assert values(report, "Badge") == ["001"]
    assert values(report, "Name") == ["Ada"]
    assert len(report["documents"]) == 2
    [people] = [doc for doc in report["documents"] if doc["source"]["reader_table"] == "people"]
    case = Case(people["path"], read_only=True)
    try:
        assert case.db.execute("SELECT * FROM bookmarks").fetchall() == [(1, 0, "verified name")]
    finally:
        case.close()
    assert people["path"] == docs["people"]["path"]
    assert [doc["source"]["reader_table"] for doc in report["documents"]] == ["badges", "people"]


def test_replay_preserves_missing_explicit_reader_receipt(tmp_path):
    source = tmp_path / "records.csv"
    source.write_bytes(b"Marker\noriginal\n")
    work = collection(tmp_path, source)
    native = work.parse()["documents"][0]
    entry = work.analyse_single(source, "text", encoding="utf-8")
    manual = entry["runs"][-1]
    Path(manual["outputs"][0]["analysis"]).unlink()
    for _ in range(2):
        retry = reopen(work)
        report = retry.resume()
        record = entry_for(reopen(work).report, source)
        assert record["status"] == "attention" and retry.resumable() == 1
        assert record["reason"] and manual in record["runs"]
        assert [doc["path"] for doc in report["documents"]] == [native["path"]]
        assert values(report, "Marker") == ["original"]


def test_partial_automatic_replay_keeps_missing_table_receipt(tmp_path, monkeypatch):
    from fireblade.core import generic_files

    source = tmp_path / "records.db"
    writer = sqlite3.connect(source)
    try:
        for name in ("badges", "people"):
            writer.execute(f"CREATE TABLE {name} (Marker TEXT)")
            writer.execute(f"INSERT INTO {name} VALUES (?)", [name])
        writer.commit()
    finally:
        writer.close()
    work = collection(tmp_path, source)
    work.read_everything = True
    docs = work.parse()["documents"]
    missing = next(doc for doc in docs if doc["source"]["reader_table"] == "badges")
    Path(missing["path"]).unlink()
    original = generic_files.parse

    def partial(*args, **kwargs):
        result = original(*args, **kwargs)
        result["outputs"] = [out for out in result["outputs"] if out["table"] == "people"]
        return result

    with monkeypatch.context() as patch:
        patch.setattr(generic_files, "parse", partial)
        retry = reopen(work)
        report = retry.resume()
        assert entry_for(report, source)["status"] == "attention" and retry.resumable() == 1
        assert values(report, "Marker") == ["people"]
        assert any(
            out["analysis"] == missing["path"]
            for run in entry_for(reopen(work).report, source)["runs"]
            for out in run["outputs"]
        )
    report = reopen(work).resume()
    assert values(report, "Marker") == ["badges", "people"] and reopen(work).resumable() == 0


@pytest.mark.parametrize("separate", [False, True], ids=["parallel-workers", "case-index"])
def test_same_array_bytes_keep_json_and_json_lines_interpretations(tmp_path, separate):
    data = b'[{"id":"0001"},{"id":1.2300e+4}]\n'
    sources = [tmp_path / name for name in ("records.json", "records.JSONL", "copy.jsonl")]
    for source in sources:
        source.write_bytes(data)
    groups = [[source] for source in reversed(sources)] if separate else [sources]
    statuses, docs = [], []
    for number, group in enumerate(groups):
        work = Collection(
            group,
            tmp_path / f"case-{number}",
            ToolPack(tmp_path / "pack"),
            settings=Settings(threads=3),
            index_folder=tmp_path / "index",
        )
        work.read_everything = True
        work.parse()
        report = reopen(work).report
        for entry in report["files"]:
            assert entry["sha256"] == hashlib.sha256(data).hexdigest()
            statuses.append(entry["status"])
        docs.extend(report["documents"])
    assert sorted(statuses) == ["complete", "complete", "duplicate"]
    assert values({"documents": docs}, "id") == ["0001", "1.2300e+4"]
    assert values({"documents": docs}, "[0].id") == ["0001"]
    assert values({"documents": docs}, "[1].id") == ["1.2300e+4"]
    assert sorted(doc["source"]["rows"] for doc in docs) == [1, 2]


@pytest.mark.parametrize("selection", ["with-owner", "alone", "ambiguous-owner", "other-format"])
def test_inventory_only_suppresses_owned_sqlite_companions(tmp_path, selection):
    root = tmp_path / "intake"
    root.mkdir()
    live = tmp_path / "writer.sqlite"
    owner = root / "case.db"
    wal = root / "case.db-wal"
    shm = root / "case.db-shm"
    writer = sqlite3.connect(live)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE evidence (Marker TEXT)")
        writer.commit()
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("INSERT INTO evidence VALUES ('committed')")
        writer.commit()
        for src, dst in (
            (live, owner),
            (Path(str(live) + "-wal"), wal),
            (Path(str(live) + "-shm"), shm),
        ):
            shutil.copyfile(src, dst)
    finally:
        writer.close()
    sources = [wal, shm, owner]
    if selection == "alone":
        sources = [wal, shm]
    elif selection == "ambiguous-owner":
        upper = root / "CASE.db"
        if upper.exists():
            pytest.skip("Case-sensitive filesystem required")
        shutil.copyfile(owner, upper)
        wal = wal.rename(root / "CaSe.db-wal")
        sources = [wal, owner, upper]
    elif selection == "other-format":
        # A standalone database can itself have a sidecar-looking filename.
        wal.unlink()
        with sqlite3.connect(wal) as conn:
            conn.execute("CREATE TABLE numbers (Badge TEXT)")
            conn.execute("INSERT INTO numbers VALUES ('002')")
        conn.close()
        sources = [owner, wal]
    snapshots = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}
    work = collection(tmp_path, sources)
    work.read_everything = True
    work.parse()
    report = reopen(work).report
    if selection == "with-owner":
        assert values(report, "Marker") == ["committed"]
        for path in (wal, shm):
            assert entry_for(report, path)["status"] == "companion"
            assert entry_for(report, owner)["companions"][str(path)] == snapshots[path]
        assert len(report["documents"]) == 1
    elif selection == "other-format":
        assert values(report, "Badge") == ["002"]
        assert entry_for(report, wal)["status"] == "complete"
    else:
        assert entry_for(report, wal)["status"] != "companion"
        assert snapshots[wal] in values(report, "SHA-256")
    assert all(
        entry_for(report, path)["sha256"] == digest == hashlib.sha256(path.read_bytes()).hexdigest()
        for path, digest in snapshots.items()
    )


@pytest.mark.parametrize("persisted", [False, True], ids=["uncommitted", "persisted"])
def test_rollback_journal_receipt_remains_visible_without_a_separate_grid(tmp_path, persisted):
    live = tmp_path / "live.db"
    root = tmp_path / "evidence"
    root.mkdir()
    owner, journal = root / "store.db", root / "store.db-journal"
    writer = sqlite3.connect(live)
    try:
        if persisted:
            writer.execute("PRAGMA journal_mode=PERSIST")
        writer.execute("CREATE TABLE evidence (Marker TEXT)")
        writer.execute("INSERT INTO evidence VALUES ('before')")
        writer.commit()
        writer.execute("UPDATE evidence SET Marker='updated'")
        if persisted:
            writer.commit()
        shutil.copyfile(live, owner)
        shutil.copyfile(Path(str(live) + "-journal"), journal)
    finally:
        writer.close()
    work = collection(tmp_path, [owner, journal])
    work.read_everything = True
    work.parse()
    report = reopen(work).report
    assert values(report, "Marker") == ["updated" if persisted else "before"]
    assert entry_for(report, journal)["status"] == "companion"
    assert (
        entry_for(report, owner)["companions"][str(journal)]
        == hashlib.sha256(journal.read_bytes()).hexdigest()
    )
    assert len(report["documents"]) == 1
