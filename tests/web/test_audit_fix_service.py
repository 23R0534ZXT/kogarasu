"""Forensic integrity regressions on small, independently authored case fixtures."""

import csv
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from fireblade.core import case_workspace
from fireblade.core.engine import Case
from fireblade.core.models import AnalysisSnapshot, Filter, View
from fireblade.core.sessions import read_session
from fireblade.web import grid_review, updates
from fireblade.web.server import create_app
from fireblade.web.service import Library, ServiceError


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    monkeypatch.setenv("FIREBLADE_PLUGINS", str(tmp_path / "plugins"))
    lib = Library(tmp_path / "cases", plugins_root=tmp_path / "plugins")
    try:
        yield lib, lib.create_case("Review case")["id"], tmp_path
    finally:
        lib.close()


def _csv(path, headers, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows([headers, *rows])
    return path


def _snapshot(path, source, view=None, display=None, header=b""):
    db = Case(path)
    try:
        db.import_csv(source, delimiter=",")
        return AnalysisSnapshot(str(path), dict(db.info), view or View(), header, display)
    finally:
        db.close()


def _save(lib, cid, snapshots, active=0, closed=()):
    data = lib.library.read(cid)
    lib.library.save(cid, snapshots, active, [], None, data["revision"], closed=closed)


def _sources(host, names=("One", "Two", "Three")):
    lib, cid, root = host
    folder = lib.library.folder(cid)
    return [
        _snapshot(folder / f"{name}.duckdb", _csv(root / f"{name}.csv", ["Record"], [[name]]))
        for name in names
    ]


def test_reorder_preserves_closed_analyses_and_active_source(host):
    lib, cid, _ = host
    _save(lib, cid, _sources(host), active=1)
    lib.close_analysis(cid, 2)
    lib.reorder_analyses(cid, [1, 0])
    detail = lib.case(cid)
    assert [e["label"] for e in detail["analyses"]] == ["Two.csv", "One.csv"]
    assert [e["label"] for e in detail["analyses"] if e["active"]] == ["Two.csv"]
    assert [e["label"] for e in lib.closed_analyses(cid)["closed"]] == ["Three.csv"]
    lib.reopen_analysis(cid, 0)
    assert lib.rows(cid, 2)["rows"] == [[1, "Three"]]


def test_failed_session_merge_does_not_replace_prior_inventory(host):
    lib, cid, root = host
    existing = _sources(host, ("One", "Two"))
    _save(lib, cid, existing)
    previous = lib.library.read(cid)
    absent = root / "temporarily-offline.duckdb"
    Path(existing[1].path).rename(absent)
    try:
        with pytest.raises((ValueError, ServiceError)):
            lib.import_source(cid, _csv(root / "Three.csv", ["Record"], [["Three"]]))
        assert lib.library.read(cid)["session"] == previous["session"]
        assert [e["label"] for e in lib.case(cid)["analyses"]] == ["One.csv", "Two.csv"]
    finally:
        absent.rename(existing[1].path)


def test_history_restore_keeps_current_state_if_a_saved_closed_analysis_is_missing(host):
    lib, cid, root = host
    first, closed = _sources(host, ("One", "Two"))
    _save(lib, cid, [first], closed=[closed])
    historical = lib.library.read(cid)["revision"] + ".json"
    _save(lib, cid, [first])
    current = lib.library.folder(cid) / "case.json"
    previous = current.read_bytes()
    offline = root / "offline.duckdb"
    Path(closed.path).rename(offline)
    try:
        with pytest.raises(ServiceError, match="(?i)(unavailable|missing|restore)"):
            lib.restore_history(cid, historical)
        assert current.read_bytes() == previous
        assert lib.rows(cid, 0)["rows"] == [[1, "One"]]
    finally:
        offline.rename(closed.path)
    result = lib.restore_history(cid, historical)
    assert result["restored"] == historical
    assert lib.closed_analyses(cid)["closed"][0]["path"] == closed.path


def test_package_keeps_open_and_closed_session_views(host):
    lib, cid, root = host
    folder = lib.library.folder(cid)
    snapshots = []
    for label in ("One", "Two", "Three"):
        snapshots.append(
            _snapshot(
                folder / f"{label}.duckdb",
                _csv(root / f"{label}.csv", ["Record", "Date"], [[label, "2026-07-02"]]),
                View(search=label, filters=[Filter(0, "eq", label)], timestamp_columns=[1]),
                {"restore_id": label, "hidden": [2], "session_view": True},
                b"session header",
            )
        )
    _save(lib, cid, snapshots[:2], active=1, closed=snapshots[2:])
    lib.export_package(cid)
    copied = lib.import_package(lib.package_file(cid))["id"]
    record = lib.library.read(copied)
    opened, active, closed = read_session(lib.library.session_path(record), with_closed=True)
    assert active == 1
    assert [s.view.search for s in opened + closed] == ["One", "Two", "Three"]
    for snap, label in zip(opened + closed, ("One", "Two", "Three"), strict=True):
        assert snap.view.timestamp_columns == [1]
        assert snap.header_state == b"session header"
        assert snap.web_display == {"restore_id": label, "hidden": [2], "session_view": True}


def test_distinct_external_analyses_keep_distinct_annotations(host):
    lib, cid, root = host
    snapshots = []
    for label in ("One", "Two"):
        source = _csv(root / label / "events.csv", ["Description"], [[label]])
        snapshots.append(_snapshot(source.parent / "analysis.duckdb", source))
    _save(lib, cid, snapshots)
    lib.row_mark(cid, 0, 1, "H", "Review", "")
    assert lib.rows(cid, 0)["row_marks"]
    assert lib.rows(cid, 1)["row_marks"] == {}
    [event] = case_workspace.load(lib.library.folder(cid))["evidence_events"]
    assert event["origin"]["record"] == (root / "One" / "analysis.duckdb").as_posix()


def test_replaced_analysis_is_not_read_from_old_handle(host):
    lib, cid, root = host
    [original] = _sources(host, ("One",))
    _save(lib, cid, [original])
    assert lib.rows(cid, 0)["rows"] == [[1, "One"]]
    replacement = _snapshot(
        root / "replacement.duckdb", _csv(root / "Two.csv", ["Record"], [["Two"]])
    )
    # NTFS refuses replacement while DuckDB holds the file. Retain the cached
    # Case and its old identity so the real stale-handle branch is still tested.
    lib._open[cid, 0].close()
    os.replace(replacement.path, original.path)
    with pytest.raises(ServiceError, match="source file changed"):
        lib.rows(cid, 0)
    # Refreshing an unchanged session must not quietly attach the old
    # recorded fingerprint to the newly restored analysis.
    with pytest.raises(ServiceError, match="fingerprint"):
        lib.rows(cid, 0)
    _save(lib, cid, [AnalysisSnapshot(original.path, replacement.source_info, View(), b"")])
    assert lib.rows(cid, 0)["rows"] == [[1, "Two"]]


def test_equally_sized_workbook_sheets_are_distinct_recorded_analyses(host):
    lib, cid, root = host
    workbook = Workbook()
    workbook.active.title = "Opened sheet"
    workbook.active.append(["Record"])
    workbook.active.append(["First"])
    alternate = workbook.create_sheet("Other sheet")
    alternate.append(["Record"])
    alternate.append(["Second"])
    source = root / "source.xlsx"
    workbook.save(source)
    workbook.close()

    folder = lib.library.folder(cid)
    first_path, second_path = folder / "first.duckdb", root / "second.duckdb"
    records = []
    for path, name in ((first_path, "Opened sheet"), (second_path, "Other sheet")):
        case = Case(path)
        try:
            case.import_excel(source, name)
            records.append(dict(case.info))
        finally:
            case.close()
    assert all(records[0][key] == records[1][key] for key in ("sha256", "size", "rows"))
    _save(lib, cid, [AnalysisSnapshot(str(first_path), records[0], View(), b"")])
    os.replace(second_path, first_path)
    with pytest.raises(ServiceError, match="fingerprint"):
        lib.rows(cid, 0)
    with pytest.raises(ServiceError, match="(?i)(source|sheet|identity)"):
        lib.export_package(cid, include_sources=False)


def test_identical_csv_bytes_do_not_replace_another_recorded_source(host):
    lib, cid, root = host
    first = _csv(root / "first.csv", ["Record"], [["Same bytes"]])
    second = _csv(root / "second.csv", ["Record"], [["Same bytes"]])
    original = _snapshot(lib.library.folder(cid) / "record.duckdb", first)
    other = _snapshot(root / "second.duckdb", second)
    assert all(
        original.source_info[key] == other.source_info[key] for key in ("sha256", "size", "rows")
    )
    _save(lib, cid, [original])
    os.replace(other.path, original.path)
    with pytest.raises(ServiceError, match="fingerprint"):
        lib.rows(cid, 0)
    with pytest.raises(ServiceError, match="(?i)(source|identity)"):
        lib.export_package(cid, include_sources=False)


def test_sparse_provenance_requires_the_recorded_manifest_fingerprint(tmp_path):
    from hashlib import sha256
    from types import SimpleNamespace

    from fireblade.core.sparse_union import FORMAT

    manifest = tmp_path / "sources.json"
    refs = [{"path": str(tmp_path / "records.duckdb"), "first_row": 1, "rows": 1}]
    manifest.write_text(json.dumps({"format": FORMAT, "rows": 1, "sources": refs}))
    info = {
        "path": str(manifest),
        "sha256": sha256(manifest.read_bytes()).hexdigest(),
        "rows": 1,
    }
    case = SimpleNamespace(sparse=True, path=tmp_path / "combined.duckdb", info=info)
    assert grid_review.source_ranges(case) == refs
    # A different receipt has no verified association with this copy.
    info["sha256"] = sha256(b"another recorded source").hexdigest()
    with pytest.raises(ValueError, match="(?i)(changed|fingerprint)"):
        grid_review.source_ranges(case)


def test_sparse_provenance_manifest_read_is_bounded(tmp_path, monkeypatch):
    from hashlib import sha256
    from types import SimpleNamespace

    from fireblade.core.sparse_union import FORMAT

    manifest = tmp_path / "sources.json"
    refs = [{"path": str(tmp_path / "records.duckdb"), "first_row": 1, "rows": 1}]
    manifest.write_text(json.dumps({"format": FORMAT, "rows": 1, "sources": refs}))
    case = SimpleNamespace(
        sparse=True,
        path=tmp_path / "combined.duckdb",
        info={
            "path": str(manifest),
            "sha256": sha256(manifest.read_bytes()).hexdigest(),
            "rows": 1,
        },
    )
    monkeypatch.setattr(grid_review, "MAX_MANIFEST", 10, raising=False)
    with pytest.raises(ValueError, match="(?i)(large|budget)"):
        grid_review.source_ranges(case)


def test_portable_collections_keep_import_receipts(host):
    lib, cid, root = host
    for label in ("One", "Two"):
        lib.import_source(cid, _csv(root / "evidence" / f"{label}.csv", ["Record"], [[label]]))
    lib.export_package(cid)
    copied = lib.import_package(lib.package_file(cid))["id"]
    receipts = lib.imports(copied)["collections"]
    assert len(receipts) == 2
    assert {f["name"] for receipt in receipts for f in receipt["files"]} == {"One.csv", "Two.csv"}
    assert lib.collection_files(copied)["count"] == 2


def test_derived_clock_then_bookmark_refreshes_timeline(host):
    lib, cid, root = host
    source = _csv(root / "source.csv", ["Ticks", "Description"], [["1782954000", "Record"]])
    lib.import_source(cid, source)
    assert lib.timeline(cid, include_undated=True)["extent"]["dated"] == 0
    lib.add_derived(
        cid,
        0,
        {
            "operation": "timestamp",
            "name": "Timestamp",
            "columns": ["Ticks"],
            "format": "unix_s",
            "timezone": "UTC",
        },
    )
    lib.bookmark(cid, 0, 1, "Reviewed")
    timeline = lib.timeline(cid, include_undated=True)
    assert timeline["extent"]["dated"] == 1
    assert timeline["sources"][0]["clock_fields"] == ["Timestamp"]


def test_coverage_waits_for_an_in_progress_grid_read(host, monkeypatch):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One",)))
    rendering, continue_rendering, audited = threading.Event(), threading.Event(), threading.Event()
    original_marks = grid_review.marks

    def wait_at_marks(*args, **kwargs):
        rendering.set()
        assert continue_rendering.wait(10)
        return original_marks(*args, **kwargs)

    def audit():
        result = lib.coverage(cid, deep_checks=False)
        audited.set()
        return result

    monkeypatch.setattr(grid_review, "marks", wait_at_marks)
    with ThreadPoolExecutor(2) as pool:
        page = pool.submit(lib.rows, cid, 0)
        assert rendering.wait(10)
        check = pool.submit(audit)
        try:
            assert not audited.wait(2), "a check must wait until the grid's handle is released"
        finally:
            continue_rendering.set()
        assert page.result(timeout=10)["rows"] == [[1, "One"]]
        assert check.result(timeout=10)["analyses"] == 1


def test_conflicting_machine_matches_do_not_combine_fields(host):
    lib, cid, root = host
    guid = "a1111111-1111-4111-8111-111111111111"
    files = (
        (["EventUuid", "Description"], [[guid, "Selected record"]]),
        (
            ["EventUuid", "Computer", "Timestamp", "SourceIp"],
            [[guid, "HOST-A", "2026-07-02T01:00:00Z", "192.0.2.1"]],
        ),
        (["EventUuid", "Computer", "DestinationIp"], [[guid, "HOST-B", "192.0.2.2"]]),
    )
    for i, (headers, rows) in enumerate(files):
        lib.import_source(cid, _csv(root / f"events-{i}.csv", headers, rows))
    lib.row_mark(cid, 0, 1, "H", "Review", "")
    [event] = case_workspace.load(lib.library.folder(cid))["evidence_events"]
    assert not event["machine"]
    assert not event["source_ip"]
    assert not event["destination_ip"]
    assert not event["time"]
    assert set(event["field_sources"]) == {"description"}


def test_hunt_refuses_unavailable_selected_analysis(host):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One", "Two")))
    with pytest.raises(ServiceError, match="analysis"):
        lib.ioc_scan(cid, 9, "192.0.2.1")


def test_coverage_is_marked_stale_after_an_additional_import(host):
    lib, cid, root = host
    lib.import_source(cid, _csv(root / "One.csv", ["Record"], [["One"]]))
    lib.coverage(cid, deep_checks=False)
    lib.import_source(cid, _csv(root / "Two.csv", ["Record"], [["Two"]]))
    assert lib.coverage_report(cid)["report"].get("stale") is True
    assert json.loads(lib.coverage_export(cid))["stale"] is True
    report = lib.report(cid, "Review", bookmarks_only=False)
    markup = lib.report_file(cid, report["name"]).read_text(encoding="utf-8")
    assert "outdated" in markup.lower() and "refresh required" in markup.lower()


def test_reports_created_in_same_second_have_separate_names(host, monkeypatch):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One",)))

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 7, 1, 2, 3, tzinfo=UTC)

    monkeypatch.setattr("fireblade.web.service.datetime", FixedDatetime)
    first = lib.report(cid, "First report", bookmarks_only=False)
    second = lib.report(cid, "Second report", bookmarks_only=False)
    assert first["name"] != second["name"]
    markup = lib.report_file(cid, first["name"]).read_text(encoding="utf-8")
    assert "First report" in markup and "Second report" not in markup


