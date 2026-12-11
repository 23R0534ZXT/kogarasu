"""The HTTP service reads a real case written the way the desktop writes it."""

import csv
import json

import pytest

from fireblade.core.engine import Case
from fireblade.core.investigations import InvestigationLibrary
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.sessions import read_session
from fireblade.web.service import Library, ServiceError


def _write_csv(path):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp", "Artifact", "User", "SourceIP"])
        writer.writerows(
            [
                ["2026-11-02T10:00:00Z", "EVTX", "alice", "192.0.2.10"],
                ["2026-11-02T10:01:00Z", "EVTX", "bob", "192.0.2.20"],
                ["2026-11-02T10:02:00Z", "Prefetch", "alice", ""],
            ]
        )


@pytest.fixture()
def case_with_analysis(tmp_path):
    """Build a case the same way the desktop does: folder, analysis, session."""
    root = tmp_path / "cases"
    root.mkdir()
    library = InvestigationLibrary(root)
    data = library.create("Test case", "Written by the test", "windows")
    identifier = data["id"]
    folder = library.folder(identifier)
    analysis = folder / "analysis-1.duckdb"
    source = tmp_path / "rows.csv"
    _write_csv(source)
    case = Case(analysis)
    try:
        case.import_csv(source)
        info = dict(case.info)
    finally:
        case.close()
    snapshot = AnalysisSnapshot(path=str(analysis), source_info=info, view=View(), header_state=b"")
    library.save(identifier, [snapshot], 0, [], None, data["revision"])
    return root, identifier


def test_cases_are_listed(case_with_analysis):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        payload = service.cases()
        assert [item["id"] for item in payload["cases"]] == [identifier]
        assert payload["cases"][0]["name"] == "Test case"
    finally:
        service.close()


def test_analysis_columns_and_rows(case_with_analysis):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        detail = service.case(identifier)
        assert len(detail["analyses"]) == 1
        payload = service.rows(identifier, 0, limit=50)
        assert payload["columns"][0] == "__row_id"
        assert payload["columns"][1:] == ["Timestamp", "Artifact", "User", "SourceIP"]
        assert payload["total"] == 3
        assert len(payload["rows"]) == 3
        assert payload["rows"][0][2] == "EVTX"
    finally:
        service.close()


def test_bookmarks_and_cell_notes_have_stable_record_order(case_with_analysis):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        service.set_preferences({"query_threads": 4})
        case = service._case_for(identifier, 0)
        case.bookmark_many([3, 1, 2], mode="mark")
        case.set_cell_note(3, 2, "Last")
        case.set_cell_note(1, 2, "Second")
        case.set_cell_note(1, 0, "First")
        assert [mark["row_id"] for mark in service.bookmarks(identifier, 0)["bookmarks"]] == [
            1,
            2,
            3,
        ]
        assert list(case.bookmarks([3, 1])) == [1, 3]
        assert list(case.cell_notes()) == [(1, 0), (1, 2), (3, 2)]
    finally:
        service.close()


def test_grid_page_reads_only_its_bookmarks_and_requested_display(case_with_analysis, monkeypatch):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        service.bookmark(identifier, 0, 1, mode="mark")
        service.bookmark(identifier, 0, 3, "Far row")
        service.bookmark(identifier, 0, 2, "Cell only", column=1)
        service.save_display(identifier, 0, {"hidden": [2]})
        case = service._case_for(identifier, 0)
        read = case.bookmarks

        def page_bookmarks(row_ids=None):
            assert row_ids is not None, "A grid page must never read every bookmark"
            return read(row_ids)

        monkeypatch.setattr(case, "bookmarks", page_bookmarks)

        def unrelated_metadata(*args, **kwargs):
            pytest.fail("A page fetched every saved view or resolved unrelated source files")

        monkeypatch.setattr(case, "views", unrelated_metadata)
        monkeypatch.setattr(service, "_analyses", unrelated_metadata)
        first = service.rows(identifier, 0, limit=1, include_display=True)
        assert first["row_bookmarks"] == {"1": ""}
        assert first["bookmark_count"] == 2
        assert first["display"]["hidden"] == [2]
        filtered = service.rows(identifier, 0, search="bob")
        assert filtered["row_bookmarks"] == {}
        assert filtered["cell_notes"] == {"2": {"1": "Cell only"}}
        assert filtered["bookmark_count"] == 2
        assert "display" not in filtered
        late = service.rows(identifier, 0, offset=1, limit=1, bookmarks_only=True)
        assert late["row_bookmarks"] == {"3": "Far row"}
        assert service.rows(identifier, 0, groups=[1])["row_bookmarks"] == {}
        assert service.bookmark(identifier, 0, 3, "")["bookmark_count"] == 1
        assert service.bookmark(identifier, 0, 1, "")["bookmark_count"] == 0
    finally:
        service.close()


