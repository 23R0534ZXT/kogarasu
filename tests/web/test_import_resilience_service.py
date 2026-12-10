"""Second-wave Host reliability contracts on ordinary disposable evidence.

These exercise independent bytes/rows, real import workers, and controlled
ordinary storage/transfer/commit failures rather than real storage saturation.
"""

import errno
import hashlib
import io
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
from fastapi import UploadFile
from fastapi.testclient import TestClient

from fireblade.core.collection import Collection
from fireblade.web.server import _store_upload, create_app
from fireblade.web.service import Library, ServiceError


@pytest.fixture
def host(tmp_path):
    library = Library(tmp_path / "cases", tools_root=tmp_path / "no-readers")
    identifier = library.create_case("Resilience case", "", "windows")["id"]
    try:
        yield library, identifier
    finally:
        library.close()


def _csv(path, token):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"Host,Count\n{token},000{len(token)}\n", encoding="utf-8")
    return path


def _finished(library, job):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = library.import_job(job)
        if state["finished"]:
            return state
        time.sleep(0.025)
    pytest.fail("Import did not reach a terminal state")


def _rows(library, identifier):
    result = []
    analyses = library.case(identifier)["analyses"]
    library.close_case(identifier)
    for item in analyses:
        with duckdb.connect(item["recorded_path"], read_only=True) as database:
            result.extend(database.execute("SELECT c0,c1 FROM events ORDER BY __row_id").fetchall())
    return sorted(result)


def _fingerprints(library, identifier):
    return {
        Path(file["path"]): file["sha256"]
        for receipt in library.imports(identifier, reader_details=True)["collections"]
        for file in receipt["files"]
        if file.get("sha256") and not file.get("generated")
    }


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_synchronous_import_has_same_space_preflight_as_background(
    host, tmp_path, monkeypatch, kind
):
    library, identifier = host
    old = _csv(tmp_path / "first.csv", "old")
    assert library.import_source(identifier, old)["analyses"] == 1
    folder = library.library.folder(identifier)
    before = {path.name for path in (folder / "collections").iterdir()}
    if kind == "csv":
        source = _csv(tmp_path / "next.csv", "next")
        run = library.import_source
    else:
        from openpyxl import Workbook

        source = tmp_path / "next.xlsx"
        book = Workbook()
        book.active.append(["Host", "Count"])
        book.active.append(["next", "0004"])
        book.save(source)
        book.close()
        run = library.import_table
    original = _sha(source)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=1024))
    with pytest.raises(ServiceError, match="Not enough free disk space"):
        run(identifier, source)
    assert {path.name for path in (folder / "collections").iterdir()} == before
    assert _rows(library, identifier) == [("old", "0003")]
    assert _sha(source) == original


def test_refused_multifile_upload_selection_does_not_leave_a_new_stage(host, monkeypatch):
    library, identifier = host
    evidence = library.library.folder(identifier) / "evidence"
    first = _csv(evidence / "north" / "data.csv", "north")
    second = _csv(evidence / "south" / "data.csv", "south")
    before = {
        path.relative_to(evidence): _sha(path) for path in evidence.rglob("*") if path.is_file()
    }
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=1))
    with pytest.raises(ServiceError, match="Not enough free disk space"):
        library.start_import_job(identifier, [str(first), str(second)])
    assert not list(evidence.glob("selection-*"))
    assert {
        path.relative_to(evidence): _sha(path) for path in evidence.rglob("*") if path.is_file()
    } == before
    assert not library.case(identifier)["analyses"]


def test_completed_upload_is_published_only_at_end_of_transfer(tmp_path):
    folder = tmp_path / "case"
    folder.mkdir()
    # Ordinary long text, spanning two copy blocks. A second reader must not see
    # an unfinished evidence file while the transfer is in progress.
    content = b"Host,Count\n" + b"LAB,0007\n" * 140000
    entered, release = threading.Event(), threading.Event()

    class DelayedStream(io.BytesIO):
        calls = 0

        def read(self, size=-1):
            self.calls += 1
            if self.calls == 2:
                entered.set()
                assert release.wait(15)
            return super().read(size)

    with ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(
            _store_upload, folder, UploadFile(DelayedStream(content), filename="events.csv")
        )
        try:
            assert entered.wait(15)
            assert not (folder / "evidence" / "events.csv").exists()
        finally:
            release.set()
        target = future.result(timeout=15)
    assert target.read_bytes() == content
    assert [p for p in (folder / "evidence").rglob("*") if p.is_file()] == [target]