@pytest.mark.parametrize(
    "endpoint,payload",
    [
        ("bookmark", {"row_id": 1.5, "note": "Review"}),
        ("bookmark", {"row_id": 3, "note": "Review"}),
        ("cellnote", {"row_id": 1, "column": 9, "note": "Review"}),
    ],
)
def test_annotation_validation_returns_client_error_without_new_notes(
    tmp_path, monkeypatch, endpoint, payload
):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    source = _csv(tmp_path / "source.csv", ["Record"], [["One"], ["Two"]])
    with TestClient(create_app(tmp_path / "cases"), raise_server_exceptions=False) as client:
        cid = client.post("/api/cases", json={"name": "Review"}).json()["id"]
        route = f"/api/cases/{cid}"
        client.post(route + "/import", json={"source": str(source)}).raise_for_status()
        route += "/analyses/0"
        response = client.post(f"{route}/{endpoint}", json=payload)
        assert response.status_code == 400
        assert client.get(route + "/bookmarks").json()["bookmarks"] == []
        assert client.post(route + "/cellnotes", json={}).json()["notes"] == {}


def _workbook(path, sheet="Data"):
    workbook = Workbook()
    workbook.active.title = sheet
    workbook.active.append(["Name"])
    workbook.active.append(["One"])
    workbook.save(path)
    workbook.close()
    return path


