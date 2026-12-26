import hashlib
import json
import threading
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from fireblade.core import case_workspace, destruction, destruction_certificate
from fireblade.core.case_package import export_package, import_package
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled, cancellation_scope
from fireblade.core.investigations import InvestigationLibrary
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.sessions import read_session, write_session


def prepared(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("Timestamp,User,ID\n2026-01-01T00:00:00Z,élève,0009007199254740993\n")
    case = Case(tmp_path / "analysis.timeline")
    info = case.import_csv(source)
    case.bookmark(1, "Note <exacte>")
    document = AnalysisSnapshot(str(case.path), info, View(search="élève"), b"header")
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Case portable", "Contexte")
    data = library.save(data["id"], [document], 0, [], None, data["revision"])
    return library, data, document, case, source


def test_verified_package_moves_sources_annotations_views_and_collection_references(tmp_path):
    library, data, document, case, source = prepared(tmp_path)
    collection = tmp_path / "collection"
    collection.mkdir()
    write_session(collection / "collection.fireblade-session", [document], 0)
    (collection / "collection.json").write_text(
        json.dumps(
            dict(root=str(tmp_path / "evidence"), output=str(collection), documents=[document.path])
        )
    )
    data = library.save(
        data["id"],
        [document],
        0,
        [dict(path=str(collection), name="Collecte")],
        str(collection),
        data["revision"],
    )
    try:
        digest = hashlib.sha256(source.read_bytes()).digest()
        archive = tmp_path / "case.fireblade-case"
        result = export_package(
            library, data, [document], 0, archive, include_sources=True, active_case=case
        )
        assert not result["missing_sources"]
        assert hashlib.sha256(source.read_bytes()).digest() == digest
    finally:
        case.close()
    source.unlink()
    Path(document.path).unlink()
    target = InvestigationLibrary(tmp_path / "another location" / "cases")
    imported = import_package(target, archive)["case"]
    snapshots, active = read_session(target.session_path(imported))
    assert active == 0
    restored = Case(snapshots[0].path)
    try:
        assert restored.info == snapshots[0].source_info
        assert restored.bookmarks() == {1: "Note <exacte>"}
        assert snapshots[0].view.search == "élève" and snapshots[0].header_state == b"header"
        assert Path(restored.info["path"]).read_text().endswith(",élève,0009007199254740993\n")
        assert restored.page(View())[0][-1] == "0009007199254740993"
        nested, _ = read_session(
            Path(imported["active_collection"]) / "collection.fireblade-session"
        )
        assert nested[0].path == snapshots[0].path and nested[0].source_info == restored.info
    finally:
        restored.close()


def test_changed_source_refuses_export_and_keeps_previous_archive(tmp_path):
    library, data, document, case, source = prepared(tmp_path)
    archive = tmp_path / "case.fireblade-case"
    archive.write_bytes(b"previous valid archive")
    source.write_text("Timestamp,User,ID\nchanged,changed,2\n")
    try:
        with pytest.raises(ValueError, match="Empreinte"):
            export_package(
                library, data, [document], 0, archive, include_sources=True, active_case=case
            )
        assert archive.read_bytes() == b"previous valid archive"
        assert not list(tmp_path.glob("*.partial"))
    finally:
        case.close()


@pytest.mark.parametrize("damage", ["duplicate", "display"])
def test_invalid_snapshot_preserves_the_previous_package(tmp_path, damage):
    library, data, document, case, _ = prepared(tmp_path)
    case.close()
    archive = tmp_path / "case.fireblade"
    export_package(library, data, [document], 0, archive)
    previous = archive.read_bytes()
    closed = []
    if damage == "duplicate":
        alias = tmp_path / "cases" / ".." / "analysis.timeline"
        closed.append(replace(document, path=str(alias)))
    else:
        document = replace(document, web_display="invalid")
    with pytest.raises(ValueError):
        export_package(library, data, [document], 0, archive, closed_documents=closed)
    assert archive.read_bytes() == previous


def test_portable_package_carries_confirmed_evidence_and_omits_upload_previews(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Portable review")
    folder = library.folder(data["id"])
    evidence = folder / "evidence" / "batch"
    evidence.mkdir(parents=True)
    confirmed = evidence / "confirmed.csv"
    confirmed.write_text("ID\nconfirmed\n")
    preview = evidence / "pending.csv"
    preview.write_text("ID\npreview only\n")
    # Older portable cases may already carry an upload under case-extra.
    legacy = folder / "case-extra" / "evidence" / "batch"
    legacy.mkdir(parents=True)
    (legacy / "older-preview.csv").write_text("ID\nolder preview\n")
    case = Case(folder / "confirmed.timeline")
    try:
        info = case.import_csv(confirmed)
        document = AnalysisSnapshot(str(case.path), info, View(), b"")
    finally:
        case.close()
    data = library.save(data["id"], [document], 0, [], None, data["revision"])

    archive = tmp_path / "share.fireblade"
    export_package(
        library, data, [document], 0, archive, include_sources=True, include_case_files=True
    )
    with zipfile.ZipFile(archive) as package:
        names = {Path(member).name for member in package.namelist()}
    assert "pending.csv" not in names and "older-preview.csv" not in names
    restored = import_package(library, archive)["case"]
    tabs, _ = read_session(library.session_path(restored))
    restored_source = Path(tabs[0].source_info["path"])
    assert restored_source != confirmed and restored_source.read_bytes() == confirmed.read_bytes()


@pytest.mark.parametrize("include_sources", [True, False], ids=["carry-originals", "analyses-only"])
def test_generated_collection_carries_only_registered_uploads(tmp_path, include_sources):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Parsed collection")
    folder = library.folder(data["id"])
    inputs = folder / "evidence" / "batch"
    inputs.mkdir(parents=True)
    first, second, sidecar, loose, preview = [
        inputs / name
        for name in ("first.log", "second.log", "sidecar.log", "loose.log", "preview.log")
    ]
    for path in (first, second, sidecar, loose, preview):
        path.write_text(path.name)
    disk = inputs / "source.img"
    disk.write_bytes(b"synthetic disk source")
    collection = folder / "collections" / "parsed"
    collection.mkdir(parents=True)
    csv = collection / "parsed.csv"
    csv.write_text("ID\nconfirmed\n")
    case = Case(collection / "parsed.timeline")
    try:
        info = case.import_csv(csv)
        document = AnalysisSnapshot(str(case.path), info, View(), b"")
    finally:
        case.close()
    report = dict(
        source=str(inputs),
        sources=[str(inputs), str(loose)],
        disk=dict(source=str(disk)),
        output=str(collection),
        files=[
            dict(path=str(first), sha256=hashlib.sha256(first.read_bytes()).hexdigest()),
            dict(
                path=str(second),
                companions={str(sidecar): hashlib.sha256(sidecar.read_bytes()).hexdigest()},
            ),
        ],
    )
    (collection / "collection.json").write_text(json.dumps(report))
    data = library.save(
        data["id"],
        [document],
        0,
        [dict(path=str(collection), name="Parsed")],
        str(collection),
        data["revision"],
    )
    for generation in range(2):
        archive = tmp_path / f"portable-{generation}.fireblade"
        export_package(
            library,
            data,
            [document],
            0,
            archive,
            include_sources=include_sources,
            include_case_files=True,
        )
        with zipfile.ZipFile(archive) as packed:
            names = {Path(member).name for member in packed.namelist()}
        carried = {first.name, second.name, sidecar.name, loose.name, disk.name}
        assert names.intersection(carried) == (carried if include_sources else set())
        assert preview.name not in names
        data = import_package(library, archive)["case"]
        (document,), _ = read_session(library.session_path(data))
        if include_sources:
            restored_root = library.folder(data["id"])
            received = json.loads((Path(data["active_collection"]) / "collection.json").read_text())
            claimed_folder, claimed_file = map(Path, received["sources"])
            assert claimed_folder == Path(received["source"]) and claimed_folder.is_relative_to(
                restored_root
            )
            assert claimed_file.read_text() == loose.name and claimed_file.parent == claimed_folder
            restored_disk = Path(received["disk"]["source"])
            assert (
                restored_disk.parent == claimed_folder
                and restored_disk.read_bytes() == disk.read_bytes()
            )
            for record in received["files"]:
                path = Path(record["path"])
                assert path.parent == claimed_folder and path.read_text() == path.name
            (companion,) = received["files"][1]["companions"]
            assert Path(companion) == claimed_folder / sidecar.name


@pytest.mark.parametrize("release", [False, True], ids=["portable", "archive"])
def test_legacy_workbook_can_round_trip_through_case_backup(tmp_path, release):
    from openpyxl import Workbook

    from fireblade.core.case_storage import archive_and_release, restore_archive

    workbook = Workbook()
    workbook.active.append(["User", "Identifier"])
    workbook.active.append(["Alice", "000001"])
    source = tmp_path / "legacy.xlsx"
    workbook.save(source)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Legacy workbook", "")
    case = Case(library.folder(data["id"]) / "workbook.timeline")
    try:
        case.import_excel(source, "Sheet")
        document = AnalysisSnapshot(str(case.path), dict(case.info, label="Review"), View(), b"")
    finally:
        case.close()
    data = library.save(data["id"], [document], 0, [], None, data["revision"])

    archive = tmp_path / "workbook.fireblade-case"
    if release:
        archive_and_release(library, data["id"], archive)
        assert not Path(document.path).exists()
        restored = restore_archive(library, data["id"])["case"]
    else:
        export_package(library, data, [document], 0, archive, include_sources=True)
        restored = import_package(library, archive)["case"]
    snapshots, _ = read_session(library.session_path(restored))
    reopened = Case(snapshots[0].path)
    try:
        assert reopened.info == snapshots[0].source_info
        assert reopened.info["sha256"] == digest
        assert reopened.page(View())[0][1:] == ("Alice", "000001")
    finally:
        reopened.close()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest


def test_import_rejects_tampering_and_publishes_no_case(tmp_path):
    library, data, document, case, source = prepared(tmp_path)
    archive = tmp_path / "good.fireblade-case"
    try:
        export_package(library, data, [document], 0, archive, active_case=case)
    finally:
        case.close()
    bad = tmp_path / "bad.fireblade-case"
    with zipfile.ZipFile(archive) as original, zipfile.ZipFile(bad, "w") as rewritten:
        for item in original.infolist():
            payload = original.read(item)
            if item.filename.endswith(".timeline"):
                payload = payload[:-1] + bytes([payload[-1] ^ 1])
            rewritten.writestr(item, payload)
    target = InvestigationLibrary(tmp_path / "target")
    with pytest.raises(ValueError, match="SHA-256"):
        import_package(target, bad)
    assert target.list() == ([], [])
    assert not list(target.root.glob(".import-*"))


@pytest.mark.parametrize(
    "name",
    ["../outside", "/outside", "C:/outside", "a\\outside", "NUL.csv", "folder/file.", "folder/a?b"],
)
def test_unsafe_archive_paths_are_rejected(tmp_path, name):
    archive = tmp_path / "unsafe.fireblade-case"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr(name, b"bad")
    with pytest.raises(ValueError):
        import_package(InvestigationLibrary(tmp_path / "cases"), archive)
    assert not (tmp_path / "outside").exists()


def test_cancellation_keeps_existing_archive_and_cleans_staging(tmp_path):
    library, data, document, case, source = prepared(tmp_path)
    archive = tmp_path / "case.fireblade-case"
    archive.write_bytes(b"previous")
    cancelled = threading.Event()
    cancelled.set()
    try:
        with cancellation_scope(cancelled), pytest.raises(OperationCancelled):
            export_package(library, data, [document], 0, archive, active_case=case)
        assert archive.read_bytes() == b"previous"
        assert not list(tmp_path.glob("*.partial"))
    finally:
        case.close()


def test_relocation_preserves_source_values_headers_and_filter_literals(tmp_path):
    from fireblade.core.case_package import relocate

    original = "/old/source.csv"
    replacement = "/new/sources/0000.csv"
    value = dict(
        path=original,
        source=dict(path=original, headers=[original]),
        view=dict(search=original, filters=[dict(column=0, operator="eq", value=original)]),
        columns={"/old/analysis.timeline": 2},
        sources=["/old/analysis.timeline"],
    )
    result = relocate(
        value, {original: replacement, "/old/analysis.timeline": "/new/analysis.timeline"}
    )
    assert result["path"] == replacement and result["source"]["path"] == replacement
    assert result["source"]["headers"] == [original] and result["view"] == value["view"]
    assert result["columns"] == {"/new/analysis.timeline": 2} and result["sources"] == [
        "/new/analysis.timeline"
    ]


def test_relocation_keeps_native_batch_receipt_available_without_rewriting_command():
    from fireblade.core.case_package import relocate

    original = "/previous/collection/results/native-batch-id"
    relocated = "/restored/collection/results/native-batch-id"
    receipt = {
        "batch": {
            "manifest": original + "/batch.json",
            "log": original + "/parser.log",
        },
        "command": ["EvtxECmd", "-d", original],
    }
    result = relocate(receipt, {original: relocated})
    assert result["batch"]["manifest"] == relocated + "/batch.json"
    assert result["batch"]["log"] == relocated + "/parser.log"
    assert result["command"] == receipt["command"]


def test_import_size_budget_prevents_case_creation(tmp_path, monkeypatch):
    import fireblade.core.case_package as module

    library, data, document, case, source = prepared(tmp_path)
    archive = tmp_path / "case.fireblade-case"
    try:
        export_package(library, data, [document], 0, archive, active_case=case)
    finally:
        case.close()
    target = InvestigationLibrary(tmp_path / "target")
    monkeypatch.setattr(module, "MAX_BYTES", 1)
    with pytest.raises(ValueError, match="64 Gio"):
        import_package(target, archive)
    assert target.list() == ([], []) and not list(target.root.glob(".import-*"))


def test_ioc_hunts_survive_portable_case_without_rewriting_observations(tmp_path):
    from fireblade.core.ioc_hunt import parse_indicators
    from fireblade.core.ioc_results import HuntStore, discover_hunts, hunt
    from fireblade.core.workspace_reader import WorkspaceReader

    library, data, document, case, source = prepared(tmp_path)
    source.write_text(source.read_text() + "2026-01-02,example.org,2\n")
    case.close()
    case = Case(tmp_path / "ioc-analysis.timeline")
    case.import_csv(source)
    document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = hunt(
        WorkspaceReader([document], active=case),
        parse_indicators("example.org"),
        library.folder(data["id"]) / "IOC-hunts",
    )
    original = store.page()["rows"][0][6:10]
    store.close()
    archive = tmp_path / "case.fireblade-case"
    try:
        export_package(
            library, data, [document], 0, archive, include_sources=True, active_case=case
        )
    finally:
        case.close()
    target = InvestigationLibrary(tmp_path / "restored")
    result = import_package(target, archive)
    runs, errors = discover_hunts(target.folder(result["case"]["id"]) / "IOC-hunts")
    assert len(runs) == 1 and not errors
    restored = HuntStore(runs[0]["path"])
    try:
        assert restored.page()["rows"][0][6:10] == original
        assert Path(restored.sources()[0]["path"]).is_file()
        assert restored.sources()[0]["path"] != document.path
        assert Path(restored.sources()[0]["info"]["path"]).is_file()
    finally:
        restored.close()


def test_coverage_history_and_last_audit_are_transported_with_references(tmp_path):
    from fireblade.core.coverage import (
        FORMAT,
        audit,
        event,
        load_report,
        load_state,
        save_report,
        save_state,
    )
    from fireblade.core.workspace_reader import WorkspaceReader

    library, data, document, case, source = prepared(tmp_path)
    folder = library.folder(data["id"])
    save_state(
        folder / "coverage-state.json",
        dict(
            format=FORMAT,
            version=1,
            events=[
                event(
                    "Import", "info", "Original " + str(source), document.path, source=str(source)
                )
            ],
            dropped=0,
        ),
    )
    report = audit(WorkspaceReader([document], active=case))
    save_report(folder / "coverage-last.json", report)
    archive = tmp_path / "case.fireblade-case"
    try:
        export_package(
            library, data, [document], 0, archive, include_sources=True, active_case=case
        )
    finally:
        case.close()
    target = InvestigationLibrary(tmp_path / "new-cases")
    result = import_package(target, archive)
    restored = target.folder(result["case"]["id"])
    state = load_state(restored / "coverage-state.json")
    last = load_report(restored / "coverage-last.json")
    assert state["events"][0]["reason"] == "Original " + str(source)
    assert (
        Path(state["events"][0]["path"]).is_file() and state["events"][0]["path"] != document.path
    )
    assert Path(last["sources"][0]["path"]).is_file() and last["stale"]


def test_export_snapshots_locked_database_and_preserves_derived_columns(tmp_path, monkeypatch):
    library, data, document, case, source = prepared(tmp_path)
    archive = tmp_path / "snapshot.fireblade-case"
    original_open = Path.open

    def reject_live_database_read(path, mode="r", *args, **kwargs):
        if path.resolve() == case.path.resolve() and "r" in mode:
            raise PermissionError("Simulated Windows DuckDB file lock")
        return original_open(path, mode, *args, **kwargs)

    try:
        case.add_derived_columns(
            [dict(name="UserCopy", operation="expression", expression="[User]")]
        )
        expected = case.page(View())
        monkeypatch.setattr(Path, "open", reject_live_database_read)
        export_package(library, data, [document], 0, archive, active_case=case)
        assert case.page(View()) == expected
        case.bookmark(1, "Still writable after snapshot")
        assert case.bookmarks()[1] == "Still writable after snapshot"
    finally:
        case.close()
    imported_library = InvestigationLibrary(tmp_path / "imported")
    imported = import_package(imported_library, archive)["case"]
    snapshots, _ = read_session(imported_library.session_path(imported))
    restored = Case(snapshots[0].path)
    try:
        assert restored.page(View()) == expected
        assert restored.headers[-1] == "UserCopy"
        assert restored.bookmarks()[1] == "Note <exacte>"
    finally:
        restored.close()


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 13 + b"\x00" * 20


def test_the_workspace_and_the_destruction_certificate_travel_with_the_case(tmp_path):
    library, data, document, case, source = prepared(tmp_path)
    folder = library.folder(data["id"])
    case_workspace.add_action(
        folder,
        "Réinitialiser les comptes",
        owner="client",
        status="waiting_client",
        intervenant="Direction SI",
        machine="SRV-DC01",
    )
    case_workspace.add_ioc(folder, "evil.example", status="confirmed", machine="SRV-DC01")

    def client(workspace):
        workspace["client"].update(name="ACME", reference="REF-1")

    case_workspace.mutate(folder, client)
    evidence = folder / "preuves"
    evidence.mkdir()
    victim = evidence / "journal.txt"
    victim.write_text("preuve" * 40)
    record = destruction.destroy(destruction.plan([victim], folder), "dod3", operator="op")
    photo = tmp_path / "photo.png"
    photo.write_bytes(PNG)
    record["attachments"] = destruction_certificate.store_attachments(folder, [photo], ["Capture"])
    destruction.store_record(folder, record)
    try:
        archive = tmp_path / "case.fireblade-case"
        export_package(
            library,
            data,
            [document],
            0,
            archive,
            include_sources=True,
            active_case=case,
            include_extra_files=True,
        )
    finally:
        case.close()

    target = InvestigationLibrary(tmp_path / "ailleurs" / "cases")
    imported = import_package(target, archive)["case"]
    restored_folder = target.folder(imported["id"])
    restored = case_workspace.load(restored_folder)
    assert restored["client"]["name"] == "ACME" and restored["client"]["reference"] == "REF-1"
    assert restored["actions"][0]["title"] == "Réinitialiser les comptes"
    assert restored["actions"][0]["intervenant"] == "Direction SI"
    assert restored["iocs"][0]["value"] == "evil.example"
    records = destruction.load_records(restored_folder)
    assert records and records[0]["files"][0]["sha256_before"]
    attachment = (
        case_workspace.data_folder(restored_folder) / records[0]["attachments"][0]["relative"]
    )
    assert attachment.is_file(), "the photo did not travel with the case"
    html = destruction_certificate.build(records[0], case_folder=restored_folder)["html"]
    assert "data:image/png;base64," in html


def test_a_package_keeps_the_names_of_the_files_it_carries(tmp_path):
    library, data, document, case, source = prepared(tmp_path)
    try:
        archive = tmp_path / "named.fireblade-case"
        export_package(
            library, data, [document], 0, archive, include_sources=True, active_case=case
        )
    finally:
        case.close()
    with zipfile.ZipFile(archive) as package:
        members = [name for name in package.namelist() if name.startswith("sources/")]
    assert members == ["sources/0000/source.csv"], members
    source.unlink()
    Path(document.path).unlink()
    target = InvestigationLibrary(tmp_path / "elsewhere" / "cases")
    imported = import_package(target, archive)["case"]
    snapshots, _ = read_session(target.session_path(imported))
    assert Path(snapshots[0].source_info["path"]).name == "source.csv"


def test_a_name_windows_refuses_falls_back_to_the_number():
    from fireblade.core.case_package import source_member

    assert source_member(3, Path("/e/CarsDB.db")) == "sources/0003/CarsDB.db"
    assert source_member(4, Path("/e/$MFT")) == "sources/0004/$MFT"
    assert source_member(5, Path("/e/odd.TXT ")) == "sources/0005.txt"
    assert source_member(6, Path("/e/CON.txt")) == "sources/0006.txt"


def test_portable_case_retains_its_column_visibility_preference(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    case = library.create("Column settings")
    case = library.update(case["id"], hide_empty_columns=True)
    library.set_column_hidden(case["id"], "ApplicationName", True)
    case = library.read(case["id"])
    package = tmp_path / "columns.fireblade-case"
    export_package(library, case, [], -1, package)
    restored = import_package(library, package)["case"]
    assert restored.get("hide_empty_columns") is True
    assert restored.get("empty_column_revision") == 1
    assert restored.get("hidden_columns") == ["ApplicationName"]