def test_exact_folder_upload_retry_is_idempotent_but_different_bytes_remain_refused(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as client:
        identifier = (
            client.post("/api/cases", json={"name": "Retry folder"}).raise_for_status().json()["id"]
        )
        endpoint = f"/api/cases/{identifier}/upload-folder"
        payload = b"Host,Count\nLAB,0007\n"
        first = (
            client.post(
                endpoint,
                data={"relative": "capture/events.csv", "batch": "new"},
                files={"file": ("events.csv", payload)},
            )
            .raise_for_status()
            .json()
        )
        retried = client.post(
            endpoint,
            data={"relative": "capture/events.csv", "batch": first["batch"]},
            files={"file": ("events.csv", payload)},
        )
        assert retried.status_code == 200, retried.text
        assert retried.json() == first
        conflict = client.post(
            endpoint,
            data={"relative": "capture/events.csv", "batch": first["batch"]},
            files={"file": ("events.csv", b"Host,Count\nOTHER,0008\n")},
        )
        assert conflict.status_code == 409
        assert Path(first["path"]).read_bytes() == payload
        assert [p for p in Path(first["root"]).rglob("*") if p.is_file()] == [Path(first["path"])]


def test_final_atomic_publication_is_not_reported_as_a_successful_stop(host, tmp_path, monkeypatch):
    library, identifier = host
    source = _csv(tmp_path / "records.csv", "final")
    entered, release = threading.Event(), threading.Event()
    original = library.library.save

    def delayed_save(*args, **kwargs):
        entered.set()
        assert release.wait(15)
        return original(*args, **kwargs)

    monkeypatch.setattr(library.library, "save", delayed_save)
    job = library.start_import_job(identifier, source)["job"]
    try:
        assert entered.wait(15)
        stopped = library.cancel_import_job(job)
        assert stopped["cancelled"] is False, stopped
    finally:
        release.set()
    assert _finished(library, job)["status"] == "complete"
    assert _rows(library, identifier) == [("final", "0005")]


@pytest.mark.parametrize("same_case", [False, True])
def test_real_overlapping_workers_commit_to_the_correct_case_and_cancel_only_one(
    host, tmp_path, monkeypatch, same_case
):
    library, first_id = host
    second_id = (
        first_id if same_case else library.create_case("Independent case", "", "windows")["id"]
    )
    first = _csv(tmp_path / "slow" / "01.csv", "alpha")
    pending = _csv(tmp_path / "slow" / "02.csv", "beta")
    other = _csv(tmp_path / "quick" / "01.csv", "gamma")
    entered, release = threading.Event(), threading.Event()
    read = Collection._read_entry

    def pause_second(collection, source, entry):
        if source == pending:
            entered.set()
            assert release.wait(15)
        return read(collection, source, entry)

    monkeypatch.setattr(Collection, "_read_entry", pause_second)
    first_job = library.start_import_job(
        first_id, first.parent, organization="files", parsing_threads=1
    )["job"]
    try:
        assert entered.wait(15)
        other_job = library.start_import_job(
            second_id, other.parent, organization="files", parsing_threads=1
        )["job"]
        other_result = _finished(library, other_job)
        assert other_result["status"] == "complete", other_result
        assert library.import_job(first_job)["status"] == "running"
        assert library.cancel_import_job(first_job)["cancelled"]
    finally:
        release.set()
    stopped = _finished(library, first_job)
    assert stopped["status"] == "cancelled", stopped
    expected_first = [("alpha", "0005")] + ([("gamma", "0005")] if same_case else [])
    assert _rows(library, first_id) == expected_first
    if not same_case:
        assert _rows(library, second_id) == [("gamma", "0005")]
    receipts = library.imports(first_id, reader_details=True)["collections"]
    resumable = [receipt for receipt in receipts if receipt["resumable"]]
    assert len(resumable) == 1
    resume = library.resume_import_job(first_id, resumable[0]["name"])["job"]
    completed = _finished(library, resume)
    assert completed["status"] == "complete", completed
    assert _rows(library, first_id) == sorted(expected_first + [("beta", "0004")])
    assert all(
        _fingerprints(library, first_id).get(path) == _sha(path) for path in (first, pending)
    )
    if not same_case:
        assert _fingerprints(library, second_id) == {other: _sha(other)}


def test_repeated_standalone_names_keep_original_basename_and_independent_bytes(tmp_path):
    folder = tmp_path / "case"
    folder.mkdir()
    first = _store_upload(folder, UploadFile(io.BytesIO(b"Host\nnorth\n"), filename="events.csv"))
    second = _store_upload(folder, UploadFile(io.BytesIO(b"Host\nsouth\n"), filename="events.csv"))
    assert first != second and first.parent != second.parent
    assert first.name == second.name == "events.csv"
    assert first.read_bytes() == b"Host\nnorth\n"
    assert second.read_bytes() == b"Host\nsouth\n"


@pytest.mark.parametrize("reason", [errno.EIO, errno.ENOSPC, errno.EDQUOT])
def test_interrupted_upload_releases_only_its_unpublished_file(tmp_path, reason):
    folder = tmp_path / "case"
    folder.mkdir()
    old = _store_upload(folder, UploadFile(io.BytesIO(b"old\n"), filename="events.csv"))

    class InterruptedStream(io.BytesIO):
        calls = 0

        def read(self, size=-1):
            self.calls += 1
            if self.calls == 2:
                raise OSError(reason, "synthetic transfer failure")
            return super().read(size)

    with pytest.raises(OSError) as failure:
        _store_upload(
            folder, UploadFile(InterruptedStream(b"Host\n" * 300000), filename="events.csv")
        )
    assert failure.value.errno == reason
    assert old.read_bytes() == b"old\n"
    assert [p for p in (folder / "evidence").rglob("*") if p.is_file()] == [old]
    assert not list((folder / ".upload-staging").glob("*"))
    retried = _store_upload(folder, UploadFile(io.BytesIO(b"new\n"), filename="events.csv"))
    assert retried != old and retried.name == old.name and retried.read_bytes() == b"new\n"


def test_upload_publication_on_a_filesystem_without_hardlinks(tmp_path, monkeypatch):
    import os

    folder = tmp_path / "case"
    folder.mkdir()

    def no_links(*_args, **_kwargs):
        raise OSError(errno.EOPNOTSUPP, "Filesystem does not provide hard links")

    monkeypatch.setattr(os, "link", no_links)
    content = b"Host,Count\nalpha,007\n"
    first = _store_upload(
        folder, UploadFile(io.BytesIO(content), filename="a.csv"), relative="capture/a.csv"
    )
    assert first.read_bytes() == content
    same = _store_upload(
        folder, UploadFile(io.BytesIO(content), filename="a.csv"), relative="capture/a.csv"
    )
    assert same == first
    assert not list((folder / ".upload-staging").glob("*"))


def test_package_export_refuses_a_live_import_snapshot(host, tmp_path, monkeypatch):
    library, identifier = host
    committed = _csv(tmp_path / "committed.csv", "before")
    assert library.import_source(identifier, committed)["analyses"] == 1
    source = _csv(tmp_path / "ongoing" / "records.csv", "after")
    entered, release = threading.Event(), threading.Event()
    read = Collection._read_entry

    def paused(collection, path, entry):
        if path == source:
            entered.set()
            assert release.wait(15)
        return read(collection, path, entry)

    monkeypatch.setattr(Collection, "_read_entry", paused)
    job = library.start_import_job(identifier, source)["job"]
    try:
        assert entered.wait(15)
        with pytest.raises(ServiceError, match="running operation"):
            library.export_package(identifier)
    finally:
        release.set()
    assert _finished(library, job)["status"] == "complete"
    assert _rows(library, identifier) == [("after", "0005"), ("before", "0006")]
    assert library.export_package(identifier)["bytes"] > 0


def test_incomplete_transfer_workfile_is_never_included_in_a_portable_case(host, tmp_path):
    import zipfile

    library, identifier = host
    source = _csv(tmp_path / "original.csv", "record")
    library.import_source(identifier, source)
    case_folder = library.library.folder(identifier)
    pending = case_folder / ".upload-staging" / "upload-interrupted.partial"
    pending.parent.mkdir()
    pending.write_bytes(b"ordinary incomplete file transfer")
    library.export_package(identifier)
    with zipfile.ZipFile(library.package_file(identifier)) as package:
        assert not any(".upload-staging" in member for member in package.namelist())
    assert pending.read_bytes() == b"ordinary incomplete file transfer"


def test_retry_publication_failure_is_visible_and_can_be_replayed_without_rereading(
    host, tmp_path, monkeypatch
):
    library, identifier = host
    source = _csv(tmp_path / "original.csv", "record")
    first = _finished(library, library.start_import_job(identifier, source)["job"])
    assert first["status"] == "complete", first
    [receipt] = library.imports(identifier)["collections"]
    name = receipt["name"]
    original = library.library.save
    original_read = Collection.analyse_single
    reads = []

    def observed_read(*args, **kwargs):
        reads.append(1)
        return original_read(*args, **kwargs)

    def interrupted(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "Synthetic case catalogue is full")

    monkeypatch.setattr(Collection, "analyse_single", observed_read)
    with monkeypatch.context() as patch:
        patch.setattr(library.library, "save", interrupted)
        with pytest.raises(ServiceError, match="could not be added to the case"):
            library.retry_file(identifier, name, str(source), "text")
        assert library.case(identifier)["analysis_count"] == 1
        [failed] = library.imports(identifier)["collections"]
        assert failed["publication_pending"] and failed["resumable"], failed
        assert failed["publication_error"]
    assert library.library.save == original
    completed = _finished(library, library.resume_import_job(identifier, name)["job"])
    assert completed["status"] == "complete", completed
    assert completed["result"]["analyses"] == 1
    assert library.case(identifier)["analysis_count"] == 2
    [final] = library.imports(identifier, reader_details=True)["collections"]
    assert not final["resumable"] and not final["publication_pending"]
    assert len(reads) == 1 and final["files"][0]["sha256"] == _sha(source)
    with pytest.raises(ServiceError, match="cannot be resumed"):
        library.resume_import_job(identifier, name)


def test_v2_image_receipt_cannot_be_reinterpreted_as_a_new_sparse_partition_slot(tmp_path):
    from fireblade.core import case_workspace as ws
    from tests.core.test_disk import LOG, fat_image, two_partition_image

    volume = fat_image(tmp_path / "volume.img").read_bytes()
    # A normal MBR with an unformatted first partition, an unused second slot,
    # and a valid filesystem in the third table slot.
    source = two_partition_image(tmp_path / "sparse.raw", (b"\0" * len(volume), volume))
    raw = bytearray(source.read_bytes())
    raw[478:494] = raw[462:478]
    raw[462:478] = b"\0" * 16
    source.write_bytes(raw)
    before = _sha(source)
    with TestClient(create_app(tmp_path / "cases")) as client:
        identifier = (
            client.post("/api/cases", json={"name": "Partition receipt"})
            .raise_for_status()
            .json()["id"]
        )
        base = f"/api/cases/{identifier}/disk-images"
        image = client.post(base, json={"source": str(source)}).raise_for_status().json()
        assert [part["index"] for part in image["partitions"]] == [3]
        folder = tmp_path / "cases" / identifier

        def old_layout(data):
            [stored] = data["disk_images"]
            stored["partition_schema"] = 2
            stored["partitions"][0]["index"] = 1

        ws.mutate(folder, old_layout)
        rejected = client.get(
            base + f"/{image['id']}/preview", params={"partition": 3, "path": "/VAR/LOG/AUTH.LOG"}
        )
        assert rejected.status_code == 400 and "Register the image again" in rejected.text, (
            rejected.text
        )
        replacement = client.post(base, json={"source": str(source)}).raise_for_status().json()
        assert replacement["id"] != image["id"]
        preview = (
            client.get(
                base + f"/{replacement['id']}/preview",
                params={"partition": 3, "path": "/VAR/LOG/AUTH.LOG"},
            )
            .raise_for_status()
            .json()
        )
        assert preview["content"].encode() == LOG
        assert _sha(source) == before


def test_space_estimate_for_single_database_counts_its_actual_companions_once(host, tmp_path):
    import sqlite3

    library, identifier = host
    source = tmp_path / "observations.sqlite"
    with sqlite3.connect(source) as database:
        assert database.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        database.execute("CREATE TABLE observations (Host text)")
        database.execute("INSERT INTO observations VALUES ('LAB')")
        database.commit()
        companions = [source.with_name(source.name + suffix) for suffix in ("-wal", "-shm")]
        expected = sum(path.stat().st_size for path in [source, *companions])
        info = library.check_room(identifier, source)
        assert (info["size"], info["files"]) == (expected, 3)
        together = library.check_room(identifier, [source, *companions])
        assert (together["size"], together["files"]) == (expected, 3)


def test_commit_marker_failure_reports_the_already_published_analysis(host, tmp_path, monkeypatch):
    from fireblade.web import service

    library, identifier = host
    source = _csv(tmp_path / "verified.csv", "committed")
    write = service.atomic_json

    def failed_marker(path, value):
        if Path(path).name == ".host-published.json":
            raise OSError(errno.ENOSPC, "Synthetic completion marker write failure")
        return write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(service, "atomic_json", failed_marker)
        outcome = _finished(library, library.start_import_job(identifier, source)["job"])
    assert outcome["status"] == "complete_with_warnings", outcome
    assert outcome["result"]["analyses"] == 1 and "marker" in outcome["result"]["notice"]
    assert _rows(library, identifier) == [("committed", "0009")]
    [receipt] = library.imports(identifier)["collections"]
    assert receipt["resumable"]
    recovered = _finished(library, library.resume_import_job(identifier, receipt["name"])["job"])
    assert recovered["status"] == "complete" and recovered["result"]["analyses"] == 0
    assert _rows(library, identifier) == [("committed", "0009")]


def test_workbook_ready_before_catalogue_failure_can_be_published_without_source_reopen(
    host, tmp_path, monkeypatch
):
    from openpyxl import Workbook

    library, identifier = host
    source = tmp_path / "workbook.xlsx"
    book = Workbook()
    book.active.append(["Host", "Count"])
    book.active.append(["LAB", "0007"])
    book.save(source)
    book.close()
    source_hash = _sha(source)

    def interrupted(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "Synthetic catalogue failure")

    with monkeypatch.context() as patch:
        patch.setattr(library.library, "save", interrupted)
        outcome = _finished(library, library.start_import_job(identifier, source)["job"])
    assert outcome["status"] == "error" and "could not be added" in outcome["error"]
    assert not library.case(identifier)["analyses"]
    [receipt] = library.imports(identifier)["collections"]
    assert receipt["publication_pending"] and receipt["resumable"]
    # For a verified publication-only replay, the original may be temporarily
    # disconnected. No reader should be invoked again.
    source.rename(source.with_name("disconnected.xlsx"))
    recovered = _finished(library, library.resume_import_job(identifier, receipt["name"])["job"])
    assert recovered["status"] == "complete" and recovered["result"]["analyses"] == 1
    assert _rows(library, identifier) == [("LAB", "0007")]
    assert _sha(source.with_name("disconnected.xlsx")) == source_hash


def test_grouping_uploaded_files_does_not_separate_a_database_from_its_adjacent_wal(host):
    import sqlite3

    library, identifier = host
    evidence = library.library.folder(identifier) / "evidence"
    source = evidence / "capture" / "catalog.sqlite"
    source.parent.mkdir(parents=True)
    other = _csv(evidence / "notes" / "events.csv", "initial")
    with sqlite3.connect(source) as database:
        assert database.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        database.execute("CREATE TABLE observations (Host text, Count text)")
        database.execute("INSERT INTO observations VALUES ('base','0001')")
        database.commit()
        database.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        database.execute("INSERT INTO observations VALUES ('wal','0002')")
        database.commit()
        companions = [source.with_name(source.name + suffix) for suffix in ("-wal", "-shm")]
        before = {path: _sha(path) for path in [source, *companions, other]}
        outcome = _finished(
            library,
            library.start_import_job(identifier, [source, other], organization="files")["job"],
        )
        assert outcome["status"] == "complete", outcome
        assert _rows(library, identifier) == [
            ("base", "0001"),
            ("initial", "0007"),
            ("wal", "0002"),
        ]
        assert _fingerprints(library, identifier) == {source: before[source], other: before[other]}
        assert all(_sha(path) == digest for path, digest in before.items())


def test_many_small_files_get_a_realistic_working_space_warning(host, tmp_path, monkeypatch):
    library, identifier = host
    folder = tmp_path / "tiny-files"
    for number in range(40):
        _csv(folder / f"capture-{number:03}.csv", "LAB")
    size = sum(path.stat().st_size for path in folder.iterdir())
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(
            free=int(size * library.SPACE_WARN) + library.SPACE_MARGIN + 1024 * 1024
        ),
    )
    info = library.check_room(identifier, folder)
    assert info["size"] == size and info["files"] == 40 and info["status"] == "tight"