def test_delayed_cell_and_layout_edits_verify_the_original_source(case_with_analysis):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        with pytest.raises(ServiceError, match="source analysis changed"):
            service.cell_note(
                identifier, 0, 1, 0, "Wrong source", recorded_path="old/source.duckdb"
            )
        with pytest.raises(ServiceError, match="source analysis changed"):
            service.save_display(
                identifier, 0, {"hidden": [2], "recorded_path": "old/source.duckdb"}
            )
        with pytest.raises(ServiceError, match="source analysis changed"):
            service.row_mark(identifier, 0, 1, "H", "High", "", recorded_path="old/source.duckdb")
        assert service.cell_notes(identifier, 0)["notes"] == {}
        assert service.display(identifier, 0)["hidden"] == []
    finally:
        service.close()


def test_rule_prefetch_skips_full_source_statistics(case_with_analysis, monkeypatch):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        service.save_rules(
            identifier,
            0,
            [
                {
                    "column": 1,
                    "operator": "eq",
                    "value": "EVTX",
                    "statistic": "top",
                    "stat_rank": "1",
                }
            ],
        )
        monkeypatch.setattr(service, "_resolve_statistic", lambda *args: pytest.fail("full scan"))
        rules = service.rules(identifier, 0, resolve=False)["rules"]
        assert rules[0]["statistic"] == "top"
        assert "resolved" not in rules[0]
    finally:
        service.close()


def test_opening_one_source_does_not_resolve_other_analysis_files(case_with_analysis, monkeypatch):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        recorded = service.case(identifier)["analyses"][0]["recorded_path"]
        monkeypatch.setattr(service, "_analyses", lambda *args: pytest.fail("unrelated sources"))
        page = service.rows(identifier, 0, limit=1, include_display=True)
        assert page["total"] == 3
        assert (
            service.bookmark(identifier, 0, 1, "Saved", recorded_path=recorded)["note"] == "Saved"
        )
    finally:
        service.close()


def test_open_handle_follows_session_saved_by_another_writer(case_with_analysis, tmp_path):
    root, identifier = case_with_analysis
    catalog = InvestigationLibrary(root)
    metadata = catalog.read(identifier)
    first, _ = read_session(catalog.session_path(metadata))
    source = tmp_path / "replacement.csv"
    source.write_text("Evidence\nReplacement record\n")
    replacement = catalog.folder(identifier) / "replacement.duckdb"
    db = Case(replacement)
    try:
        db.import_csv(source)
        second = AnalysisSnapshot(str(replacement), dict(db.info), View(), b"")
    finally:
        db.close()

    service = Library(root)
    try:
        assert service.rows(identifier, 0)["total"] == 3
        metadata = catalog.save(identifier, [second], 0, [], None, metadata["revision"])
        # The edit may arrive before the first page of the replacement source.
        service.bookmark(identifier, 0, 1, "Replacement note", recorded_path=second.path)
        page = service.rows(identifier, 0)
        assert page["rows"] == [[1, "Replacement record"]]
        assert page["row_bookmarks"] == {"1": "Replacement note"}
        catalog.save(identifier, first, 0, [], None, metadata["revision"])
        restored = service.rows(identifier, 0)
        assert restored["total"] == 3
        assert restored["row_bookmarks"] == {}
    finally:
        service.close()


def test_search_and_column_filter(case_with_analysis):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        found = service.rows(identifier, 0, search="alice")
        assert found["total"] == 2
        filtered = service.rows(identifier, 0, filters=[(1, "contains", "Prefetch")])
        assert filtered["total"] == 1
        # Column 0 of a row is the row identifier, so the Artifact header sits at index 2.
        assert filtered["rows"][0][2] == "Prefetch"
        sorted_rows = service.rows(identifier, 0, sort=1, descending=True)
        assert [row[2] for row in sorted_rows["rows"]] == ["Prefetch", "EVTX", "EVTX"]
    finally:
        service.close()


def test_unknown_analysis_is_refused(case_with_analysis):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        with pytest.raises(ServiceError):
            service.rows(identifier, 7)
        with pytest.raises(ServiceError):
            service.rows(identifier, 0, filters=[(0, "nonsense", "x")])
        with pytest.raises(ServiceError):
            service.rows(identifier, 0, filters=[(99, "contains", "x")])
    finally:
        service.close()


def test_export_writes_a_csv(case_with_analysis):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        target = service.export(identifier, 0)
        text = target.read_text(encoding="utf-8-sig")
        assert "alice" in text and "192.0.2.20" in text
        assert len(text.strip().splitlines()) >= 4
    finally:
        service.close()
        for path in target.parent.glob("fireblade-*.csv"):
            path.unlink(missing_ok=True)


