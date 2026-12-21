"""Release qualification: cold storage must keep durable local import receipts."""

import errno
import time
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import pytest
from openpyxl import Workbook

from fireblade.core.case_storage import archive_and_release, restore_archive
from fireblade.core.collection import Collection
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled
from fireblade.core.models import View
from fireblade.core.sessions import read_session
from fireblade.web.service import Library, ServiceError


def _archive(library, identifier, target, archiver):
    if archiver == "host":
        library.archive_case(identifier)
        return library.restore_case(identifier)["id"]
    archive_and_release(library.library, identifier, target)
    return restore_archive(library.library, identifier)["case"]["id"]


def _assert_collection_retained(library, identifier):
    reports, _ = library._recorded_import_reports(library.library.folder(identifier))
    assert len(reports) == 1, "Cold storage lost the saved local import receipt"
    directory, report = reports[0]
    assert len(report["documents"]) == 1
    snapshot = read_session(directory / "collection.fireblade-session")[0][0]
    assert Path(snapshot.path).is_file()
    with closing(Case(snapshot.path)) as analysis:
        assert analysis.page(View()) == [(1, "001", "verified row")]


def _visible_rows(library, identifier):
    entries = library.case(identifier)["analyses"]
    library.close_case(identifier)
    rows = []
    for entry in entries:
        with closing(Case(entry["path"])) as analysis:
            rows.extend(row[1:] for row in analysis.page(View()))
    return sorted(rows)


def _finished(library, job):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = library.import_job(job)
        if state["finished"]:
            return state
        time.sleep(0.01)
    pytest.fail("The resumed import did not finish")


@pytest.mark.parametrize("archiver", ["host", "core"])
@pytest.mark.parametrize("source_kind", ["csv", "worksheet"])
def test_cold_archive_keeps_local_collection_after_catalogue_write_failure(
    tmp_path, monkeypatch, archiver, source_kind
):
    library = Library(tmp_path / "cases")
    try:
        identifier = library.create_case("Ready publication")["id"]
        source = tmp_path / ("source.csv" if source_kind == "csv" else "source.xlsx")
        if source_kind == "csv":
            source.write_text("ID,Text\n001,verified row\n", encoding="utf-8")
        else:
            book = Workbook()
            book.active.append(["ID", "Text"])
            book.active.append(["001", "verified row"])
            book.save(source)
            book.close()

        def full_catalogue(*_args, **_kwargs):
            raise OSError(errno.ENOSPC, "Synthetic catalogue write failure")

        with monkeypatch.context() as patch:
            patch.setattr(library.library, "save", full_catalogue)
            with pytest.raises(ServiceError, match="could not be added to the case"):
                if source_kind == "csv":
                    library.import_source(identifier, source, organization="files")
                else:
                    library.import_table(identifier, source)

        assert library.library.read(identifier)["collections"] == []
        [pending] = library.imports(identifier)["collections"]
        assert pending["publication_pending"] and pending["resumable"]
        reports, _ = library._recorded_import_reports(library.library.folder(identifier))
        directory, report = reports[0]
        assert Path(report["documents"][0]["path"]).is_file()
        assert report["documents"][0]["verification"]["status"] == "ok"
        # The original can be offline during a publication-only retry. The saved
        # receipt and verified grid, rather than a new read, are the durable work.
        source.rename(source.with_name("offline-" + source.name))
        restored = _archive(library, identifier, tmp_path / "cold.fireblade", archiver)
        _assert_collection_retained(library, restored)
    finally:
        library.close()