def test_mixed_folder_with_an_ordinary_incomplete_csv_is_not_an_unqualified_success(host, tmp_path):
    library, identifier = host
    good = _csv(tmp_path / "mixed" / "complete.csv", "valid")
    broken = good.with_name("unfinished.csv")
    broken.write_text('Host,Count\n"unfinished record\n', encoding="utf-8")
    before = {path: _sha(path) for path in (good, broken)}
    state = _finished(
        library, library.start_import_job(identifier, good.parent, organization="files")["job"]
    )
    assert state["status"] == "complete_with_warnings", state
    assert state["result"]["failed_files"] == 1 and state["result"]["read_files"] == 1
    assert _rows(library, identifier) == [("valid", "0005")]
    assert {path: _sha(path) for path in before} == before


def test_short_transfer_with_a_known_length_is_not_published(tmp_path):
    folder = tmp_path / "case"
    folder.mkdir()
    upload = UploadFile(io.BytesIO(b"Header\npartial\n"), filename="events.csv", size=40)
    with pytest.raises(OSError, match="Incomplete upload"):
        _store_upload(folder, upload)
    assert not (folder / "evidence" / "events.csv").exists()
    assert not list((folder / ".upload-staging").iterdir())


def test_completed_disk_read_can_recover_from_case_catalogue_failure(host, tmp_path, monkeypatch):
    from tests.core.test_disk import LOG

    library, identifier = host
    source = tmp_path / "volume" / "var" / "log" / "auth.log"
    source.parent.mkdir(parents=True)
    source.write_bytes(LOG)

    def interrupted(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "Synthetic catalogue failure")

    with monkeypatch.context() as patch:
        patch.setattr(library.library, "save", interrupted)
        job = library.start_disk_job(identifier, str(source.parents[2]), kind="mounted")["job"]
        state = _finished(library, job)
    assert state["status"] == "error" and "could not be added" in state["error"], state
    assert not library.case(identifier)["analyses"]
    [receipt] = library.imports(identifier)["collections"]
    assert receipt["publication_pending"] and receipt["resumable"]
    recovered = _finished(library, library.resume_import_job(identifier, receipt["name"])["job"])
    assert recovered["status"] == "complete" and recovered["result"]["analyses"] == 1
    assert library.case(identifier)["analysis_count"] == 1
    assert source.read_bytes() == LOG


