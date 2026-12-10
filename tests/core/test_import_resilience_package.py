import hashlib
import json
import threading
import time
from pathlib import Path

import duckdb
import pytest
from openpyxl import Workbook

from fireblade.core.case_package import verify_package
from fireblade.core.collection import Collection
from fireblade.web.service import Library, ServiceError


def _finished(library, job):
    deadline = time.monotonic() + 15
    while not (state := library.import_job(job))["finished"]:
        assert time.monotonic() < deadline
        time.sleep(0.025)
    return state


@pytest.mark.parametrize("location", ["upload", "external"])
def test_portable_pending_worksheet_retains_source_identity_through_publication_and_reexport(
    tmp_path, monkeypatch, location
):
    library = Library(tmp_path / "cases", tools_root=tmp_path / "no-readers")
    try:
        original = library.create_case("Pending worksheet", "", "windows")["id"]
        parent = (
            library.library.folder(original) / "evidence"
            if location == "upload"
            else tmp_path / "acquisition"
        )
        source = parent / "workbook.xlsx"
        source.parent.mkdir()
        sibling = parent / "unselected.csv"
        sibling.write_text("Other\n", encoding="utf-8")
        book = Workbook()
        book.active.title = "Observations"
        book.active.append(["Host", "Identifier"])
        book.active.append(["LAB", "0007"])
        book.save(source)
        book.close()
        digest = hashlib.sha256(source.read_bytes()).hexdigest()

        def failed_commit(*args, **kwargs):
            raise OSError("Temporary catalogue failure")

        with monkeypatch.context() as patch:
            patch.setattr(library.library, "save", failed_commit)
            with pytest.raises(ServiceError, match="could not be added"):
                library.import_table(original, source, sheet="Observations")
        [collection] = (library.library.folder(original) / "collections").iterdir()
        unrelated = collection / "analyses" / "other.duckdb"
        unrelated.write_bytes(b"Unrelated collection attachment")
        library.export_package(original)
        first_manifest = verify_package(library.package_file(original))
        assert str(source) in first_manifest["relocation"]
        assert str(sibling) not in first_manifest["relocation"]
        disconnected = source.rename(source.with_suffix(".offline"))
        restored = library.import_package(library.package_file(original))["id"]
        [receipt] = library.imports(restored)["collections"]
        assert receipt["publication_pending"] and receipt["resumable"]
        assert library.case(restored)["analysis_count"] == 0
        job = library.resume_import_job(restored, receipt["name"])["job"]
        state = _finished(library, job)
        assert state["status"] == "complete", state
        [analysis] = library.case(restored)["analyses"]
        library.close_case(restored)
        with duckdb.connect(analysis["recorded_path"], read_only=True) as db:
            assert db.execute("SELECT c0,c1 FROM events").fetchall() == [("LAB", "0007")]
            info = json.loads(
                db.execute("SELECT value FROM metadata WHERE key='source'").fetchone()[0]
            )
        assert info == analysis["source_info"]
        assert info["sheet"] == "Observations" and info["sha256"] == digest
        restored_source = Path(info["path"])
        assert restored_source.is_relative_to(library.library.folder(restored))
        assert hashlib.sha256(restored_source.read_bytes()).hexdigest() == digest
        assert (
            Path(analysis["recorded_path"]).with_name("other.duckdb").read_bytes()
            == unrelated.read_bytes()
        )
        library.export_package(restored)
        manifest = verify_package(library.package_file(restored))
        assert [doc["source"] for doc in manifest["documents"]] == [info]
        assert hashlib.sha256(disconnected.read_bytes()).hexdigest() == digest
        if location == "external":
            library.export_package(original)
            assert str(source) in verify_package(library.package_file(original))["missing_sources"]
            source.write_bytes(b"Changed after the worksheet was collected")
            with pytest.raises(ValueError, match="fingerprint|Empreinte"):
                library.export_package(original)
    finally:
        library.close()


def test_stopped_folder_carries_recorded_files_for_offline_resume(tmp_path, monkeypatch):
    library = Library(tmp_path / "cases", tools_root=tmp_path / "no-readers")
    try:
        original = library.create_case("Stopped folder", "", "windows")["id"]
        folder = tmp_path / "capture"
        folder.mkdir()
        first, waiting = folder / "first.csv", folder / "waiting.csv"
        first.write_text("User\nAlice\n", encoding="utf-8")
        waiting.write_text("User\nBob\n", encoding="utf-8")
        entered, release = threading.Event(), threading.Event()
        read = Collection._read_entry

        def pause_second(collection, source, entry):
            if source == waiting:
                entered.set()
                assert release.wait(15)
            return read(collection, source, entry)

        with monkeypatch.context() as patch:
            patch.setattr(Collection, "_read_entry", pause_second)
            job = library.start_import_job(
                original, folder, organization="files", parsing_threads=1
            )["job"]
            try:
                assert entered.wait(15)
                assert library.cancel_import_job(job)["cancelled"]
            finally:
                release.set()
            assert _finished(library, job)["status"] == "cancelled"
        extra = folder / "later.csv"
        extra.write_text("User\nUncollected\n", encoding="utf-8")
        library.export_package(original)
        archive = library.package_file(original)
        manifest = verify_package(archive)
        assert all(str(path) in manifest["relocation"] for path in (first, waiting))
        assert str(extra) not in manifest["relocation"]
        folder.rename(folder.with_name("disconnected"))
        restored = library.import_package(archive)["id"]
        [receipt] = library.imports(restored)["collections"]
        assert receipt["resumable"]
        job = library.resume_import_job(restored, receipt["name"])["job"]
        result = _finished(library, job)
        assert result["status"] == "complete", result
        documents = library.case(restored)["analyses"]
        library.close_case(restored)
        rows = []
        for doc in documents:
            with duckdb.connect(doc["recorded_path"], read_only=True) as db:
                rows.extend(db.execute("SELECT c0 FROM events").fetchall())
        assert sorted(rows) == [("Alice",), ("Bob",)]
    finally:
        library.close()