def _write_profile_csv(path):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            ["TimeCreated", "EventId", "Level", "Provider", "Channel", "Computer", "MapDescription"]
        )
        writer.writerow(
            [
                "2026-11-02T10:00:00Z",
                "4624",
                "Information",
                "Microsoft-Windows-Security-Auditing",
                "Security",
                "PC-1",
                "logon",
            ]
        )


def test_preview_shows_columns_and_profile(case_with_analysis, tmp_path):
    """The preview answers before the import: columns, profile, mapping, sample."""
    root, identifier = case_with_analysis
    source = tmp_path / "evtx-export.csv"
    _write_profile_csv(source)
    service = Library(root)
    try:
        before = len(service.case(identifier)["analyses"])
        preview = service.preview_source(source)
        assert preview["kind"] == "table"
        assert preview["profile"] == "EvtxECmd"
        # A UTF-8 BOM must not survive into the first column name.
        assert preview["columns"][0]["name"] == "TimeCreated"
        assert preview["columns"][0]["role"] == "timestamp"
        assert preview["mapping"]["sort"] == "TimeCreated"
        assert preview["mapping"]["timestamps"] == ["TimeCreated"]
        assert preview["rows"][0][1] == "4624"
        # Nothing was read into the case by the preview.
        assert len(service.case(identifier)["analyses"]) == before
    finally:
        service.close()


def test_preview_names_the_reader_of_an_artifact(case_with_analysis, tmp_path):
    root, _identifier = case_with_analysis
    source = tmp_path / "sample.evtx"
    source.write_bytes(b"ElfFile\x00" + b"\x00" * 64)
    service = Library(root)
    try:
        preview = service.preview_source(source)
        assert preview["kind"] == "artifact"
        assert preview["readers"] == ["EvtxECmd"]
        assert preview["columns"] == []
    finally:
        service.close()


def test_actions_export_is_a_csv(case_with_analysis):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        service.add_action(
            identifier,
            {"title": "Ask the client for DNS logs", "owner": "client", "priority": "high"},
        )
        text = service.actions_csv(identifier)
        lines = [line for line in text.splitlines() if line]
        assert lines[0].startswith("id,title,detail,owner,status,priority")
        assert "Ask the client for DNS logs" in lines[1]
    finally:
        service.close()


def _write_french_csv(path, delimiter=";", encoding="cp1252"):
    """A French export: semicolons, and an accent cp1252 alone can decode."""
    with path.open("w", encoding=encoding, newline="") as stream:
        writer = csv.writer(stream, delimiter=delimiter)
        writer.writerow(["Horodatage", "Evenement", "Utilisateur"])
        writer.writerows(
            [
                ["2026-11-02T10:00:00Z", "ouverture de session", "élève"],
                ["2026-11-02T10:01:00Z", "connexion", "bob"],
            ]
        )


def test_preview_reads_the_chosen_encoding_and_separator(case_with_analysis, tmp_path):
    """The desktop offers a separator and an encoding; the preview must honour them."""
    root, _identifier = case_with_analysis
    source = tmp_path / "poste-fr.csv"
    _write_french_csv(source)
    service = Library(root)
    try:
        detected = service.preview_source(source)
        assert detected["delimiter"] == "semicolon"
        assert detected["encoding"] in ("utf-8", "utf-8-sig")
        # Read as UTF-8, the cp1252 accent is a replacement character.
        assert "\ufffd" in detected["rows"][0][2]
        chosen = service.preview_source(source, delimiter=";", encoding="cp1252")
        assert chosen["delimiter"] == "semicolon"
        assert chosen["encoding"] == "cp1252"
        assert chosen["columns"][0]["name"] == "Horodatage"
        assert chosen["rows"][0][2] == "élève"
        # A separator that is not the file's gives one column: the analyst sees it.
        wrong = service.preview_source(source, delimiter=",")
        assert len(wrong["columns"]) == 1
    finally:
        service.close()


def test_import_uses_the_chosen_encoding(case_with_analysis, tmp_path):
    """The option is not only shown: the imported row carries the accent."""
    root, identifier = case_with_analysis
    source = tmp_path / "poste-fr-import.csv"
    _write_french_csv(source)
    service = Library(root)
    try:
        service.import_source(identifier, source, delimiter=";", encoding="cp1252")
        detail = service.case(identifier)
        analyses = detail["analyses"]
        assert len(analyses) == 2
        payload = service.rows(identifier, len(analyses) - 1, limit=20)
        assert "Utilisateur" in payload["columns"]
        column = payload["columns"].index("Utilisateur")
        assert any(row[column] == "élève" for row in payload["rows"])
    finally:
        service.close()