@pytest.mark.parametrize("reader", ["manual", "workbook", "disk"])
def test_ready_publication_checkpoint_survives_a_second_storage_failure(
    host, tmp_path, monkeypatch, reader
):
    from fireblade.web import service

    library, identifier = host
    if reader == "manual":
        source = _csv(tmp_path / "ready.csv", "stored")
        first = _finished(library, library.start_import_job(identifier, source)["job"])
        assert first["status"] == "complete"
        name = library.imports(identifier)["collections"][0]["name"]
    elif reader == "disk":
        from tests.core.test_disk import LOG

        source = tmp_path / "volume" / "var" / "log" / "auth.log"
        source.parent.mkdir(parents=True)
        source.write_bytes(LOG)
    else:
        from openpyxl import Workbook

        source = tmp_path / "ready.xlsx"
        book = Workbook()
        book.active.append(["Host", "Count"])
        book.active.append(["stored", "0006"])
        book.save(source)
        book.close()
    write = service.atomic_json

    def failed_catalogue(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "Synthetic case catalogue full")

    def failed_error_receipt(path, value):
        if value.get("host_publication", {}).get("error"):
            raise OSError(errno.ENOSPC, "Synthetic diagnostic update also full")
        return write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(library.library, "save", failed_catalogue)
        patch.setattr(service, "atomic_json", failed_error_receipt)
        if reader == "manual":
            with pytest.raises(ServiceError):
                library.retry_file(identifier, name, str(source), "text")
        else:
            job = (
                library.start_disk_job(identifier, str(source.parents[2]), kind="mounted")
                if reader == "disk"
                else library.start_import_job(identifier, source)
            )
            result = _finished(library, job["job"])
            assert result["status"] == "error"
    [pending] = library.imports(identifier)["collections"]
    assert pending["resumable"] and pending["publication_pending"], pending
    restored = _finished(library, library.resume_import_job(identifier, pending["name"])["job"])
    assert restored["status"] == "complete" and restored["result"]["analyses"] == 1
    assert library.case(identifier)["analysis_count"] == (2 if reader == "manual" else 1)