def test_upload_workbook_imports_sheet_not_just_inventory(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    source = _workbook(tmp_path / "workbook.xlsx")
    with TestClient(create_app(tmp_path / "cases")) as client:
        cid = client.post("/api/cases", json={"name": "Review"}).json()["id"]
        route = f"/api/cases/{cid}"
        response = client.post(
            route + "/upload", files={"file": (source.name, source.read_bytes())}
        )
        response.raise_for_status()
        detail = client.get(route).json()
        assert detail["analyses"][0]["source_info"]["headers"] == ["Name"]
        assert detail["analyses"][0]["source_info"]["sheet"] == "Data"
        compact = client.get(route, params={"include_headers": False}).json()
        info = compact["analyses"][0]["source_info"]
        assert info == {
            k: v for k, v in detail["analyses"][0]["source_info"].items() if k != "headers"
        }
        assert client.get(route + "/analyses/0/rows").json()["columns"] == ["__row_id", "Name"]
        assert len(client.get(route + "/imports").json()["collections"]) == 1


def test_table_import_keeps_a_collection_receipt(host):
    lib, cid, root = host
    source = _workbook(root / "workbook.xlsx")
    lib.import_table(cid, source)
    [receipt] = lib.imports(cid)["collections"]
    assert receipt["status"] == "complete"
    assert receipt["files"][0]["name"] == "workbook.xlsx"
    assert lib.collection_files(cid)["count"] == 1


@pytest.mark.parametrize(
    "headers,rows",
    [
        (["First", "Second"], [["A\nB", "C"]]),
        (["Description"], [["Recorded note one"], ["Recorded note two"]]),
    ],
)
def test_csv_preview_matches_record_values(host, headers, rows):
    lib, cid, root = host
    source = _csv(root / "source.csv", headers, rows)
    preview = lib.preview_source(source)
    assert [e["name"] for e in preview["columns"]] == headers
    assert preview["rows"] == rows
    lib.import_source(cid, source)
    assert [r[1:] for r in lib.rows(cid, 0)["rows"]] == rows


def test_exact_workbook_sheet_name_with_spaces(host):
    lib, cid, root = host
    source = _workbook(root / "workbook.xlsx", " Data ")
    assert lib.excel_sheets(source)["sheets"] == [" Data "]
    try:
        result = lib.import_table(cid, source, sheet=" Data ")
    except ServiceError as exc:
        pytest.fail(f"Workbook's exact sheet name should be selectable: {exc}")
    assert result["sheet"] == " Data "


def test_case_search_includes_closed_analysis_without_reopening(host):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One", "Two")))
    lib.close_analysis(cid, 0)
    found = lib.search(cid, "One")
    assert found["total"] == 1
    [hit] = [a for a in found["analyses"] if a["count"]]
    assert hit["closed"] is True and hit["index"] is None
    assert hit["rows"][0]["reference"]["line"] == 1
    assert len(lib.closed_analyses(cid)["closed"]) == 1


def test_case_search_reports_changed_source_without_losing_other_hits(host):
    lib, cid, root = host
    first, second = _sources(host, ("One", "Two"))
    _save(lib, cid, [first, second])
    replacement = _snapshot(
        root / "replacement.duckdb", _csv(root / "new.csv", ["Record"], [["Unrelated"]])
    )
    os.replace(replacement.path, second.path)
    found = lib.search(cid, "One")
    assert found["total"] == 1
    [hit] = found["analyses"]
    assert hit["recorded_path"] == first.path and hit["rows"][0]["cells"] == ["One"]
    [unavailable] = found["unavailable"]
    assert unavailable["recorded_path"] == second.path and unavailable["error"]
    with pytest.raises(ServiceError, match="fingerprint"):
        lib.search(cid, "One", recorded_path=second.path)


@pytest.mark.parametrize("bad_payload", [[], {"tag_name": 123}, {"tag_name": "v2.0.0", "name": []}])
def test_update_checker_preserves_last_answer_on_invalid_response(monkeypatch, bad_payload):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "on")
    now = [1000.0]
    checker = updates.Checker("1.0.0", fetch=lambda: {"tag_name": "v1.1.0"}, now=lambda: now[0])
    assert checker.info()["latest"] == "1.1.0"
    checker.fetch = lambda: bad_payload
    now[0] += updates.TTL + 1
    try:
        info = checker.info()
    except (AttributeError, TypeError) as exc:
        pytest.fail(f"Unexpected release response should yield a diagnostic: {exc}")
    assert info["latest"] == "1.1.0"
    assert info["available"] is True
    assert info["error"]