@pytest.mark.parametrize("transport", ["archive", "portable-twice-then-archive"])
def test_partial_local_publication_keeps_external_inputs_through_transport_and_recovery(
    tmp_path, monkeypatch, transport
):
    library = Library(tmp_path / "cases")
    try:
        identifier = library.create_case("Partial import")["id"]
        source = tmp_path / "external-input"
        source.mkdir()
        first = source / "01.csv"
        second = source / "02.csv"
        sources = (
            (first, 'ID,Text\n001,"alpha,quoted"\n'),
            (second, 'ID,Text\n9007199254740993,"beta\ncontinued"\n'),
        )
        source_hashes = {}
        for path, content in sources:
            path.write_text(content, encoding="utf-8", newline="")
            assert path.read_bytes() == content.encode("utf-8")
            source_hashes[path.name] = sha256(content.encode("utf-8")).hexdigest()
        read = Collection._read_entry

        def stop_second(collection, path, entry):
            if path == second:
                raise OperationCancelled()
            return read(collection, path, entry)

        def full_catalogue(*_args, **_kwargs):
            raise OSError(errno.ENOSPC, "Synthetic catalogue write failure")

        with monkeypatch.context() as patch:
            patch.setattr(Collection, "_read_entry", stop_second)
            patch.setattr(library.library, "save", full_catalogue)
            with pytest.raises(ServiceError, match="could not be added to the case"):
                library.import_source(identifier, source, organization="files", parsing_threads=1)
        assert library.library.read(identifier)["collections"] == []
        [pending] = library.imports(identifier)["collections"]
        assert pending["status"] == "cancelled" and pending["publication_pending"]
        assert pending["analyses"] == 1 and pending["resumable"]

        if transport == "portable-twice-then-archive":
            for _ in range(2):
                library.export_package(identifier)
                identifier = library.import_package(library.package_file(identifier))["id"]

        archived = library.archive_case(identifier)
        source.rename(source.with_name("offline-original-input"))
        identifier = library.restore_case(identifier)["id"]
        [pending] = library.imports(identifier)["collections"]
        assert pending["resumable"] and pending["analyses"] == 1
        completed = _finished(
            library, library.resume_import_job(identifier, pending["name"])["job"]
        )
        assert completed["status"] == "complete", completed
        expected = [("001", "alpha,quoted"), ("9007199254740993", "beta\ncontinued")]
        assert _visible_rows(library, identifier) == expected
        [receipt] = library.imports(identifier)["collections"]
        assert not receipt["resumable"] and receipt["counts"] == {"complete": 2}
        reports, _ = library._recorded_import_reports(library.library.folder(identifier))
        [(_, report)] = reports
        assert {
            Path(entry["path"]).name: entry["sha256"] for entry in report["files"]
        } == source_hashes

        saved = library.save_case(identifier)
        session = library.save_session(identifier)
        library.close_analysis(identifier, 0)
        assert len(library.closed_analyses(identifier)["closed"]) == 1
        library.reopen_analysis(identifier, 0)
        assert _visible_rows(library, identifier) == expected
        library.close_analysis(identifier, 0)
        library.open_session(identifier, session["content"])
        assert _visible_rows(library, identifier) == expected
        library.close_analysis(identifier, 0)
        library.restore_history(identifier, saved["revision"] + ".json")
        assert _visible_rows(library, identifier) == expected
        assert Path(archived["archive"]).is_file()
    finally:
        library.close()


@pytest.mark.parametrize("archiver", ["host", "core"])
def test_cold_archive_keeps_registered_local_collection_with_no_open_tab(tmp_path, archiver):
    library = Library(tmp_path / "cases")
    try:
        identifier = library.create_case("Closed source")["id"]
        source = tmp_path / "source.csv"
        source.write_text("ID,Text\n001,verified row\n", encoding="utf-8")
        library.import_source(identifier, source, organization="files")
        # Desktop permits a closed-only session, also consumed by the Host.
        data = library.library.read(identifier)
        opened, active = read_session(library.library.session_path(data))
        library.close_case(identifier)
        library.library.save(
            identifier,
            [],
            -1,
            data["collections"],
            data["active_collection"],
            data["revision"],
            closed=opened,
        )
        data = library.library.read(identifier)
        assert data["analysis_count"] == 0 and data["closed_analysis_count"] == 1
        assert len(data["collections"]) == 1
        restored = _archive(library, identifier, tmp_path / "cold.fireblade", archiver)
        _assert_collection_retained(library, restored)
    finally:
        library.close()