def test_browser_batch_identity_is_allocated_before_first_transfer(tmp_path):
    """A lost first response must not fork collected evidence into two batches."""
    with TestClient(create_app(tmp_path / "cases")) as client:
        identifier = (
            client.post("/api/cases", json={"name": "Known transfer"})
            .raise_for_status()
            .json()["id"]
        )
        endpoint = f"/api/cases/{identifier}/upload-folder"
        batch = "upload-" + "a8" * 16
        data = {"relative": "capture/events.csv", "batch": batch}
        content = b"Host,Count\nLAB,0007\n"
        first = client.post(endpoint, data=data, files={"file": ("events.csv", content)})
        assert first.status_code == 200, first.text
        second = client.post(endpoint, data=data, files={"file": ("events.csv", content)})
        assert second.status_code == 200 and second.json() == first.json()
        assert first.json()["batch"] == batch
        evidence = Path(first.json()["root"]).parent.parent
        assert [item for item in evidence.rglob("*") if item.is_file()] == [
            Path(first.json()["path"])
        ]


@pytest.mark.parametrize("background", [False, True])
def test_uncommitted_session_is_not_published_when_final_collection_receipt_fails(
    host, tmp_path, monkeypatch, background
):
    import json

    from fireblade.core import collection as module

    library, identifier = host
    source = _csv(tmp_path / "observations.csv", "record")
    write = module.atomic_json

    def fail_receipt(path, value):
        if Path(path).name == "collection.json" and value.get("status") == "complete":
            raise OSError(errno.ENOSPC, "Synthetic full collection receipt")
        return write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(module, "atomic_json", fail_receipt)
        if background:
            state = _finished(library, library.start_import_job(identifier, source)["job"])
            assert state["status"] in ("interrupted", "error"), state
        else:
            with pytest.raises(ServiceError):
                library.import_source(identifier, source)
    [receipt] = library.imports(identifier)["collections"]
    directory = library.library.folder(identifier) / "collections" / receipt["name"]
    committed = json.loads((directory / "collection.json").read_text())
    published = library.case(identifier)["analyses"]
    assert {item["recorded_path"] for item in published} == {
        doc["path"] for doc in committed["documents"]
    }
    assert receipt["resumable"]
    recovered = _finished(library, library.resume_import_job(identifier, receipt["name"])["job"])
    assert recovered["status"] == "complete", recovered
    assert _rows(library, identifier) == [("record", "0006")]
    assert _sha(source) == _fingerprints(library, identifier)[source]