def test_archive_refuses_case_with_import_in_progress(host, monkeypatch):
    """The archival implementation is stubbed: no case is archived or deleted."""
    lib, cid, root = host
    pending, release = threading.Event(), threading.Event()

    def preparing(_collection):
        pending.set()
        assert release.wait(10)

    def harmless_archive(_library, _identifier, target):
        target.write_text("synthetic result", encoding="utf-8")
        return {"removed_bytes": 0}

    monkeypatch.setattr("fireblade.core.case_storage.archive_and_release", harmless_archive)
    with ThreadPoolExecutor(1) as pool:
        source = _csv(root / "source.csv", ["Record"], [["One"]])
        future = pool.submit(lib.import_source, cid, source, on_collection=preparing)
        assert pending.wait(10)
        try:
            with pytest.raises(ServiceError, match="(?i)(busy|running|progress|finish)"):
                lib.archive_case(cid)
        finally:
            release.set()
        assert future.result(timeout=10)["analyses"] == 1


def test_pending_hunt_job_retains_original_analysis_identity(host, monkeypatch):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One", "Two")))
    waiting, release = threading.Event(), threading.Event()
    real_scan = lib.ioc_scan

    def delayed_scan(*args, **kwargs):
        waiting.set()
        assert release.wait(10)
        return real_scan(*args, **kwargs)

    monkeypatch.setattr(lib, "ioc_scan", delayed_scan)
    job = lib.start_task(cid, "scan", {"index": 0, "text": "192.0.2.1"})["job"]
    assert waiting.wait(10)
    try:
        lib.reorder_analyses(cid, [1, 0])
    finally:
        release.set()
    import time

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = lib.task(job)
        if result["finished"]:
            break
        time.sleep(0.02)
    assert result["status"] == "failed"
    assert result["result"] is None
    assert "source analysis changed" in result["error"].lower()


def test_saved_findings_use_exact_group_members_and_source_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    source = _csv(
        tmp_path / "hayabusa-review.csv",
        ["Timestamp", "RuleTitle", "Computer", "Channel", "Level", "EventID", "RuleID"],
        [
            ["2026-11-02T10:00:00Z", "Review", "LAB", "First", "low", "1", "r"],
            ["2026-11-02T10:01:00Z", "Review", "LAB", "First", "low", "1", "r"],
            ["2026-11-02T10:00:00Z", "Review", "LAB", "Second", "low", "1", "r"],
            ["2026-11-02T11:00:00Z", "Review", "LAB", "First", "low", "1", "r"],
        ],
    )
    with TestClient(create_app(tmp_path / "cases")) as client:
        lib = client.app.state.library
        cid = lib.create_case("Review")["id"]
        snapshot = _snapshot(lib.library.folder(cid) / "alerts.duckdb", source)
        _save(lib, cid, [snapshot])
        group = next(g for g in lib.findings_view(cid)["groups"] if g["count"] == 2)
        route = f"/api/cases/{cid}/analyses/0"
        body = {"key": group["key"], "recorded_path": snapshot.path}
        response = client.post(route + "/finding-scope", json=body)
        assert response.status_code == 200
        scope = response.json()
        assert scope["count"] == 2
        page = client.get(
            route + "/rows", params={"expression_json": json.dumps(scope["expression"])}
        )
        page.raise_for_status()
        assert {row[0] for row in page.json()["rows"]} == {1, 2}
        mark = client.post(route + "/bookmark-finding", json={"finding": body})
        mark.raise_for_status()
        assert mark.json()["marked"] == 2
        assert {item["row_id"] for item in lib.bookmarks(cid, 0)["bookmarks"]} == {1, 2}


def test_finding_mark_refuses_empty_description(host):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One",)))
    with pytest.raises(ServiceError):
        lib.bookmark_finding(cid, 0, {})
    assert lib.bookmarks(cid, 0)["bookmarks"] == []


def test_grid_commands_reject_outdated_analysis_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    with TestClient(create_app(tmp_path / "cases")) as client:
        lib = client.app.state.library
        cid = lib.create_case("Review")["id"]
        host = lib, cid, tmp_path
        first, second = _sources(host, ("One", "Two"))
        _save(lib, cid, [first, second])
        lib.reorder_analyses(cid, [1, 0])
        route = f"/api/cases/{cid}/analyses/0"
        # The analyst's browser still refers to the original tab. None of
        # these ordinary grid commands may read/edit the newly assigned tab.
        assert (
            client.get(route + "/export", params={"recorded_path": first.path}).status_code == 400
        )
        assert (
            client.get(route + "/profile", params={"recorded_path": first.path}).status_code == 400
        )
        assert client.delete(route, params={"recorded_path": first.path}).status_code == 400
        assert (
            client.post(
                f"/api/cases/{cid}/analyses/reorder",
                json={"order": [1, 0], "expected_paths": [first.path, second.path]},
            ).status_code
            == 400
        )
        assert lib.rows(cid, 0)["rows"] == [[1, "Two"]]