def test_closing_an_analysis_leaves_the_others_and_its_file(case_with_analysis, tmp_path):
    """Closing a view is not deleting: the other analyses and the file survive."""
    root, identifier = case_with_analysis
    extra = tmp_path / "second.csv"
    _write_csv(extra)
    service = Library(root)
    try:
        service.import_source(identifier, extra)
        assert len(service.case(identifier)["analyses"]) == 2
        path = service.case(identifier)["analyses"][0]["path"]
        service.close_analysis(identifier, 0)
        remaining = service.case(identifier)["analyses"]
        assert len(remaining) == 1
        from pathlib import Path as _Path

        assert _Path(path).is_file(), "closing an analysis must not delete its file"
        # The one left is the imported analysis, not a stale copy of the closed one.
        assert remaining[0]["path"] != path
    finally:
        service.close()


def test_an_export_is_named_after_the_case_and_the_analysis(case_with_analysis):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        name = service.export_name(identifier, 0, "csv")
        assert name.startswith("Test-case_") and name.endswith(".csv"), name
        assert "analysis-0" not in name and identifier[:8] not in name
        assert service.export_name("missing", 3, "xlsx").endswith("analysis-3.xlsx")
    finally:
        service.close()


def test_a_folder_preview_counts_every_file_and_lists_a_bounded_number(tmp_path, monkeypatch):
    from pathlib import Path

    root = tmp_path / "cases"
    root.mkdir()
    folder = tmp_path / "collection"
    folder.mkdir()
    for number in range(230):
        (folder / f"log-{number:03}.txt").write_text("x\n", encoding="utf-8")
    service = Library(root)
    original_stat = Path.stat

    def stat_without_rescanning_omitted_file(path, *args, **kwargs):
        assert path.name != "log-229.txt", "Use the directory entry for omitted files"
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_without_rescanning_omitted_file)
    try:
        preview = service.preview_source(str(folder))
        assert preview["kind"] == "folder"
        assert preview["count"] == 230 and len(preview["files"]) == 200
        assert [item["name"] for item in preview["files"]] == [
            f"log-{n:03}.txt" for n in range(200)
        ]
    finally:
        service.close()


def test_folder_preview_opens_each_sample_once(tmp_path, monkeypatch):
    from pathlib import Path

    root = tmp_path / "cases"
    root.mkdir()
    folder = tmp_path / "evidence"
    folder.mkdir()
    sources = {
        folder / "records.csv": (b"Name,Count\nitem,1\n", ["native"]),
        folder / "notes.txt": (b"Evidence note\n", ["Files"]),
        folder / "opaque.bin": (b"\x00\x01\x02\xff", ["Inventory"]),
    }
    for path, (content, _readers) in sources.items():
        path.write_bytes(content)
    original = Path.open
    reads = []

    def observe(path, *args, **kwargs):
        if path in sources:
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    service = Library(root)
    try:
        preview = service.preview_source(folder)
        assert preview["count"] == len(sources)
        assert [(item["name"], item["readers"]) for item in preview["files"]] == [
            (path.name, sources[path][1]) for path in sorted(sources)
        ]
        assert reads == sorted(sources)
    finally:
        service.close()


def test_a_disk_walk_speaks_english_and_a_missing_source_is_refused_plainly(tmp_path):
    from fireblade.web.service import _english_disk_message

    assert _english_disk_message("Extraction en lecture seule : /$MFT") == (
        "Read-only extraction: /$MFT"
    )
    assert _english_disk_message("Découverte : 300 fichiers · 4 artefacts copiés · /x/y") == (
        "Discovery: 300 files · 4 artifacts copied · /x/y"
    )
    root = tmp_path / "cases"
    root.mkdir()
    service = Library(root)
    try:
        identifier = InvestigationLibrary(root).create("Disks", "", "windows")["id"]
        with pytest.raises(ServiceError, match="does not exist on the server"):
            service.start_disk_job(identifier, str(tmp_path / "nothing"), "image")
    finally:
        service.close()


def test_a_history_entry_says_what_state_it_holds(case_with_analysis):
    root, identifier = case_with_analysis
    service = Library(root)
    try:
        folder = service.library.folder(identifier) / "History"
        folder.mkdir(exist_ok=True)
        (folder / "c4659be8d603482bba721c8c06a51784.json").write_text(
            json.dumps({"format": "fireblade-case", "analysis_count": 3, "status": "open"}),
            encoding="utf-8",
        )
        entry = next(
            item
            for item in service.history(identifier)["entries"]
            if item["name"].startswith("c4659be8")
        )
        assert entry["label"] == "Case state — 3 analysis(es), status open"
        assert entry["name"].endswith(".json")
    finally:
        service.close()