def _stopped_two_file_collection(library, identifier, tmp_path, monkeypatch):
    first = _csv(tmp_path / "input" / "01.csv", "alpha")
    second = _csv(tmp_path / "input" / "02.csv", "beta")
    entered, proceed = threading.Event(), threading.Event()
    read = Collection._read_entry

    def pause_second(collection, source, entry):
        if source == second:
            entered.set()
            assert proceed.wait(15)
        return read(collection, source, entry)

    with monkeypatch.context() as patch:
        patch.setattr(Collection, "_read_entry", pause_second)
        job = library.start_import_job(
            identifier, first.parent, organization="files", parsing_threads=1
        )["job"]
        try:
            assert entered.wait(15)
            assert library.cancel_import_job(job)["cancelled"]
        finally:
            proceed.set()
        state = _finished(library, job)
    assert state["status"] == "cancelled", state
    [receipt] = library.imports(identifier)["collections"]
    assert receipt["resumable"] and len(library.case(identifier)["analyses"]) == 1
    return first, receipt["name"]


def test_append_replay_on_stopped_collection_does_not_close_original_resume(
    host, tmp_path, monkeypatch
):
    library, identifier = host
    source, name = _stopped_two_file_collection(library, identifier, tmp_path, monkeypatch)

    def fail_catalogue(*args, **kwargs):
        raise OSError(errno.ENOSPC, "Synthetic full catalogue")

    with monkeypatch.context() as patch:
        patch.setattr(library.library, "save", fail_catalogue)
        with pytest.raises(ServiceError, match="could not be added to the case"):
            library.retry_file(identifier, name, str(source), "text")
    replay = _finished(library, library.resume_import_job(identifier, name)["job"])
    assert replay["status"] == "complete", replay
    [receipt] = library.imports(identifier)["collections"]
    assert receipt["resumable"] and not receipt["publication_pending"]
    assert len(library.case(identifier)["analyses"]) == 2
    resumed = _finished(library, library.resume_import_job(identifier, name)["job"])
    assert resumed["status"] == "complete", resumed
    assert len(library.case(identifier)["analyses"]) == 3
    [receipt] = library.imports(identifier)["collections"]
    assert not receipt["resumable"]
    assert receipt["counts"] == {"complete": 2}