def test_preview_selected_workbook_sheet_without_source_writes(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    source_folder = tmp_path / "evidence"
    source_folder.mkdir()
    path = source_folder / "workbook.xlsx"
    workbook = Workbook()
    workbook.active.title = "First"
    workbook.active.append(["Name"])
    workbook.active.append(["One"])
    second = workbook.create_sheet("Second")
    second.append(["Name"])
    second.append(["Two"])
    workbook.save(path)
    workbook.close()
    named_temp = tempfile.NamedTemporaryFile

    def outside_evidence(*args, **kwargs):
        if kwargs.get("dir") is not None and Path(kwargs["dir"]) == source_folder:
            raise PermissionError("The source is read only")
        return named_temp(*args, **kwargs)

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", outside_evidence)
    with TestClient(create_app(tmp_path / "cases")) as client:
        cid = client.post("/api/cases", json={"name": "Review"}).json()["id"]
        response = client.post(
            f"/api/cases/{cid}/preview", json={"source": str(path), "sheet": "Second"}
        )
        assert response.status_code == 200
        assert response.json()["sheet"] == "Second"
        assert response.json()["rows"] == [["Two"]]


def test_coverage_read_does_not_run_a_new_check(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    with TestClient(create_app(tmp_path / "cases")) as client:
        lib = client.app.state.library
        cid = lib.create_case("Review")["id"]
        _save(lib, cid, _sources((lib, cid, tmp_path), ("One",)))
        url = f"/api/cases/{cid}/coverage"
        response = client.get(url)
        response.raise_for_status()
        assert response.json()["report"] is None
        assert not (lib.library.folder(cid) / "coverage-last.json").exists()
        created = client.post(url, params={"deep_checks": False})
        created.raise_for_status()
        assert client.get(url).json()["report"]["created"] == created.json()["report"]["created"]


def test_coverage_reports_an_unavailable_registered_analysis(host):
    lib, cid, root = host
    snapshots = _sources(host, ("One", "Two"))
    _save(lib, cid, snapshots)
    moved = root / "offline.duckdb"
    Path(snapshots[1].path).rename(moved)
    try:
        report = lib.coverage(cid, deep_checks=False)["report"]
        assert any(
            finding["severity"] == "error" and Path(finding["path"]).name == "Two.duckdb"
            for finding in report["findings"]
        )
    finally:
        moved.rename(snapshots[1].path)


def test_shared_rule_keeps_statistic_settings_on_roundtrip(host):
    lib, _, _ = host
    lib.save_global_rules(
        [
            {
                "column": "Record",
                "operator": "eq",
                "value": "One",
                "statistic": "top",
                "stat_rank": "2",
                "stat_ignore_case": True,
                "value_column": 0,
            }
        ],
        headers=["Record"],
    )
    [rule] = lib.global_rules()["rules"]
    assert rule["statistic"] == "top"
    assert rule["stat_rank"] == "2"
    assert rule["stat_ignore_case"] is True
    assert rule["value_column"] == 0


def test_shared_rule_maps_case_insensitive_column_names(host):
    lib, _, _ = host
    try:
        saved = lib.save_global_rules(
            [{"column": "record", "target": "RECORD", "operator": "eq", "value": "One"}],
            headers=["Record"],
        )
    except ValueError as exc:
        pytest.fail(f"Case-insensitive book columns must remain selectable: {exc}")
    assert saved["saved"] == 1
    [rule] = lib.global_rules()["rules"]
    assert rule["column"] == 0 and rule["target"] == 0


def test_nested_local_rule_roundtrips_without_a_flat_column(host):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One",)))
    condition = {
        "logic": "and",
        "children": [
            {"logic": "or", "children": [{"column": 0, "operator": "eq", "value": "One"}]}
        ],
    }
    try:
        lib.save_rules(cid, 0, [{"condition": condition}])
    except ServiceError as exc:
        pytest.fail(f"A nested rule does not need an unrelated flat column: {exc}")
    [rule] = lib.rules(cid, 0, resolve=False)["rules"]
    assert rule["condition"]["children"][0]["children"][0]["value"] == "One"


def test_preferences_with_old_invalid_shape_use_defaults(host):
    lib, _, _ = host
    (lib.root / ".fireblade-host-preferences.json").write_text("[]", encoding="utf-8")
    try:
        preferences = lib.preferences()
    except AttributeError as exc:
        pytest.fail(f"A malformed preferences record should use defaults: {exc}")
    assert preferences["query_threads"] == 0 and preferences["auto_profiles"] is True
    assert lib.preferences_auto_profiles() is True


def test_relocated_analysis_is_not_matched_by_unrelated_basename(host):
    lib, cid, root = host
    old = _snapshot(
        root / "original" / "record.duckdb", _csv(root / "One.csv", ["Record"], [["One"]])
    )
    folder = lib.library.folder(cid)
    _snapshot(folder / "record.duckdb", _csv(root / "Two.csv", ["Record"], [["Two"]]))
    _save(lib, cid, [old])
    moved = root / "original" / "offline.duckdb"
    Path(old.path).rename(moved)
    try:
        # A same-name replacement is not relocation evidence.
        assert lib.case(cid)["analyses"][0]["found"] is False
    finally:
        moved.rename(old.path)


def test_detect_summary_keeps_distinct_preproduced_records(host, monkeypatch):
    """The external detector is stubbed; only already-written synthetic table records are read."""
    from fireblade.core.collection import Collection

    lib, cid, _ = host
    output = lib.library.folder(cid) / "collections" / "import-review"
    table = _csv(
        output / "results" / "hayabusa-review" / "Alertes Hayabusa.csv",
        ["Timestamp", "RuleTitle", "Computer", "Channel", "EventID", "Level", "RecordID"],
        [
            ["2026-11-02T10:00:00Z", "Review", "LAB", "First", "12", "low", "1"],
            ["2026-11-02T10:00:00Z", "Review", "LAB", "Second", "12", "low", "2"],
        ],
    )
    receipt = {
        "format": "fireblade-collection",
        "version": 1,
        "source": str(output),
        "sources": [str(output)],
        "output": str(output),
        "organization": "files",
        "status": "complete",
        "files": [
            {"path": str(output / "recorded.evtx"), "tools": ["EvtxECmd"], "status": "complete"}
        ],
        "documents": [],
        "detection": {"status": "complete", "outputs": [{"csv": str(table)}]},
    }
    (output / "collection.json").write_text(json.dumps(receipt), encoding="utf-8")
    monkeypatch.setattr(Collection, "analyze", lambda *args, **kwargs: None)
    result = lib.detect(cid)
    assert result["total"] == 2
    assert {r["Channel"] for r in result["findings"]} == {"First", "Second"}


def test_hunt_inventory_reports_number_of_indicators(host):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One",)))
    lib.ioc_scan(cid, 0, "192.0.2.1\n192.0.2.2")
    [summary] = lib.hunts(cid)["hunts"]
    assert summary["indicators"] == 2


def test_hunt_download_removes_generated_file_after_response(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    with TestClient(create_app(tmp_path / "cases")) as client:
        lib = client.app.state.library
        cid = lib.create_case("Review")["id"]
        _save(lib, cid, _sources((lib, cid, tmp_path), ("One",)))
        result = lib.ioc_scan(cid, 0, "192.0.2.1")
        response = client.get(f"/api/cases/{cid}/hunts/{result['saved']}/export")
        response.raise_for_status()
        assert response.headers["X-Fireblade-sha256"]
        assert not list(temporary.rglob("hunt-details.csv"))


def test_library_closes_owned_timeline_directory(host):
    lib, _, _ = host
    directory = Path(lib._timeline_dir)
    assert directory.is_dir()
    lib.close()
    assert not directory.exists()


def test_shutdown_cancels_and_joins_an_active_task(host, monkeypatch):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One",)))
    running, returned, release = threading.Event(), threading.Event(), threading.Event()

    def search(_identifier, _text, progress=None, **_options):
        running.set()
        try:
            while not release.is_set():
                progress("Reading test records")
                release.wait(0.02)
        finally:
            returned.set()

    monkeypatch.setattr(lib, "search", search)
    job = lib.start_task(cid, "search", {"text": "One"})["job"]
    assert running.wait(10)
    try:
        lib.close()
        assert returned.is_set()
        assert lib.task(job)["status"] == "cancelled"
    finally:
        release.set()
        returned.wait(10)


def test_shutdown_refuses_a_reservation_still_reading_case_metadata(host, monkeypatch):
    import time

    lib, cid, _ = host
    checking, resume, entered = threading.Event(), threading.Event(), threading.Event()
    original_read = lib.library.read

    def read(identifier):
        if identifier == cid:
            checking.set()
            assert resume.wait(10)
        return original_read(identifier)

    def reserve():
        with lib.case_activity(cid):
            entered.set()

    monkeypatch.setattr(lib.library, "read", read)
    with ThreadPoolExecutor(2) as executor:
        reservation = executor.submit(reserve)
        try:
            assert checking.wait(10)
            shutdown = executor.submit(lib.close)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not lib._closing:
                time.sleep(0.01)
            assert lib._closing
        finally:
            resume.set()
        with pytest.raises(ServiceError, match="shutting down"):
            reservation.result(timeout=10)
        shutdown.result(timeout=10)
    assert not entered.is_set()


def test_finished_task_cache_is_bounded(host, monkeypatch):
    import time
    from itertools import count
    from types import SimpleNamespace

    from fireblade.web import service

    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One",)))
    monkeypatch.setattr(lib, "MAX_FINISHED_JOBS", 2, raising=False)
    # Equal completion ticks are ordered by UUID, not by submission order.
    ticks = count()
    monkeypatch.setattr(service, "clock", SimpleNamespace(monotonic=lambda: next(ticks) / 1000))
    jobs = []
    for _ in range(3):
        job = lib.start_task(cid, "search", {"text": "One"})["job"]
        jobs.append(job)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = lib.task(job)
            if result["finished"]:
                break
            time.sleep(0.02)
        assert result["finished"] and result["status"] == "done"
    with pytest.raises(ServiceError, match="does not exist"):
        lib.task(jobs[0])
    assert lib.task(jobs[-1])["result"]["total"] == 1


def test_csv_preview_does_not_fabricate_partial_record(host, monkeypatch):
    lib, _, root = host
    source = _csv(root / "source.csv", ["First", "Second"], [["long\n" * 20, "Recorded"]])
    monkeypatch.setattr(lib, "PREVIEW_BYTES", 48)
    preview = lib.preview_source(source)
    assert [column["name"] for column in preview["columns"]] == ["First", "Second"]
    assert preview["rows"] == []


def test_pdf_exports_of_one_report_have_unique_names(host):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One",)))
    report = lib.report(cid, "Review", bookmarks_only=False)
    first = lib.report_pdf(cid, report["name"])
    second = lib.report_pdf(cid, report["name"])
    assert first["name"] != second["name"]
    assert lib.report_file(cid, first["name"]).read_bytes().startswith(b"%PDF")


@pytest.mark.skipif(os.name != "posix", reason="Raw POSIX filename bytes")
def test_preview_serializes_byte_preserving_file_reference(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    raw = os.fsencode(tmp_path) + b"/record-\xff.csv"
    with open(raw, "wb") as stream:
        stream.write(b"Description\nRecorded\n")
    source = os.fsdecode(raw)
    with TestClient(create_app(tmp_path / "cases"), raise_server_exceptions=False) as client:
        cid = client.post("/api/cases", json={"name": "Review"}).json()["id"]
        response = client.post(
            f"/api/cases/{cid}/preview",
            content=json.dumps({"source": source}, ensure_ascii=True).encode("ascii"),
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 200
        assert response.json()["path"] == source


@pytest.mark.skipif(os.name != "posix", reason="Raw POSIX filename bytes")
def test_import_publishes_byte_preserving_file_reference_in_case_session(tmp_path, monkeypatch):
    import base64

    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    raw = os.fsencode(tmp_path) + b"/record-\xff.csv"
    with open(raw, "wb") as stream:
        stream.write(b"Description\nRecorded\n")
    source = os.fsdecode(raw)
    with TestClient(create_app(tmp_path / "cases"), raise_server_exceptions=False) as client:
        cid = client.post("/api/cases", json={"name": "Review"}).json()["id"]
        route = f"/api/cases/{cid}"
        response = client.post(
            route + "/import",
            content=json.dumps({"source": source}, ensure_ascii=True).encode("ascii"),
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 200, response.text
        detail = client.get(route).raise_for_status().json()
        [analysis] = detail["analyses"]
        assert analysis["source"] == source
        assert os.fsencode(analysis["source"]) == raw
        rows = client.get(route + "/analyses/0/rows").raise_for_status().json()
        assert rows["rows"] == [[1, "Recorded", f"[filesystem bytes] {raw!r}", "native"]]
        exported = client.get(route + "/session").raise_for_status().json()
        session = json.loads(base64.b64decode(exported["content"], validate=True))
        assert os.fsencode(session["documents"][0]["source"]["path"]) == raw


def test_bulk_indicators_keep_requested_metadata(host):
    lib, cid, _ = host
    lib.add_indicator(
        cid,
        ["192.0.2.1", "192.0.2.2"],
        label="Recorded review",
        status="confirmed",
        tags=["review"],
    )
    values = case_workspace.load(lib.library.folder(cid))["iocs"]
    assert len(values) == 2
    assert all(
        i["label"] == "Recorded review" and i["status"] == "confirmed" and i["tags"] == ["review"]
        for i in values
    )


def test_health_reports_background_activity_until_job_finishes(tmp_path, monkeypatch):
    import time

    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    with TestClient(create_app(tmp_path / "cases")) as client:
        lib = client.app.state.library
        cid = lib.create_case("Review")["id"]
        _save(lib, cid, _sources((lib, cid, tmp_path), ("One",)))
        running, release = threading.Event(), threading.Event()
        original = lib.search

        def delayed(*args, **kwargs):
            running.set()
            assert release.wait(10)
            return original(*args, **kwargs)

        monkeypatch.setattr(lib, "search", delayed)
        idle = client.get("/health").json().get("busy")
        job = lib.start_task(cid, "search", {"text": "One"})["job"]
        assert running.wait(10)
        try:
            assert client.get("/health").json().get("busy") is True
        finally:
            release.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if lib.task(job)["finished"]:
                break
            time.sleep(0.02)
        assert idle is False
        assert client.get("/health").json()["busy"] is False


def test_closed_evidence_proof_contains_stable_grid_identity(host):
    from fireblade.web.row_tags import field_proof

    lib, cid, _ = host
    first, second = _sources(host, ("One", "Two"))
    _save(lib, cid, [first, second])
    lib.close_analysis(cid, 0)
    proof = field_proof(lib, cid, "One.duckdb", 1)
    assert proof["analysis"] is None
    assert proof["recorded_path"] == first.path
    assert proof["closed_index"] == 0
    assert proof["values"] == ["One"]


def test_chainsaw_report_refuses_unverified_document_reference(tmp_path):
    """No detector is invoked; validate an already-written synthetic result."""
    from fireblade.web.chainsaw import result_table

    raw = tmp_path / "result.jsonl"
    raw.write_text(
        json.dumps(
            {
                "name": "Recorded review",
                "kind": "individual",
                "document": {"path": "unrecorded.evtx", "data": {"Event": {"System": {}}}},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    output = tmp_path / "result.csv"
    with pytest.raises(ValueError, match="(?i)(unverified|source|reference)"):
        result_table(raw, output, {})


def test_partial_certificate_result_keeps_durable_journal_and_no_missing_path(host, monkeypatch):
    """Exercise response diagnostics only; the destructive core is never called."""
    lib, cid, root = host
    journal = root / "journal.jsonl"
    journal.write_text('{"status":"partial"}\n', encoding="utf-8")

    def harmless_result(*_args, **_kwargs):
        return {
            "id": cid,
            "method": "test",
            "status": "partial",
            "files": [],
            "journal": str(journal),
            "certificate_error": "Renderer unavailable",
            "folder_removed": False,
            "remaining_folders": ["retained"],
        }

    monkeypatch.setattr("fireblade.core.case_destruction.destroy_case", harmless_result)
    result = lib.destroy(cid, confirmation="Review case")
    assert result["status"] == "partial"
    assert not result["certificate"]
    assert result["certificate_error"] == "Renderer unavailable"
    assert result["journal"] == str(journal)
    assert result["folder_removed"] is False


def test_timeline_http_download_streams_generated_csv(tmp_path, monkeypatch):
    from fireblade.web.server import TemporaryDownloadResponse

    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    monkeypatch.setattr(TemporaryDownloadResponse, "chunk_size", 64)
    source = _csv(
        tmp_path / "events.csv",
        ["Timestamp", "Description"],
        [["2026-07-02T01:00:00Z", "Recorded"]],
    )
    app = create_app(tmp_path / "cases")
    emitted = []

    async def record_response(scope, receive, send):
        async def record(message):
            if (
                scope.get("path", "").endswith("/timeline/export")
                and message["type"] == "http.response.body"
            ):
                emitted.append(message.get("body", b""))
            await send(message)

        await app(scope, receive, record)

    with TestClient(record_response) as client:
        lib = app.state.library
        cid = lib.create_case("Review")["id"]
        lib.import_source(cid, source)
        original = Path.read_bytes

        def read_bytes(path):
            if path.name == "timeline.csv":
                pytest.fail("An HTTP export must stream its temporary CSV")
            return original(path)

        monkeypatch.setattr(Path, "read_bytes", read_bytes)
        response = client.get(f"/api/cases/{cid}/timeline/export")
        assert response.status_code == 200
        assert response.headers["X-Fireblade-written"] == "1"
        assert "Recorded" in response.text
        assert len([part for part in emitted if part]) > 1
        assert all(len(part) <= 64 for part in emitted)
        assert b"".join(emitted) == response.content


def test_unpublished_import_retains_a_resumable_receipt(host):
    import time

    lib, cid, root = host
    earlier = _sources(host, ("One", "Two"))
    _save(lib, cid, earlier)
    offline = root / "offline.duckdb"
    Path(earlier[1].path).rename(offline)
    try:
        with pytest.raises(ServiceError):
            lib.import_source(cid, _csv(root / "Three.csv", ["Record"], [["Three"]]))
        [receipt] = lib.imports(cid)["collections"]
        assert receipt["resumable"] is True
        assert receipt["publication_pending"] is True
    finally:
        offline.rename(earlier[1].path)
    job = lib.resume_import_job(cid, receipt["name"])["job"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = lib.import_job(job)
        if result["finished"]:
            break
        time.sleep(0.02)
    assert result["status"] == "complete", result
    assert [entry["label"] for entry in lib.case(cid)["analyses"]] == [
        "One.csv",
        "Two.csv",
        "Three.csv",
    ]
    assert not lib.imports(cid)["collections"][0]["publication_pending"]


def test_table_import_preserves_already_published_analysis_on_late_error(host, monkeypatch):
    lib, cid, root = host
    source = _workbook(root / "workbook.xlsx")
    publish = lib._publish_import

    def after_publication(*args, **kwargs):
        publish(*args, **kwargs)
        raise OSError("Synthetic failure after publication settled")

    monkeypatch.setattr(lib, "_publish_import", after_publication)
    with pytest.raises(OSError, match="Synthetic"):
        lib.import_table(cid, source)
    [entry] = lib.case(cid)["analyses"]
    assert entry["found"] is True
    assert lib.rows(cid, 0)["rows"] == [[1, "One"]]


def test_upload_staging_reserves_case_before_writing_evidence(tmp_path, monkeypatch):
    """Archive is stubbed; verify a normal upload's entire activity lifetime."""
    from fireblade.web import server

    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    with TestClient(create_app(tmp_path / "cases")) as client:
        lib = client.app.state.library
        cid = lib.create_case("Review")["id"]
        staging, release = threading.Event(), threading.Event()
        original = server._store_upload

        def store(*args, **kwargs):
            staging.set()
            assert release.wait(10)
            return original(*args, **kwargs)

        def harmless_archive(_library, _identifier, target):
            target.write_text("synthetic result", encoding="utf-8")
            return {"removed_bytes": 0}

        monkeypatch.setattr(server, "_store_upload", store)
        monkeypatch.setattr("fireblade.core.case_storage.archive_and_release", harmless_archive)
        with ThreadPoolExecutor(1) as pool:
            uploaded = pool.submit(
                client.post,
                f"/api/cases/{cid}/upload",
                files={"file": ("records.csv", b"Description\nOne\n")},
            )
            assert staging.wait(10)
            try:
                with pytest.raises(ServiceError, match="(?i)(running|busy|progress)"):
                    lib.archive_case(cid)
            finally:
                release.set()
            uploaded.result(timeout=10).raise_for_status()


def test_finding_scope_keeps_a_large_group_exact_through_grid_and_export(host):
    lib, cid, root = host
    source = _csv(
        root / "hayabusa-review.csv",
        ["Timestamp", "RuleTitle", "Computer", "Channel", "Level", "EventID", "RuleID"],
        [
            ["2026-11-02T10:00:00Z", "Review", "LAB", "First", "low", str(number), "r"]
            for number in range(150)
        ]
        + [["2026-11-02T10:00:00Z", "Review", "LAB", "Second", "low", "150", "r"]],
    )
    snap = _snapshot(lib.library.folder(cid) / "alerts.duckdb", source)
    _save(lib, cid, [snap])
    group = next(item for item in lib.findings_view(cid)["groups"] if item["count"] == 150)
    try:
        scope = lib.finding_scope(cid, 0, group["key"], recorded_path=snap.path)
    except ServiceError as exc:
        pytest.fail(f"The exact large group must remain inspectable: {exc}")
    assert scope["count"] == 150
    page = lib.rows(cid, 0, expression=scope["expression"], limit=200)
    assert page["total"] == 150
    assert {row[0] for row in page["rows"]} == set(range(1, 151))
    target = lib.export(cid, 0, expression=scope["expression"], recorded_path=snap.path)
    with target.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 150 and {row["Channel"] for row in rows} == {"First"}


def test_event_host_is_distinct_from_catscale_collector_in_observation(host):
    lib, cid, root = host
    source = _csv(
        root / "events.csv",
        ["Hôte", "Hôte déclaré", "Description"],
        [["COLLECTOR", "EVENT-HOST", "Recorded"]],
    )
    _save(lib, cid, [_snapshot(lib.library.folder(cid) / "events.duckdb", source)])
    lib.row_mark(cid, 0, 1, "H", "Review", "")
    [event] = case_workspace.load(lib.library.folder(cid))["evidence_events"]
    assert event["machine"] == "EVENT-HOST"
    assert event["field_sources"]["machine"]["columns"] == ["Hôte déclaré"]


@pytest.mark.parametrize("operation", ["save_case", "export_package"])
@pytest.mark.parametrize("damage", ["missing", "incomplete"])
def test_incomplete_session_does_not_replace_case_or_good_package(host, operation, damage):
    lib, cid, _ = host
    first, closed = _sources(host, ("One", "Two"))
    _save(lib, cid, [first], closed=[closed])
    lib.export_package(cid)
    previous = lib.package_file(cid).read_bytes()
    data = lib.library.read(cid)
    session = lib.library.session_path(data)
    if damage == "missing":
        session.unlink()
    else:
        payload = json.loads(session.read_text())
        payload["closed"] = []
        session.write_text(json.dumps(payload))
    with pytest.raises(ServiceError, match="(?i)session"):
        getattr(lib, operation)(cid)
    assert lib.library.read(cid) == data
    assert lib.package_file(cid).read_bytes() == previous


def test_invalid_active_tab_cannot_overwrite_a_restorable_package(host):
    lib, cid, _ = host
    _save(lib, cid, _sources(host, ("One",)))
    lib.export_package(cid)
    previous = lib.package_file(cid).read_bytes()
    session = lib.library.session_path(lib.library.read(cid))
    payload = json.loads(session.read_text())
    payload["active"] = 1
    session.write_text(json.dumps(payload))
    with pytest.raises((ServiceError, ValueError), match="(?i)(active|actif|session)"):
        lib.export_package(cid)
    assert lib.package_file(cid).read_bytes() == previous


@pytest.mark.parametrize("damage", ["active", "header", "closed-header", "lease", "lock"])
def test_history_restore_rejects_unusable_or_busy_session_before_publication(host, damage):
    lib, cid, _ = host
    first, second = _sources(host, ("One", "Two"))
    _save(lib, cid, [first], closed=[second])
    record = lib.library.read(cid)
    path = lib.library.session_path(record)
    _save(lib, cid, [second])
    current = lib.library.folder(cid) / "case.json"
    previous = current.read_bytes()

    def restore():
        lib.restore_history(cid, record["revision"] + ".json")

    if damage in ("lease", "lock"):
        with getattr(lib.library, damage)(cid), pytest.raises((ServiceError, ValueError)):
            restore()
    else:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if damage == "active":
            payload["active"] = 1
        else:
            key = "closed" if damage == "closed-header" else "documents"
            payload[key][0]["header"] = None
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ServiceError, match="(?i)session"):
            restore()
    assert current.read_bytes() == previous
    assert lib.rows(cid, 0)["rows"] == [[1, "Two"]]
    lib.save_case(cid)
