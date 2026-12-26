from pathlib import Path

import pytest

from fireblade.core.case_package import verify_package
from fireblade.core.case_storage import archive_and_release, restore_archive
from fireblade.core.engine import Case
from fireblade.core.investigations import InvestigationLibrary
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.sessions import read_session


def prepared(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Storage")
    folder = library.folder(data["id"])
    source = tmp_path / "original.csv"
    source.write_text("ID\n001\n")
    case = Case(folder / "analysis.timeline")
    case.import_csv(source)
    case.bookmark(1, "Keep this note")
    doc = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    case.close()
    data = library.save(data["id"], [doc], 0, [], None, data["revision"])
    (folder / "manual-notes.txt").write_text("Manual evidence notes")
    return library, data, source


def test_verified_archive_releases_files_and_restores_notes(tmp_path):
    library, data, source = prepared(tmp_path)
    original = source.read_bytes()
    folder = library.folder(data["id"])
    archive = tmp_path / "storage.fireblade-case"
    result = archive_and_release(library, data["id"], archive)
    assert result["removed_bytes"] > 0 and source.read_bytes() == original
    assert not (folder / "analysis.timeline").exists()
    assert library.read(data["id"])["storage_archive"]["path"] == str(archive)
    verify_package(archive)
    restored = restore_archive(library, data["id"])["case"]
    docs, _ = read_session(library.session_path(restored))
    case = Case(docs[0].path)
    try:
        assert case.bookmarks() == {1: "Keep this note"} and case.page(View()) == [(1, "001")]
    finally:
        case.close()
    assert (
        library.folder(restored["id"]) / "case-extra/manual-notes.txt"
    ).read_text() == "Manual evidence notes"


def test_failed_archive_never_removes_local_work(tmp_path, monkeypatch):
    library, data, _ = prepared(tmp_path)
    folder = library.folder(data["id"])

    def fail(*a, **k):
        raise OSError("Disk full")

    monkeypatch.setattr("fireblade.core.case_storage.export_package", fail)
    with pytest.raises(OSError):
        archive_and_release(library, data["id"], tmp_path / "backup.fireblade-case")
    assert (folder / "analysis.timeline").is_file() and (folder / "manual-notes.txt").is_file()
    assert not library.read(data["id"]).get("storage_archive")


def test_closed_standalone_analysis_reopens_with_its_source_notes_and_view(tmp_path, monkeypatch):
    import duckdb

    library, data, _ = prepared(tmp_path)
    opened, active = read_session(library.session_path(data))
    folder = library.folder(data["id"])
    source = tmp_path / "clock.csv"
    source.write_text("Timestamp\n2026-03-17T09:10:11.012345678Z\n")
    database = folder / "clock.timeline"
    case = Case(database)
    try:
        info = case.import_csv(source)
        case.bookmark(1, "Clock reviewed")
    finally:
        case.close()
    view = View(search="2026-03", pinned_columns=[0])
    display = {"widths": {"0": 250}}
    closed = AnalysisSnapshot(str(database), info, view, b"clock-header", display)
    library.save(data["id"], opened, active, [], None, data["revision"], closed=[closed])

    connect = duckdb.connect

    def protect_closed_database(path, *args, **kwargs):
        assert Path(path) != database, "Cold storage must leave the closed database untouched"
        return connect(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(duckdb, "connect", protect_closed_database)
        archive_and_release(library, data["id"], tmp_path / "cold.fireblade")
    assert not database.exists()
    restored = restore_archive(library, data["id"])["case"]
    tabs, selected, kept = read_session(library.session_path(restored), with_closed=True)
    assert len(tabs) == 1 and selected == 0
    assert len(kept) == 1
    snapshot = kept[0]
    assert snapshot.view == view and snapshot.header_state == b"clock-header"
    assert snapshot.web_display == display
    assert snapshot.source_info["sha256"] == info["sha256"]
    assert Path(snapshot.source_info["path"]).read_bytes() == source.read_bytes()
    reopened = Case(snapshot.path)
    try:
        assert reopened.bookmarks() == {1: "Clock reviewed"}
        assert reopened.page(view) == [(1, "2026-03-17T09:10:11.012345678Z")]
    finally:
        reopened.close()


def test_cold_archive_keeps_unregistered_upload_originals(tmp_path):
    library, data, _ = prepared(tmp_path)
    folder = library.folder(data["id"])
    evidence = folder / "evidence" / "preview"
    evidence.mkdir(parents=True)
    (evidence / "pending.csv").write_bytes(b"ID\npreview only\n")
    (evidence / "case.json").write_bytes(b'{"acquisition":"preview"}')
    archive_and_release(library, data["id"], tmp_path / "cold.fireblade")
    assert not evidence.exists()
    restored = restore_archive(library, data["id"])["case"]
    retained = library.folder(restored["id"]) / "case-extra/evidence/preview"
    assert (retained / "pending.csv").read_bytes() == b"ID\npreview only\n"
    assert (retained / "case.json").read_bytes() == b'{"acquisition":"preview"}'


def test_closed_only_desktop_case_round_trips_as_a_closed_session(tmp_path):
    library, data, _ = prepared(tmp_path)
    tabs, _ = read_session(library.session_path(data))
    data = library.save(data["id"], [], -1, [], None, data["revision"], closed=tabs)
    assert data["analysis_count"] == 0
    archive_and_release(library, data["id"], tmp_path / "closed-only.fireblade")
    restored = restore_archive(library, data["id"])["case"]
    assert restored["analysis_count"] == 0
    session = library.session_path(restored)
    assert read_session(session) == ([], -1)
    opened, active, closed = read_session(session, with_closed=True)
    assert opened == [] and active == -1 and len(closed) == 1
    case = Case(closed[0].path)
    try:
        assert case.page(View()) == [(1, "001")]
        assert case.bookmarks() == {1: "Keep this note"}
    finally:
        case.close()


@pytest.mark.parametrize(
    "source_in_case", [True, False], ids=["case-local-original", "stale-snapshot"]
)
def test_closed_analysis_preflight_keeps_originals_and_live_session(tmp_path, source_in_case):
    library, data, _ = prepared(tmp_path)
    folder = library.folder(data["id"])
    source = (folder if source_in_case else tmp_path) / "extra.csv"
    source.write_text("ID\nsource to retain\n")
    case = Case(folder / "extra.timeline")
    try:
        info = case.import_csv(source)
    finally:
        case.close()
    if not source_in_case:
        info = dict(info, rows=42)
    closed = AnalysisSnapshot(str(case.path), info, View(), b"")
    tabs, active = read_session(library.session_path(data))
    library.save(data["id"], tabs, active, [], None, data["revision"], closed=[closed])

    archive = tmp_path / "cold.fireblade"
    with pytest.raises(
        ValueError, match="source originale" if source_in_case else "Analyse remplacée"
    ):
        archive_and_release(library, data["id"], archive)
    assert not archive.exists() and not library.read(data["id"]).get("storage_archive")
    assert case.path.is_file() and source.read_text() == "ID\nsource to retain\n"


def test_archive_cannot_be_saved_inside_removed_case(tmp_path):
    library, data, _ = prepared(tmp_path)
    with pytest.raises(ValueError):
        archive_and_release(
            library, data["id"], library.folder(data["id"]) / "backup.fireblade-case"
        )


@pytest.mark.parametrize(
    "relative",
    [None, "pending.timeline", "collections/import-pending/analyses/pending.duckdb"],
    ids=["local", "external", "external-without-receipt"],
)
def test_release_cannot_discard_an_unregistered_standalone_analysis(tmp_path, relative):
    library, data, source = prepared(tmp_path)
    folder = library.folder(data["id"])
    storage = tmp_path / "external"
    external = (("External", storage),) if relative else ()
    standalone = storage / relative if relative else folder / "pending.timeline"
    standalone.parent.mkdir(parents=True, exist_ok=True)
    case = Case(standalone)
    try:
        case.import_csv(source)
        case.bookmark(1, "Pending case registration")
    finally:
        case.close()

    target = tmp_path / "cold.fireblade"
    target.write_bytes(b"older backup")
    with pytest.raises(ValueError, match=standalone.name):
        archive_and_release(library, data["id"], target, external_folders=external)
    assert target.read_bytes() == b"older backup"
    assert library.read(data["id"]) == data
    reopened = Case(standalone, read_only=True)
    try:
        assert reopened.bookmarks() == {1: "Pending case registration"}
    finally:
        reopened.close()


def test_release_preserves_manual_files_named_like_case_metadata(tmp_path):
    library, data, _ = prepared(tmp_path)
    notes = library.folder(data["id"]) / "manual"
    notes.mkdir()
    names = (
        "case.json",
        "coverage-state.json",
        "case.lock",
        "case.active.lock",
        ".import-destinations.json",
    )
    for name in names:
        (notes / name).write_bytes(b"original notes")
    archive_and_release(library, data["id"], tmp_path / "cold.fireblade")
    restored = restore_archive(library, data["id"])["case"]
    received = library.folder(restored["id"]) / "case-extra" / "manual"
    assert {p.name: p.read_bytes() for p in received.iterdir()} == dict.fromkeys(
        names, b"original notes"
    )


@pytest.mark.parametrize("contents", [b'{"checked":', b"[]"])
def test_incomplete_timeline_state_preserves_the_case_and_previous_backup(tmp_path, contents):
    library, data, _ = prepared(tmp_path)
    folder = library.folder(data["id"])
    state = folder / "timeline-state.json"
    state.write_bytes(contents)
    target = tmp_path / "cold.fireblade"
    target.write_bytes(b"previous backup")
    with pytest.raises(ValueError):
        archive_and_release(library, data["id"], target)
    assert target.read_bytes() == b"previous backup"
    assert library.read(data["id"]) == data
    assert state.read_bytes() == contents
    assert (folder / "analysis.timeline").is_file()
    assert library.session_path(data).is_file()


def test_release_cannot_race_a_catalogue_write(tmp_path):
    library, data, _ = prepared(tmp_path)
    folder = library.folder(data["id"])
    other = InvestigationLibrary(library.root)
    archive = tmp_path / "cold.fireblade"
    with other.lock(data["id"]), pytest.raises(ValueError):
        archive_and_release(library, data["id"], archive)
    assert not archive.exists() and library.read(data["id"]) == data
    assert (folder / "analysis.timeline").is_file()


def test_missing_local_collection_cannot_replace_the_previous_backup(tmp_path):
    library, data, _ = prepared(tmp_path)
    folder = library.folder(data["id"])
    collection = folder / "collections" / "offline"
    data = library.record_collections(
        data["id"], [{"path": str(collection), "name": "Offline"}], data["revision"]
    )
    target = tmp_path / "cold.fireblade"
    target.write_bytes(b"previous backup")
    with pytest.raises(ValueError):
        archive_and_release(library, data["id"], target)
    assert target.read_bytes() == b"previous backup"
    assert library.read(data["id"]) == data and (folder / "analysis.timeline").is_file()


@pytest.mark.parametrize("external", [False, True])
def test_unreadable_directory_cannot_hide_work_from_cold_storage(tmp_path, monkeypatch, external):
    import os

    library, data, _ = prepared(tmp_path)
    folder = library.folder(data["id"])
    storage = tmp_path / "external" if external else folder
    pending = storage / "evidence" / "pending"
    pending.mkdir(parents=True)
    evidence = pending / "preview.csv"
    evidence.write_bytes(b"ID\npreview only\n")
    target = tmp_path / "cold.fireblade"
    target.write_bytes(b"previous backup")
    scan = os.scandir

    def inaccessible(path):
        if not isinstance(path, int) and Path(path) == pending:
            raise PermissionError("unreadable pending evidence")
        return scan(path)

    monkeypatch.setattr(os, "scandir", inaccessible)
    with pytest.raises(PermissionError, match="unreadable pending evidence"):
        archive_and_release(
            library,
            data["id"],
            target,
            external_folders=(("External", storage),) if external else (),
        )
    assert target.read_bytes() == b"previous backup"
    assert library.read(data["id"]) == data
    assert evidence.read_bytes() == b"ID\npreview only\n"


def test_unmanaged_external_notes_are_not_removed_with_the_import_area(tmp_path):
    library, data, _ = prepared(tmp_path)
    storage = tmp_path / "external"
    notes = storage / "manual" / "notes.txt"
    notes.parent.mkdir(parents=True)
    notes.write_bytes(b"manual notes")
    target = tmp_path / "cold.fireblade"
    target.write_bytes(b"previous backup")
    with pytest.raises(ValueError, match="notes.txt"):
        archive_and_release(library, data["id"], target, external_folders=(("External", storage),))
    assert target.read_bytes() == b"previous backup"
    assert library.read(data["id"]) == data
    assert notes.read_bytes() == b"manual notes"


def test_external_staging_and_collection_scratch_do_not_block_verified_release(tmp_path):
    library, data, _ = prepared(tmp_path)
    storage = tmp_path / "external"
    collection = storage / "collections" / "registered"
    collection.mkdir(parents=True)
    (collection / "collection.json").write_bytes(b'{"format":"fireblade-collection"}')
    (collection / "records.csv").write_bytes(b"ID\n1\n")
    for scratch in (storage / ".upload-staging" / "preview", collection / "db.tmp" / "cache"):
        scratch.parent.mkdir()
        scratch.write_bytes(b"scratch")
    (collection / "case.lock").touch()
    target = tmp_path / "cold.fireblade"
    archive_and_release(
        library,
        data["id"],
        target,
        external_folders=(("External", storage),),
        extra_collections=({"path": str(collection), "name": "Registered"},),
    )
    restored = restore_archive(library, data["id"])["case"]
    assert not storage.exists()
    [restored_collection] = restored["collections"]
    assert (Path(restored_collection["path"]) / "records.csv").read_bytes() == b"ID\n1\n"


@pytest.mark.parametrize(
    ("relative", "contents"),
    [
        ("workspace.json", b'{"format":'),
        ("case-extra/workspace.json", b'{"format":"fireblade-workspace","version":1}'),
        ("collections/demo/collection.fireblade-session", b'{"format":'),
        ("collections/demo/disk-source.json", b'{"source":'),
        ("collections/demo/part/collection.json", b"[]"),
    ],
)
def test_invalid_restore_metadata_preserves_local_work_and_prior_archive(
    tmp_path, relative, contents
):
    library, data, _ = prepared(tmp_path)
    folder = library.folder(data["id"])
    damaged = folder / relative
    damaged.parent.mkdir(parents=True, exist_ok=True)
    if relative.startswith("collections/"):
        (folder / "collections/demo/collection.json").write_bytes(
            b'{"format":"fireblade-collection","version":1}'
        )
    damaged.write_bytes(contents)
    target = tmp_path / "cold.fireblade"
    target.write_bytes(b"previous backup")
    with pytest.raises(ValueError):
        archive_and_release(library, data["id"], target)
    assert target.read_bytes() == b"previous backup"
    assert library.read(data["id"]) == data
    assert damaged.read_bytes() == contents
    assert (folder / "analysis.timeline").is_file()
    assert library.session_path(data).is_file()
    assert not list(tmp_path.glob("*.partial"))