def test_portable_stopped_collection_retains_its_resume_after_relocation(
    host, tmp_path, monkeypatch
):
    library, identifier = host
    _stopped_two_file_collection(library, identifier, tmp_path, monkeypatch)
    library.export_package(identifier)
    restored = library.import_package(library.package_file(identifier))["id"]
    [receipt] = library.imports(restored)["collections"]
    assert receipt["resumable"]
    outcome = _finished(library, library.resume_import_job(restored, receipt["name"])["job"])
    assert outcome["status"] == "complete", outcome
    assert _rows(library, restored) == [("alpha", "0005"), ("beta", "0004")]
    assert not library.imports(restored)["collections"][0]["resumable"]


@pytest.mark.parametrize("missing_analysis", [False, True])
def test_append_replay_uses_committed_report_if_session_file_is_missing(
    host, tmp_path, monkeypatch, missing_analysis
):
    import json

    from openpyxl import Workbook

    library, identifier = host
    source = tmp_path / "resume.xlsx"
    book = Workbook()
    book.active.append(["Host", "Count"])
    book.active.append(["LAB", "0007"])
    book.save(source)
    book.close()

    def fail_catalogue(*args, **kwargs):
        raise OSError(errno.ENOSPC, "Synthetic full catalogue")

    with monkeypatch.context() as patch:
        patch.setattr(library.library, "save", fail_catalogue)
        state = _finished(library, library.start_import_job(identifier, source)["job"])
    assert state["status"] == "error"
    [receipt] = library.imports(identifier)["collections"]
    output = library.library.folder(identifier) / "collections" / receipt["name"]
    data = json.loads((output / "collection.json").read_text())
    [document] = data["documents"]
    (output / "collection.fireblade-session").unlink()
    if missing_analysis:
        Path(document["path"]).unlink()
    replay = _finished(library, library.resume_import_job(identifier, receipt["name"])["job"])
    [after] = library.imports(identifier)["collections"]
    if missing_analysis:
        assert replay["status"] == "error", replay
        assert after["resumable"] and after["publication_pending"]
        assert not library.case(identifier)["analyses"]
    else:
        assert replay["status"] == "complete", replay
        assert not after["resumable"] and not after["publication_pending"]
        assert _rows(library, identifier) == [("LAB", "0007")]
        assert library.case(identifier)["analyses"][0]["recorded_path"] == document["path"]