def test_tracking_projects_tagged_records_into_office_exports(case_with_analysis):
    from io import BytesIO

    from fastapi.testclient import TestClient
    from openpyxl import load_workbook

    from fireblade.web.server import create_app

    root, identifier = case_with_analysis
    base = f"/api/cases/{identifier}/tracking"
    with TestClient(create_app(root)) as client:
        row = client.get(base + "/row", params={"analysis": 0, "row": 1, "column": 3})
        assert row.status_code == 200, row.text
        assert row.json()["selection"] == "192.0.2.10"
        assert row.json()["time"] == "2026-11-02T10:00:00+00:00"
        event = client.post(
            base + "/events",
            json={
                "analysis": 0,
                "row": 1,
                "column": 3,
                "machine": "host-a",
                "tags": ["Network"],
                "kind": "connection",
                "direction": "inbound",
                "source_ip": "192.0.2.10",
                "destination_ip": "192.0.2.20",
                "description": "=1+1",
            },
        )
        assert event.status_code == 200, event.text
        launched = client.post(
            base + "/events",
            json={
                "analysis": 0,
                "row": 2,
                "machine": "HOST-A",
                "tags": ["Network"],
                "kind": "file_creation",
                "file": "example.txt",
                "description": "File created",
            },
        )
        assert launched.status_code == 200, launched.text
        assert (
            client.post(
                base + "/events",
                json={
                    "analysis": 0,
                    "row": 3,
                    "machine": "host-a",
                    "tags": ["Other"],
                    "verdict": "false_positive",
                },
            ).status_code
            == 200
        )
        payload = client.get(base, params={"tag": "network"}).json()
        assert len(payload["events"]) == 2
        assert payload["connections"][0]["followed_by"] == [launched.json()["id"]]
        assert len(client.get(base, params={"fp": "true"}).json()["events"]) == 3
        assert client.get(base, params={"tag": "absent"}).json()["events"] == []

        indicator = {"analysis": 0, "row": 1, "column": 3, "declare": True, "machine": "host-a"}
        for _ in range(2):
            response = client.post(base + "/indicator", json=indicator)
            assert response.status_code == 200, response.text
        origins = client.get(base.removesuffix("tracking") + "workspace").json()["iocs"][0][
            "observations"
        ]
        assert len(origins) == 1
        assert origins[0]["column"] == "SourceIP"
        assert origins[0]["line"] == 1

        xlsx = client.get(base + "/export/xlsx", params={"tag": "Network"})
        assert xlsx.status_code == 200, xlsx.text
        workbook = load_workbook(BytesIO(xlsx.content))
        assert workbook.sheetnames == [
            "Actions",
            "Chronologie",
            "Eléments récoltés",
            "IoCs",
            "Postes compromis",
            "Comptes compromis",
        ]
        assert workbook["Chronologie"]["D2"].value == "=1+1 · 192.0.2.10 → 192.0.2.20 (inbound)"
        assert workbook["Chronologie"]["D2"].data_type == "s"
        assert "SourceIP" in workbook["IoCs"]["C2"].value

        from docx import Document

        report = client.get(base + "/export/docx", params={"tag": "Network"})
        assert report.status_code == 200, report.text
        doc = Document(BytesIO(report.content))
        assert "Résumé exécutif" in [paragraph.text for paragraph in doc.paragraphs]
        assert any(
            cell.text == "File created · example.txt"
            for table in doc.tables
            for row in table.rows
            for cell in row.cells
        )


def test_tracking_keeps_the_original_row_across_layouts(tmp_path):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Layouts", "", "windows")["id"]
    source = tmp_path / "input"
    source.mkdir()
    for name, value in (("a", "first"), ("b", "second")):
        (source / f"{name}.csv").write_text(
            f"Timestamp,Host,Event\n2026-11-02T10:00:00Z,PC1,{value}\n"
        )
    base = f"/api/cases/{identifier}"
    with TestClient(create_app(root)) as client:
        imported = client.post(
            base + "/import", json={"source": str(source), "organization": "combined"}
        )
        assert imported.status_code == 200, imported.text
        event = client.post(
            base + "/tracking/events",
            json={
                "analysis": 0,
                "row": 2,
                "description": "Kept through layout change",
                "tags": ["Test"],
            },
        )
        assert event.status_code == 200, event.text
        saved = event.json()
        assert saved["origin"]["line"] == 1
        assert saved["origin"]["file"].endswith("b.csv")

        change = client.post(base + "/reorganize", json={"mode": "files"})
        assert change.status_code == 200, change.text
        analysis = next(e for e in client.get(base).json()["analyses"] if "b.csv" in e["label"])
        marked = client.post(
            base + f"/analyses/{analysis['index']}/bookmark",
            json={"row_id": 1, "note": "Added note"},
        )
        assert marked.status_code == 200, marked.text
        with_existing = client.post(
            base + "/tracking/bookmarks", json={"analysis": analysis["index"]}
        )
        assert with_existing.status_code == 200, with_existing.text
        assert with_existing.json() == {"added": 0, "already_tagged": 1}
        found = client.get(base + "/tracking/row", params={"analysis": analysis["index"], "row": 1})
        assert found.status_code == 200, found.text
        assert found.json()["event"]["id"] == saved["id"]


def test_incident_context_and_verified_destruction_word_documents(tmp_path):
    from io import BytesIO
    from pathlib import Path

    from docx import Document
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Synthetic intake", "", "windows")["id"]
    base = f"/api/cases/{identifier}"
    with TestClient(create_app(root)) as client:
        updated = client.put(
            base + "/incident-context",
            json={
                "discovered": "2026-11-27T13:00:00Z",
                "description": "Synthetic report narrative.",
            },
        )
        assert updated.status_code == 200, updated.text
        invalid = client.put(base + "/incident-context", json={"discovered": "yesterday"})
        assert invalid.status_code == 400
        exported = client.get(base + "/incident-context.docx")
        assert exported.status_code == 200, exported.text
        intake = Document(BytesIO(exported.content))
        assert any(
            "Synthetic report narrative." in cell.text
            for table in intake.tables
            for row in table.rows
            for cell in row.cells
        )

        erased = client.post(
            base + "/destroy",
            json={
                "confirmation": "Synthetic intake",
                "operator": "Examiner",
                "witness": "Witness",
                "certificate_folder": str(tmp_path / "certificates"),
            },
        )
        assert erased.status_code == 200, erased.text
        payload = erased.json()
        assert Path(payload["certificate"]).exists()
        word = Document(payload["certificate_word"])
        assert any(
            "Vérifié et supprimé" == cell.text
            for table in word.tables
            for row in table.rows
            for cell in row.cells
        )


def test_scenario_links_exact_process_identity_between_artifacts(tmp_path):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Synthetic correlation", "", "windows")["id"]
    files = tmp_path / "evidence"
    files.mkdir()
    (files / "sysmon-process.csv").write_text(
        "Timestamp,Host,Provider,EventID,ProcessGuid,Image\n"
        "2026-11-27T13:00:00Z,PC1,Microsoft-Windows-Sysmon,1,{84a0f4bd-b4fe-4fd7-9e90-d57ed37e6122},program.exe\n"
        "2026-11-27T13:00:00Z,PC2,Microsoft-Windows-Sysmon,1,{84a0f4bd-b4fe-4fd7-9e90-d57ed37e6122},elsewhere.exe\n"
    )
    (files / "edr-network.csv").write_text(
        "Timestamp,DeviceName,ActionType,ProcessGuid,RemoteIP\n"
        "2026-11-27T13:01:00Z,PC1,ConnectionSuccess,84A0F4BD-B4FE-4FD7-9E90-D57ED37E6122,192.0.2.4\n"
    )
    (files / "edr-file.csv").write_text(
        "Timestamp,DeviceName,ActionType,ProcessGuid,FileName\n"
        "2026-11-27T13:02:00Z,PC1,FileCreated,84A0F4BD-B4FE-4FD7-9E90-D57ED37E6122,note.txt\n"
        "2026-11-27T12:55:00Z,PC1,FileCreated,84A0F4BD-B4FE-4FD7-9E90-D57ED37E6122,older.txt\n"
    )
    (files / "unrelated-namespace.csv").write_text(
        "Timestamp,DeviceName,ActionType,InitiatingProcessUniqueId,FileName\n"
        "2026-11-27T13:02:00Z,PC1,FileCreated,84A0F4BD-B4FE-4FD7-9E90-D57ED37E6122,different-id-space.txt\n"
    )
    base = f"/api/cases/{identifier}"
    with TestClient(create_app(root)) as client:
        imported = client.post(
            base + "/import", json={"source": str(files), "organization": "files"}
        )
        assert imported.status_code == 200, imported.text
        response = client.get(base + "/scenario")
        assert response.status_code == 200, response.text
        result = response.json()
        nodes = {node["id"]: node for node in result["nodes"]}
        assert result["scanned"] == 4
        assert len(result["edges"]) == 2
        assert {nodes[e["target"]]["detail"] for e in result["edges"]} == {"192.0.2.4", "note.txt"}
        assert {nodes[e["source"]]["host"] for e in result["edges"]} == {"PC1"}
        analyses = {
            item["index"]: item["recorded_path"]
            for item in client.get(base).raise_for_status().json()["analyses"]
        }
        for node in nodes.values():
            assert node["recorded_path"] == analyses[node["analysis"]]
            proof = client.get(
                base + "/tracking/row",
                params={
                    "analysis": node["analysis"],
                    "row": node["row"],
                    "recorded_path": node["recorded_path"],
                },
            )
            assert proof.is_success, proof.text