def test_separate_standalone_acquisitions_cannot_become_implicit_companions(tmp_path):
    import sqlite3

    folder = tmp_path / "case"
    folder.mkdir()
    path = tmp_path / "catalog.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("CREATE TABLE observations (Host text)")
        db.execute("INSERT INTO observations VALUES ('base')")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("INSERT INTO observations VALUES ('later')")
        db.commit()
        wal = path.with_name(path.name + "-wal").read_bytes()
        base = path.read_bytes()
    older = _store_upload(folder, UploadFile(io.BytesIO(wal), filename=path.name + "-wal"))
    newer = _store_upload(folder, UploadFile(io.BytesIO(base), filename=path.name))
    assert older.parent != newer.parent
    assert older.read_bytes() == wal and newer.read_bytes() == base
    with sqlite3.connect(newer) as db:
        assert db.execute("SELECT Host FROM observations").fetchall() == [("base",)]


def test_a_distinct_upload_filesystem_is_refused_before_exposing_any_transient_to_evidence(
    tmp_path, monkeypatch
):
    import os

    folder = tmp_path / "case"
    folder.mkdir()
    target = folder / "evidence" / "capture"
    target.mkdir(parents=True)
    existing = _csv(target / "prior.csv", "prior")
    original_stat = Path.stat

    def different_device(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path == target:
            values = list(result)
            values[2] += 1
            return os.stat_result(values)
        return result

    def different_filesystem(*args, **kwargs):
        raise OSError(errno.EXDEV, "Synthetic distinct evidence volume")

    monkeypatch.setattr(Path, "stat", different_device)
    monkeypatch.setattr(os, "link", different_filesystem)
    with pytest.raises(OSError) as failure:
        _store_upload(
            folder,
            UploadFile(io.BytesIO(b"Host\nLAB\n"), filename="events.csv"),
            relative="capture/events.csv",
        )
    assert failure.value.errno == errno.EXDEV
    assert [p for p in target.iterdir()] == [existing]
    assert not list((folder / ".upload-staging").iterdir())


def test_a_successful_synchronous_import_has_no_unfinished_resume(host, tmp_path):
    library, identifier = host
    source = _csv(tmp_path / "ordinary.csv", "sync")
    assert library.import_source(identifier, source)["status"] == "complete"
    [receipt] = library.imports(identifier)["collections"]
    assert not receipt["resumable"] and not receipt["publication_pending"]
    assert _rows(library, identifier) == [("sync", "0004")]


def test_a_disk_read_with_an_ordinary_io_failure_is_explicitly_partial(host, tmp_path, monkeypatch):
    from fireblade.core.disk import DiskCollection
    from tests.core.test_disk import LOG

    library, identifier = host
    root = tmp_path / "volume"
    good = root / "var/log/auth.log"
    good.parent.mkdir(parents=True)
    good.write_bytes(LOG)
    damaged = root / "var/log/auth.log.1"
    damaged.write_bytes(LOG)
    copy = DiskCollection.copy_artifact_group

    def fail_one(collection, source, *args, **kwargs):
        if source == damaged:
            raise OSError(errno.EIO, "Synthetic read error")
        return copy(collection, source, *args, **kwargs)

    monkeypatch.setattr(DiskCollection, "copy_artifact_group", fail_one)
    outcome = _finished(
        library, library.start_disk_job(identifier, str(root), kind="mounted")["job"]
    )
    assert outcome["status"] == "complete_with_warnings", outcome
    assert outcome["result"]["analyses_added"] == 1
    assert len(outcome["result"]["disk"]["errors"]) == 1
    assert "auth.log.1" in outcome["result"]["disk"]["errors"][0]
    [receipt] = library.imports(identifier)["collections"]
    assert not receipt["publication_pending"] and not receipt["resumable"]
    assert len(library.case(identifier)["analyses"]) == 1
    assert damaged.read_bytes() == good.read_bytes() == LOG


def test_a_live_synchronous_receipt_is_not_offered_for_concurrent_resume(
    host, tmp_path, monkeypatch
):
    library, identifier = host
    source = _csv(tmp_path / "synchronous.csv", "live")
    entered, release = threading.Event(), threading.Event()
    read = Collection._read_entry

    def delayed(collection, path, entry):
        entered.set()
        assert release.wait(15)
        return read(collection, path, entry)

    monkeypatch.setattr(Collection, "_read_entry", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(library.import_source, identifier, source)
        try:
            assert entered.wait(15)
            [receipt] = library.imports(identifier)["collections"]
            assert not receipt["resumable"]
            with pytest.raises(ServiceError):
                library.resume_import_job(identifier, receipt["name"])
        finally:
            release.set()
        assert worker.result(timeout=15)["status"] == "complete"
    assert _rows(library, identifier) == [("live", "0004")]