def test_rewrite_rejects_a_proposal_that_changes_identifiers(monkeypatch):
    import httpx

    from fireblade.web import tracking

    service = "http://local-model/v1/chat/completions"
    monkeypatch.setenv("FIREBLADE_REWRITE_URL", service)
    monkeypatch.setenv("FIREBLADE_REWRITE_MODEL", "example")
    draft = "A log showed a connection from 192.0.2.17 to SRV-01 at 14:05 UTC."
    suggestion = "The log recorded a connection from 192.0.2.17 to SRV-01 at 14:05 UTC."
    output = [suggestion, suggestion.replace("SRV-01", "SRV-02"), draft]

    def infer(url, *, json, **kwargs):
        assert url == service
        assert json["messages"][-1]["content"] == draft
        return httpx.Response(
            200,
            request=httpx.Request("POST", service),
            json={"choices": [{"message": {"content": output.pop(0)}}]},
        )

    monkeypatch.setattr(httpx, "post", infer)
    assert tracking.rewrite(draft) == suggestion
    with pytest.raises(ValueError, match="changed protected"):
        tracking.rewrite(draft)
    with pytest.raises(ValueError, match="original draft"):
        tracking.rewrite(draft)


def test_folder_import_applies_profiles_in_one_case_save(tmp_path, monkeypatch):
    from fireblade.core.sessions import read_session

    root = tmp_path / "cases"
    library = Library(root)
    identifier = library.library.create("Profile batch", "", "windows")["id"]
    source = tmp_path / "inputs"
    source.mkdir()
    for name, event in (("event-a.csv", 17), ("event-b.csv", 18)):
        (source / name).write_text(
            f"EventId,Provider,Channel,TimeCreated\n{event},Example,Example,2026-11-27T13:00:00Z\n"
        )
    (source / "file.csv").write_text("Field,Number\nvalue,12345\n")
    (source / "timeline.csv").write_text(
        "date,time,timezone,MACB,sourcetype\n11/27/2026,13:00:00,UTC,MACB,Example\n"
    )

    calls = []
    original = library.library.save

    def save(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    def open_analysis(*args, **kwargs):
        pytest.fail("Profile detection should use the verified headers of the import.")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(library.library, "save", save)
            patch.setattr(library, "_case_for", open_analysis)
            imported = library.import_source(identifier, source, organization="files")
        assert imported["analyses"] == 4
        assert calls == [identifier]
        data = library.library.read(identifier)
        snapshots, _active = read_session(library.library.session_path(data))
        assert [item.view.timestamp_columns for item in snapshots] == [[3], [3], [], []]
        assert [item.view.sort_type for item in snapshots] == [
            "timestamp",
            "timestamp",
            "text",
            "text",
        ]
        assert "Fireblade_MACBMask" in library.columns(identifier, 3)
    finally:
        library.close()


def test_folder_and_disk_jobs_use_local_thread_choices(tmp_path, monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from fireblade.core import settings
    from fireblade.core.collection import Collection
    from fireblade.web.server import create_app

    monkeypatch.setattr(settings, "cpu_threads", lambda: 12)
    monkeypatch.setattr(settings, "available_memory_mb", lambda: 4096)
    cases = tmp_path / "cases"
    library = InvestigationLibrary(cases)
    identifier = library.create("Thread choices", "", "windows")["id"]
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    source = inputs / "records.csv"
    source.write_text("Host,Message\nHost-A,Record\n")
    seen = []
    parse = Collection.parse

    def capture(collection):
        seen.append(collection.settings.threads)
        return parse(collection)

    monkeypatch.setattr(Collection, "parse", capture)
    with TestClient(create_app(cases)) as client:
        capacity = client.get("/api/import-capacity")
        assert capacity.json() == {
            "max_threads": 8,
            "recommended_threads": 6,
            "cpu_threads": 12,
            "memory_mb": 4096,
        }
        base = f"/api/cases/{identifier}"
        prior = client.get("/api/preferences").json()

        def complete(response):
            assert response.status_code == 200, response.text
            job = response.json()["job"]
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                state = client.get(f"/api/import-jobs/{job}").json()
                if state["status"] != "running":
                    assert state["status"] == "complete", state
                    return
                time.sleep(0.02)
            pytest.fail("The import job did not finish.")

        complete(
            client.post(
                base + "/import-jobs",
                data={"source": str(inputs), "parsing_threads": "5"},
            )
        )
        complete(
            client.post(
                base + "/disk-jobs",
                json={"source": str(inputs), "kind": "mounted", "parsing_threads": 3},
            )
        )
        assert seen == [5, 3]
        assert client.get("/api/preferences").json() == prior

        capped = client.post(
            base + "/import-jobs", data={"source": str(inputs), "parsing_threads": "9"}
        )
        assert capped.status_code == 400
        assert "between 1 and 8" in capped.json()["detail"]
        wrong_source = client.post(
            base + "/import-jobs",
            data={"source": str(source), "parsing_threads": "2"},
        )
        assert wrong_source.status_code == 400
        assert "folders only" in wrong_source.json()["detail"]
        uploaded = client.post(
            base + "/import-jobs",
            data={"parsing_threads": "2"},
            files={"file": ("not-uploaded.csv", b"Host\nHost-A\n", "text/csv")},
        )
        assert uploaded.status_code == 400
        assert not (library.folder(identifier) / "evidence" / "not-uploaded.csv").exists()
        for value in (True, "3", 1.5, 0, 9):
            refused = client.post(
                base + "/disk-jobs",
                json={"source": str(inputs), "kind": "mounted", "parsing_threads": value},
            )
            assert refused.status_code == 400


def test_import_space_estimates_preview_work_and_browser_staging(tmp_path, monkeypatch):
    import shutil
    from pathlib import Path
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    mib = 1024**2
    free = 300 * mib
    monkeypatch.setattr(shutil, "disk_usage", lambda _folder: SimpleNamespace(free=free))
    root = tmp_path / "cases"
    library = InvestigationLibrary(root)
    identifier = library.create("Storage estimate", "", "windows")["id"]
    source = tmp_path / "mounted"
    source.mkdir()
    (source / "NTUSER.DAT").write_bytes(b"regf" + b"\0" * 36)
    (source / "ntuser.dat.LOG1").write_bytes(b"\0" * 16)
    (source / "notes.txt").write_bytes(b"notes")
    image = Path(__file__).resolve().parents[1] / "data/ewf/synthetic-fat.E01"
    base = f"/api/cases/{identifier}"

    with TestClient(create_app(root)) as client:

        def estimate(**payload):
            response = client.post(base + "/import-space", json=payload)
            assert response.status_code == 200, response.text
            return response.json()

        direct = estimate(kind="folder", source=str(source))
        assert direct == {
            "size": 61,
            "files": 3,
            "free": free,
            "recommended": 259 * mib + 3 * 61,
            "basis": "folder",
            "status": "ok",
        }
        with monkeypatch.context() as patch:

            def walk_again(*_args, **_kwargs):
                pytest.fail("Folder previews should estimate space without a second walk.")

            patch.setattr(Library, "_estimate_folder", walk_again)
            preview = client.post(base + "/preview", json={"source": str(source)})
            assert preview.status_code == 200, preview.text
            assert preview.json()["count"] == 3
            assert preview.json()["space"] == direct
        upload = estimate(kind="folder", size=61, files=3)
        assert upload["basis"] == "upload"
        assert upload["recommended"] == direct["recommended"] + 61
        assert estimate(kind="folder", size=100 * mib, files=2)["status"] == "insufficient"

        mounted = estimate(kind="mounted", source=str(source))
        assert (mounted["size"], mounted["files"], mounted["basis"]) == (56, 2, "mounted")
        e01 = estimate(kind="image", source=str(image))
        assert (e01["size"], e01["files"], e01["basis"]) == (1474560, None, "image-logical")
        physical = estimate(kind="physical")
        assert physical == {
            "size": None,
            "files": None,
            "free": free,
            "recommended": None,
            "basis": "physical-unknown",
            "status": "unknown",
        }
        for payload in (
            {"kind": "folder", "size": -1},
            {"kind": "folder", "size": True},
            {"kind": "folder", "files": 2},
            {"kind": "image", "source": 42},
            {"kind": "other"},
        ):
            assert client.post(base + "/import-space", json=payload).status_code == 400

    folder = library.folder(identifier)
    assert not (folder / "evidence").exists()
    assert not (folder / "collections").exists()


def test_row_marks_keep_the_raw_record_through_layout_and_package(tmp_path):
    root = tmp_path / "cases"
    evidence = tmp_path / "collection"
    evidence.mkdir()
    for name in ("one.csv", "two.csv"):
        (evidence / name).write_text(f"Host,Detail\nPC,{name}\n")
    service = Library(root)
    try:
        identifier = service.create_case("Review", "", "windows")["id"]
        service.import_source(identifier, evidence, organization="artifacts")
        original = service.rows(identifier, 0)
        row = next(item[0] for item in original["rows"] if item[-1] == "two.csv")
        original_mark = service.row_mark(identifier, 0, row, "V", "Verify", "")
        assert original_mark["code"] == "V"
        tag = next(node for node in service.graph(identifier)["nodes"] if node["kind"] == "tag")
        record = tag["evidence"]["records"][0]
        assert service.marked_row(identifier, record["record"], record["line"]) == {
            "analysis": 0,
            "row": row,
        }

        service.reorganize(identifier, "files")
        target = next(
            item["index"]
            for item in service.case(identifier)["analyses"]
            if item["label"] == "two.csv"
        )
        assert service.rows(identifier, target)["row_marks"][1]["code"] == "V"

        service.export_package(identifier)
        copied = service.import_package(service.package_file(identifier))["id"]
        target = next(
            item["index"] for item in service.case(copied)["analyses"] if item["label"] == "two.csv"
        )
        assert service.rows(copied, target)["row_marks"][1]["code"] == "V"
    finally:
        service.close()
