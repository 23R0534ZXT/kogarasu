"""Every group of the Host API, exercised on a real case.

The parity document says a command is covered "when it works in the browser and
was exercised there". This file is the second half of that proof on the server
side: one test per group of routes, over a case written the way the desktop
writes it, so a route cannot drift into a decorated stub without a red test.
"""

import csv
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from fireblade.core.engine import Case
from fireblade.core.investigations import InvestigationLibrary
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.web.service import Library, ServiceError


def _write_csv(path, rows=None):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp", "Artifact", "User", "SourceIP"])
        writer.writerows(
            rows
            or [
                ["2026-11-02T10:00:00Z", "EVTX", "alice", "192.0.2.10"],
                ["2026-11-02T10:01:00Z", "EVTX", "bob", "192.0.2.20"],
                ["2026-11-02T10:02:00Z", "Prefetch", "alice", ""],
            ]
        )


@pytest.fixture()
def case_with_analysis(tmp_path):
    root = tmp_path / "cases"
    root.mkdir()
    library = InvestigationLibrary(root)
    data = library.create("Routes case", "Written by the test", "windows")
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


@pytest.fixture()
def service(case_with_analysis):
    root, identifier = case_with_analysis
    library = Library(root)
    try:
        yield library, identifier
    finally:
        library.close()


def test_health_and_settings_expose_what_the_instance_runs(service):
    library, _identifier = service
    payload = library.settings()
    assert payload["page_size"] > 0
    assert payload["readers"], "the reader inventory must never be empty"
    assert "auto" in payload["csv_encodings"]
    assert ";" in payload["csv_delimiters"]


def test_host_shell_revalidates_and_versions_its_relative_scripts_and_styles(tmp_path):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    with TestClient(create_app(tmp_path / "cases")) as client:
        page = client.get("/").raise_for_status()
        assert "no-cache" in page.headers["cache-control"].split(", ")
        references = re.findall(
            r'\b(?:href|src)="(/?static/[^"?]+\.(?:css|js)(?:\?[^"\s]*)?)"', page.text
        )
        paths = set()
        for reference in references:
            url = urlsplit(reference)
            assert url.path.startswith("static/"), reference
            paths.add(url.path)
            asset = client.get(f"/{reference}").raise_for_status()
            assert parse_qs(url.query) == {"v": [hashlib.sha256(asset.content).hexdigest()[:16]]}
        assert {
            "static/app.css",
            "static/app.js",
            "static/memory-explore.css",
            "static/memory.js",
        } <= paths


def test_go_to_position_is_preserved_when_dates_are_formatted(service):
    from fireblade.core.sessions import read_session

    library, identifier = service
    data = library.library.read(identifier)
    documents, active = read_session(library.library.session_path(data))
    documents[0].view.timestamp_columns = [0]
    library.library.save(identifier, documents, active, [], None, data["revision"])

    payload = library.rows(identifier, 0, limit=1, position=3, date_format="iso7")
    assert payload["offset"] == 2
    assert payload["rows"][0][0] == 3
    assert payload["rows"][0][1].endswith(".0000000Z")
    assert payload["located_position"] == 3


def test_the_profile_catalogue_is_readable(service):
    library, _identifier = service
    payload = library.profiles()
    names = [item["name"] for item in payload["profiles"]]
    assert "EvtxECmd" in names
    assert all(item["signature"] for item in payload["profiles"])


def test_display_layout_is_saved_in_the_analysis(service):
    library, identifier = service
    library.save_display(
        identifier,
        0,
        {
            "widths": {"1": 120},
            "hidden": [1, 3],
            "hidden_empty": [3, 5],
            "pinned": [2],
            "pinned_right": [4],
        },
    )
    restored = library.display(identifier, 0)
    assert restored["hidden"] == [1, 3]
    assert restored["hidden_empty"] == [3]
    assert restored["pinned"] == [2]
    assert restored["pinned_right"] == [4]
    assert restored["widths"].get("1") == 120


def test_bookmarks_and_cell_notes_round_trip(service):
    library, identifier = service
    row_id = library.rows(identifier, 0, limit=1)["rows"][0][0]
    library.bookmark(identifier, 0, row_id, "seen in the lateral movement")
    marks = {item["row_id"]: item["note"] for item in library.bookmarks(identifier, 0)["bookmarks"]}
    assert marks[row_id] == "seen in the lateral movement"
    library.cell_note(identifier, 0, row_id, 2, "the account is the pivot")
    notes = library.cell_notes(identifier, 0, [row_id])["notes"]
    assert notes[str(row_id)]["2"] == "the account is the pivot"
    # An empty note removes the mark, as the desktop does.
    library.bookmark(identifier, 0, row_id, "")
    assert library.bookmarks(identifier, 0)["bookmarks"] == []
    assert library.rows(identifier, 0, bookmarks_only=True)["total"] == 0


def test_adding_a_plain_bookmark_preserves_a_concurrent_note(case_with_analysis):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    root, identifier = case_with_analysis
    path = f"/api/cases/{identifier}/analyses/0"
    with TestClient(create_app(root)) as client:
        client.post(
            path + "/bookmark", json={"row_id": 1, "note": "An existing note"}
        ).raise_for_status()
        for row in (1, 2):
            client.post(path + "/bookmark", json={"row_id": row, "mode": "mark"}).raise_for_status()
        expected = {1: "An existing note", 2: ""}
        marks = client.get(path + "/bookmarks").raise_for_status().json()["bookmarks"]
        assert {mark["row_id"]: mark["note"] for mark in marks} == expected


def test_clearing_bookmark_text_keeps_only_an_existing_bookmark(case_with_analysis):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    root, identifier = case_with_analysis
    path = f"/api/cases/{identifier}/analyses/0"
    with TestClient(create_app(root)) as client:
        client.post(
            path + "/bookmark", json={"row_id": 1, "note": "An existing note"}
        ).raise_for_status()
        for row in (1, 2):
            client.post(
                path + "/bookmark", json={"row_id": row, "mode": "clear_note"}
            ).raise_for_status()
        marks = client.get(path + "/bookmarks").raise_for_status().json()["bookmarks"]
        assert marks == [{"row_id": 1, "note": ""}]


def test_views_are_named_and_replayed(service):
    library, identifier = service
    library.save_view(
        identifier,
        0,
        "Prefetch only",
        {
            "filters": [{"column": 1, "operator": "eq", "value": "Prefetch"}],
            "sort": 1,
            "descending": False,
        },
    )
    assert "Prefetch only" in library.views(identifier, 0)["views"]
    view = library.view(identifier, 0, "Prefetch only")
    assert view["filters"][0]["value"] == "Prefetch"
    assert view["sort"] == 1
    with pytest.raises(ServiceError):
        library.view(identifier, 0, "not a view")


def test_colour_rules_round_trip(service):
    library, identifier = service
    library.save_rules(
        identifier,
        0,
        [
            {
                "column": 1,
                "operator": "eq",
                "value": "EVTX",
                "background": "#ffe08a",
                "foreground": "#202020",
                "bold": False,
                "enabled": True,
            }
        ],
    )
    stored = library.rules(identifier, 0)["rules"]
    assert len(stored) == 1
    assert stored[0]["value"] == "EVTX"
    with pytest.raises(ServiceError):
        library.save_rules(identifier, 0, [{"column": 1, "operator": "nonsense", "value": "x"}])


def test_a_derived_column_is_added_to_the_analysis(service):
    library, identifier = service
    payload = library.add_derived(
        identifier,
        0,
        {
            "name": "UTC timestamp",
            "operation": "timestamp",
            "columns": ["Timestamp"],
            "format": "iso",
        },
    )
    assert payload["added"] == "UTC timestamp"
    stored = library.derived_columns(identifier, 0)
    assert stored["derived"], "the analysis keeps the definition it was given"
    assert any(name.endswith("UTC timestamp") for name in stored["columns"])
    with pytest.raises(ValueError):
        library.add_derived(
            identifier, 0, {"name": "broken", "operation": "upper", "columns": ["User"]}
        )


def test_the_timeline_counts_the_dated_rows(service):
    library, identifier = service
    payload = library.timeline(identifier)
    assert payload["count"] == 3
    assert len(payload["rows"]) == 3
    assert payload["sources"], "the legend must name the analysis it read"
    assert payload["sources"][0]["dated"] == 3
    assert payload["histogram"]["bins"] > 0


def test_the_timeline_indexes_an_analysis_while_the_grid_keeps_it_open(service, monkeypatch):
    from fireblade.core.timeline import TimelineStore

    library, identifier = service
    grid = library._case_for(identifier, 0)
    build = TimelineStore.build

    def build_with_open_grid(store, *args, **kwargs):
        # This is the order when the browser requests rows as the timeline starts.
        assert library.rows(identifier, 0)["total"] == 3
        return build(store, *args, **kwargs)

    monkeypatch.setattr(TimelineStore, "build", build_with_open_grid)
    payload = library.timeline(identifier)
    assert payload["count"] == 3
    assert not payload["sources"][0]["error"]
    assert library._case_for(identifier, 0) is grid
    assert library.rows(identifier, 0)["total"] == 3


def test_a_global_search_finds_the_value_and_names_its_analysis(service):
    library, identifier = service
    payload = library.search(identifier, "alice")
    assert payload["total"] >= 2
    assert payload["analyses"], "a hit must say which analysis it comes from"
    assert payload["analyses"][0]["count"] >= 1
    with pytest.raises(ServiceError):
        library.search(identifier, "   ")


def test_an_ioc_scan_matches_the_pasted_indicator(service):
    library, identifier = service
    payload = library.ioc_scan(identifier, 0, "192.0.2.20\nalice.example.com")
    assert payload["indicators"] == 2, "both pasted indicators must be parsed"
    assert payload["scanned"] == 3
    assert payload["hits"], "the pasted address is in the case"
    assert payload["hits"][0]["kind"] == "ip"
    assert payload["saved"], "a scan leaves a hunt file in the case"
    with pytest.raises(ServiceError):
        library.ioc_scan(identifier, 0, "")


def test_a_rejected_ioc_line_is_named_with_its_reason_in_english(service):
    library, identifier = service
    payload = library.ioc_scan(identifier, 0, "192.0.2.20\nbackdoor")
    assert payload["indicators"] == 1 and payload["rejected"] == 1
    assert payload["rejected_lines"] == [
        {"line": 2, "value": "backdoor", "reason": "Invalid domain name"}
    ]


def test_an_ioc_hunt_is_saved_and_replayed(service):
    library, identifier = service
    first = library.ioc_scan(identifier, 0, "192.0.2.20")
    hunts = library.hunts(identifier)["hunts"]
    assert hunts, "a hunt must leave a record in the case"
    replayed = library.hunt(identifier, first["saved"])
    assert replayed["indicators"], "a saved hunt restores its indicator list"
    assert hunts[0]["hits"] >= 1


def test_the_attack_graph_of_an_empty_case_is_empty_and_says_what_to_do(service):
    """No finding and no declared machine is a state of the case, not an HTTP failure."""
    library, identifier = service
    graph = library.graph(identifier)
    assert graph["empty"] is True and graph["nodes"] == [] and graph["edges"] == []
    assert "machine" in graph["message"] or "detection" in graph["message"]
    # Only an export has nothing to export: that one is refused, with the reason.
    with pytest.raises(ServiceError) as caught:
        library.graph(identifier, navigator=True)
    assert "nothing to export" in str(caught.value).lower()


def test_the_client_report_is_written_and_served_back(service):
    library, identifier = service
    row_id = library.rows(identifier, 0, limit=1)["rows"][0][0]
    library.bookmark(identifier, 0, row_id, "opening of the escalation")
    payload = library.report(identifier, "Case report", "for the client")
    name = payload["name"] if isinstance(payload, dict) else payload
    path = library.report_file(identifier, name)
    text = path.read_text(encoding="utf-8", errors="replace")
    assert "Case report" in text
    assert "opening of the escalation" in text


def test_tracking_actions_are_created_updated_and_exported(service):
    library, identifier = service
    created = library.add_action(
        identifier, {"title": "Ask for DNS logs", "owner": "client", "priority": "high"}
    )
    action_id = created.get("id") or created.get("action", {}).get("id")
    assert action_id
    library.update_action(identifier, action_id, {"status": "done"})
    listing = library.workspace(identifier)
    assert listing is not None
    csv_text = library.actions_csv(identifier)
    assert "Ask for DNS logs" in csv_text and "done" in csv_text


def test_pivot_answers_what_launched_a_process(service, tmp_path):
    """A row that names a process is answered; a row that names none is refused."""
    library, identifier = service
    with pytest.raises(ServiceError):
        library.pivot(identifier, 0, library.rows(identifier, 0, limit=1)["rows"][0][0])
    processes = tmp_path / "processes.csv"
    with processes.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp", "EventId", "Image", "ParentImage"])
        writer.writerows(
            [
                [
                    "2026-11-02T10:00:00Z",
                    "4688",
                    r"C:\Windows\notepad.exe",
                    r"C:\Windows\explorer.exe",
                ],
                ["2026-11-02T10:01:00Z", "4688", r"C:\Windows\cmd.exe", r"C:\Windows\notepad.exe"],
            ]
        )
    library.import_source(identifier, processes)
    index = len(library.case(identifier)["analyses"]) - 1
    row_id = library.rows(identifier, index, limit=1)["rows"][0][0]
    payload = library.pivot(identifier, index, row_id)
    assert payload["anchor"]["process"].endswith("notepad.exe")
    assert payload["total"] >= 1, "the child process must be found"


def test_the_import_history_lists_the_files_of_the_case(service):
    library, identifier = service
    payload = library.imports(identifier)
    assert "collections" in payload


def test_detection_refuses_with_a_readable_reason(service):
    library, identifier = service
    with pytest.raises(ServiceError) as caught:
        library.detect(identifier, "low")
    message = str(caught.value)
    assert message and "Hayabusa" not in message or message.endswith("."), message
    assert len(message) > 10, "a refusal must say why"


@pytest.mark.parametrize(("level", "events"), [("high", ["104"]), ("critical", [])])
@pytest.mark.parametrize("summary_only", [False, True])
def test_detection_reports_and_exports_only_the_current_run(
    service, monkeypatch, level, events, summary_only
):
    from types import SimpleNamespace

    from fireblade.core.collection import Collection

    library, identifier = service
    collection = library.library.folder(identifier) / "collections" / "import-evtx"
    older = collection / "results" / "hayabusa-a-older"
    latest = collection / "results" / "hayabusa-z-latest"
    older.mkdir(parents=True)
    latest.mkdir()
    header = "Timestamp,RuleTitle,Level,Computer,EventID\n"
    high = "2026-11-02T10:00:00Z,High fixture,high,PC-1,104\n"
    medium = "2026-11-02T11:00:00Z,Medium fixture,med,PC-1,7040\n"
    for name in ("hayabusa.csv", "Alertes Hayabusa.csv"):
        (older / name).write_text(header + high + medium, encoding="utf-8")
    output = latest / "Alertes Hayabusa.csv"
    report = {"files": [{"tools": ["EvtxECmd"]}]}
    report_path = collection / "collection.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")

    def analyze(min_level, *, rules_base):
        text = header + (high if min_level == "high" else "")
        (latest / "hayabusa.csv").write_text(text, encoding="utf-8")
        output.write_text(text, encoding="utf-8")
        report["detection"] = {
            "outputs": [{"csv": str(output)}],
            "status": "complete",
            "alerts": len(events),
        }
        report_path.write_text(json.dumps(report), encoding="utf-8")

    monkeypatch.setattr(
        Collection, "reopen", lambda *_: SimpleNamespace(report=report, analyze=analyze)
    )
    if summary_only:
        import time

        job = library.start_task(identifier, "detect", {"min_level": level, "summary_only": True})[
            "job"
        ]
        deadline = time.monotonic() + 10
        while (task := library.task(job))["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert task["status"] == "done", task
        result = task["result"]
        assert result["findings"] == result["runs"][0]["findings"] == []
    else:
        result = library.detect(identifier, level)
        assert [row["EventID"] for row in result["findings"]] == events
    source = library.detection_sources(identifier, collection.name)
    with source.open(encoding="utf-8", newline="") as stream:
        exported_events = [row["EventID"] for row in csv.DictReader(stream)]
    assert result["total"] == len(events)
    assert exported_events == events
    assert library.graph(identifier).get("groups", 0) == len(events)


def test_empty_latest_detection_replaces_previous_findings_and_graph(service):
    library, identifier = service
    folder = library.library.folder(identifier)
    record = library.library.read(identifier)
    header = "Timestamp,RuleTitle,Level,Computer,EventID,MitreTactics,MitreTags\n"
    prior_row = "2026-11-02T10:00:00Z,History only,high,PC-1,104,Stealth,T1070.001\n"
    analyses = []
    for position, content in enumerate((header + prior_row, header)):
        source = folder / f"Hayabusa alerts {position}.csv"
        source.write_text(content, encoding="utf-8")
        analysis = Case(source.with_suffix(".timeline"))
        try:
            analysis.import_csv(source)
            analyses.append(
                AnalysisSnapshot(
                    path=str(analysis.path),
                    source_info=dict(analysis.info),
                    view=View(),
                    header_state=b"",
                )
            )
        finally:
            analysis.close()
    library.library.save(identifier, analyses, 1, [], None, record["revision"])

    findings = library.findings_view(identifier)
    graph = library.graph(identifier)
    assert (findings["analysis"], findings["groups"], graph.get("empty")) == (1, [], True)


@pytest.mark.parametrize("second_events", ([], ["7040"]))
def test_case_findings_use_the_completed_run_of_every_collection(service, second_events):
    library, identifier = service
    folder = library.library.folder(identifier)
    case_record = library.library.read(identifier)
    header = "Timestamp,RuleTitle,Level,Computer,EventID,MitreTactics,MitreTags\n"
    snapshots = []
    for collection_name, run, events in (
        ("import-a", "current-a", ["104"]),
        ("import-b", "historical-b", ["9999"]),
        ("import-b", "current-b", second_events),
    ):
        collection = folder / "collections" / collection_name
        result = collection / "results" / ("hayabusa-" + run)
        result.mkdir(parents=True)
        source = result / "Alertes Hayabusa.csv"
        source.write_text(
            header
            + "".join(
                f"2026-11-02T10:00:00Z,Shared rule,high,PC-1,{event},Stealth,T1070.001\n"
                for event in events
            ),
            encoding="utf-8",
        )
        analysis = Case(collection / "analyses" / (run + ".timeline"))
        try:
            analysis.import_csv(source)
            snapshots.append(
                AnalysisSnapshot(
                    path=str(analysis.path),
                    source_info=dict(analysis.info),
                    view=View(),
                    header_state=b"",
                )
            )
        finally:
            analysis.close()
        receipt = {
            "documents": [
                {"path": item.path, "source": item.source_info}
                for item in snapshots
                if Path(item.path).parent.parent == collection
            ],
            "detection": {
                "status": "complete",
                "analysis": str(analysis.path),
                "outputs": [{"csv": str(source), "analysis": str(analysis.path)}],
            },
        }
        (collection / "collection.json").write_text(json.dumps(receipt), encoding="utf-8")
    library.library.save(identifier, snapshots, 2, [], None, case_record["revision"])
    expected = ["104", *second_events]

    def evidence():
        graph = library.graph(identifier)
        return next(node for node in graph["nodes"] if node["kind"] == "host")["evidence"]

    assert [
        group["event_ids"][0] for group in library.findings_view(identifier)["groups"]
    ] == expected
    assert [
        (item["event_ids"][0], item["analysis"], item["rows"]) for item in evidence()["items"]
    ] == [
        ("104", 0, [1]),
        *([("7040", 2, [1])] if second_events else []),
    ]
    library.close_analysis(identifier, 2)
    assert [
        group["event_ids"][0] for group in library.findings_view(identifier)["groups"]
    ] == expected
    assert [(item["event_ids"][0], item["analysis"]) for item in evidence()["items"]] == [
        ("104", 0),
        *([("7040", None)] if second_events else []),
    ]
    assert library.client_report(identifier, preview=True, include_findings=True)[
        "findings"
    ] == len(expected)

    latest_receipt = folder / "collections" / "import-b" / "collection.json"
    receipt = json.loads(latest_receipt.read_text(encoding="utf-8"))
    for interrupted in ("cancelled", "error"):
        receipt["detection"] = {"status": interrupted, "outputs": []}
        latest_receipt.write_text(json.dumps(receipt), encoding="utf-8")
        assert [
            group["event_ids"][0] for group in library.findings_view(identifier)["groups"]
        ] == expected
        with library.detection_sources(identifier, "import-b").open(
            encoding="utf-8", newline=""
        ) as stream:
            assert [row["EventID"] for row in csv.DictReader(stream)] == second_events


def test_the_unknown_case_is_refused_everywhere(service):
    library, _identifier = service
    for call in (
        lambda: library.case("missing"),
        lambda: library.rows("missing", 0),
        lambda: library.workspace("missing"),
    ):
        with pytest.raises((ServiceError, KeyError, OSError, ValueError)):
            call()


ALERTS = [
    [
        "2026-11-02T10:00:00Z",
        "Suspicious Logon",
        "high",
        "PC-1",
        "Security",
        "4624",
        "Credential Access",
        "T1003",
        "logon outside hours",
    ],
    [
        "2026-11-02T10:05:00Z",
        "Suspicious Logon",
        "high",
        "PC-2",
        "Security",
        "4624",
        "Credential Access",
        "T1003",
        "logon outside hours",
    ],
    [
        "2026-11-02T11:00:00Z",
        "LSASS access",
        "critical",
        "PC-1",
        "Security",
        "4656",
        "Credential Access",
        "T1003.001",
        "handle to lsass",
    ],
]


def _import_alerts(library, identifier, tmp_path):
    source = tmp_path / "Alertes Hayabusa.csv"
    with source.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "Timestamp",
                "RuleTitle",
                "Level",
                "Computer",
                "Channel",
                "EventID",
                "MitreTactics",
                "MitreTags",
                "Details",
            ]
        )
        writer.writerows(ALERTS)
    library.import_source(identifier, source)
    return len(library.case(identifier)["analyses"]) - 1


def test_a_finding_marks_every_alert_it_names(service, tmp_path):
    """The desktop marks a finding's alerts in one gesture; so does the Host."""
    library, identifier = service
    index = _import_alerts(library, identifier, tmp_path)
    result = library.bookmark_finding(
        identifier,
        index,
        {
            "Timestamp": "2026-11-02T10:05:00Z",
            "Computer": "PC-2",
            "EventID": "4624",
            "RuleTitle": "Suspicious Logon",
        },
    )
    assert result["matched"] == 1
    assert result["marked"] == 1
    marks = library.bookmarks(identifier, index)["bookmarks"]
    assert len(marks) == 1
    assert marks[0]["note"] == "Hayabusa: Suspicious Logon"
    # Only the rule name: every alert it fired on is marked.
    result = library.bookmark_finding(identifier, index, {"RuleTitle": "Suspicious Logon"})
    assert result["matched"] == 2
    assert len(library.bookmarks(identifier, index)["bookmarks"]) == 2


def test_the_alert_sources_of_a_run_can_be_taken_away(service):
    library, identifier = service
    folder = (
        library.library.folder(identifier)
        / "collections"
        / "import-test"
        / "results"
        / "hayabusa-abc"
    )
    folder.mkdir(parents=True)
    alerts = folder / "Alertes Hayabusa.csv"
    alerts.write_text("Timestamp,RuleTitle\n2026-11-02T10:00:00Z,Rule\n", encoding="utf-8")
    assert library.detection_sources(identifier, "import-test") == alerts
    with pytest.raises(ServiceError):
        library.detection_sources(identifier, "import-missing")


def test_merging_the_same_collection_twice_adds_nothing(service, tmp_path):
    """A detection re-reads its collection: its analyses must not double up."""
    library, identifier = service
    source = tmp_path / "again.csv"
    _write_csv(source)
    imported = library.import_source(identifier, source)
    before = len(library.case(identifier)["analyses"])
    session = Path(imported["collection"]) / "collection.fireblade-session"
    assert session.is_file()
    _first, added = library._merge_session(identifier, session)
    assert added == 0
    assert len(library.case(identifier)["analyses"]) == before


def test_an_analysis_is_found_by_its_path(service, tmp_path):
    library, identifier = service
    source = tmp_path / "located.csv"
    _write_csv(source)
    library.import_source(identifier, source)
    analyses = library.case(identifier)["analyses"]
    assert library._analysis_index_of(identifier, analyses[-1]["path"]) == len(analyses) - 1
    assert library._analysis_index_of(identifier, "/nowhere/absent.timeline") is None


DEMO_PLUGIN = {
    "name": "Demo profile",
    "signature": ["Timestamp", "User"],
    "columns": ["Timestamp", "User"],
    "timestamp": ["Timestamp"],
    "booleans": [],
    "transforms": [],
}


def test_a_presentation_plugin_is_installed_and_listed(service, tmp_path):
    """A plugin declares columns and types; installing it makes the core see it."""
    library, _identifier = service
    library.plugins_root = tmp_path / "plugins"
    installed = library.install_plugin(DEMO_PLUGIN)
    assert installed["name"] == "Demo profile"
    listing = library.plugins()
    assert [item["name"] for item in listing["plugins"]] == ["Demo profile"]
    assert listing["files"] == [Path(installed["path"]).name]
    assert listing["errors"] == []
    # A broken file is reported, never silently skipped.
    (library.plugins_root / "broken.json").write_text("{not json", encoding="utf-8")
    assert library.plugins()["errors"]
    with pytest.raises((ValueError, ServiceError)):
        library.install_plugin({"name": "no signature"})


def test_a_profile_is_created_from_the_open_analysis(service, tmp_path):
    library, identifier = service
    library.plugins_root = tmp_path / "plugins-created"
    created = library.create_profile(identifier, 0, "This case's columns")
    assert created["fields"]["columns"] >= 4
    assert created["fields"]["signature"] == 3
    assert any(item["name"] == "This case's columns" for item in library.plugins()["plugins"])
    with pytest.raises(ServiceError):
        library.create_profile(identifier, 0, "   ")


def test_an_alert_points_to_its_source_event(service, tmp_path):
    """The desktop opens the EVTX event an alert came from; the Host says where it is."""
    library, identifier = service
    events = tmp_path / "System.csv"
    with events.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["TimeCreated", "EventRecordId", "Computer", "EventId"])
        writer.writerows(
            [
                ["2026-11-02T10:00:00Z", "4624", "PC-1", "7045"],
                ["2026-11-02T10:00:01Z", "4625", "PC-1", "7045"],
            ]
        )
    library.import_source(identifier, events)
    source_index = len(library.case(identifier)["analyses"]) - 1

    alerts = tmp_path / "alerts.csv"
    with alerts.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp", "RuleTitle", "Level", "RecordID", "Fireblade_EVTX_Source"])
        writer.writerow(["2026-11-02T10:00:00Z", "Suspicious Service", "high", "4624", str(events)])
    library.import_source(identifier, alerts)
    alert_index = len(library.case(identifier)["analyses"]) - 1

    row_id = library.rows(identifier, alert_index, limit=1)["rows"][0][0]
    payload = library.alert_source_event(identifier, alert_index, row_id)
    assert payload["analysis"] == source_index
    assert payload["column"] == "EventRecordId"
    assert payload["value"] == "4624"
    assert payload["matches"] == 1

    # A row that is not an alert is refused, with a readable reason.
    plain = library.rows(identifier, 0, limit=1)["rows"][0][0]
    with pytest.raises(ServiceError):
        library.alert_source_event(identifier, 0, plain)
    with pytest.raises(ServiceError):
        library.alert_context(identifier, 0, plain)


def test_the_context_of_an_alert_needs_an_alert(service):
    library, identifier = service
    plain = library.rows(identifier, 0, limit=1)["rows"][0][0]
    with pytest.raises(ServiceError) as caught:
        library.alert_context(identifier, 0, plain, minutes=5)
    assert "EVTX" in str(caught.value) or "alert" in str(caught.value).lower()


def test_the_timeline_reads_a_date_the_way_the_analyst_chooses(service):
    """The desktop offers three readings per analysis; so does the Host."""
    library, identifier = service
    auto = library.timeline(identifier)
    assert auto["sources"][0]["dated"] == 3
    assert auto["sources"][0]["headers"][0] == "Timestamp"
    assert auto["sources"][0]["chosen"] == "auto"

    none = library.timeline(identifier, dates={"0": "none"})
    assert none["sources"][0]["dated"] == 0
    assert none["sources"][0]["undated"] == 3

    named = library.timeline(identifier, dates={"0": "Timestamp"})
    assert named["sources"][0]["dated"] == 3
    assert named["sources"][0]["chosen"] == "Timestamp"

    with pytest.raises(ServiceError):
        library.timeline(identifier, dates={"0": "NotAColumn"})
    with pytest.raises(ServiceError):
        library.timeline(identifier, dates={"9": "none"})


def test_the_timeline_can_read_two_columns_as_one_date(service, tmp_path):
    """IIS and W3C exports keep the date and the time apart; the desktop joins them."""
    library, identifier = service
    source = tmp_path / "iis.csv"
    with source.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["timestamp", "date", "time", "User", "SourceIP"])
        writer.writerows(
            [
                ["2026-11-02T00:00:00Z", "2026-11-02", "10:00:01", "alice", "192.0.2.10"],
                ["2026-11-02T00:00:00Z", "2026-11-02", "10:00:02", "bob", "192.0.2.20"],
            ]
        )
    library.import_source(identifier, source)
    index = len(library.case(identifier)["analyses"]) - 1

    guessed = library.timeline(identifier)
    entry = next(item for item in guessed["sources"] if item["id"] == index)
    assert entry["column_name"] == "timestamp"
    assert entry["split"] is True, "the two columns are there, the option must be offered"

    joined = library.timeline(identifier, dates={str(index): "split"})
    entry = next(item for item in joined["sources"] if item["id"] == index)
    assert entry["column_name"] == "date + time"
    assert entry["combined"] is True
    assert entry["dated"] == 2


def test_a_free_node_joins_the_graph_and_stays_with_the_case(service):
    library, identifier = service
    assert library.graph(identifier)["empty"] is True  # nothing to draw yet, and it says so
    node = library.add_graph_node(identifier, "SRV-EXCHANGE", tags="host, pivot")
    assert node["label"] == "SRV-EXCHANGE"
    assert node["tags"] == ["host", "pivot"]
    assert node["id"].startswith("custom-")
    graph = library.graph(identifier)
    assert any(item["label"] == "SRV-EXCHANGE" for item in graph["nodes"])
    with pytest.raises(ServiceError):
        library.add_graph_node(identifier, "   ")


def test_tagged_graph_pages_and_filters_only_observation_rows(case_with_analysis, monkeypatch):
    from fastapi.testclient import TestClient

    from fireblade.web import tracking
    from fireblade.web.server import create_app

    monkeypatch.setattr(tracking, "TAGGED_GRAPH_PAGE_SIZE", 2)
    root, identifier = case_with_analysis
    with TestClient(create_app(root)) as client:
        base = f"/api/cases/{identifier}"
        assert client.post(f"{base}/graph/nodes", json={"label": "Analyst-added"}).is_success

        def tag(row, time, machine, tags):
            response = client.post(
                f"{base}/tracking/events",
                json={
                    "analysis": 0,
                    "row": row,
                    "time": f"2026-11-30T09:{time}Z",
                    "machine": machine,
                    "tags": tags,
                },
            )
            assert response.is_success, response.text
            return response.json()["id"]

        first = tag(1, "00:00", "LAB-01", ["Triage"])
        second = tag(2, "10:00", "lab-01", ["triage", "Review"])
        third = tag(3, "40:00.000000001", "LAB-01", ["Review"])
        url = f"{base}/tracking/graph"
        response = client.get(url)
        assert response.is_success, response.text
        page = response.json()
        assert page["total"] == 3
        assert page["tags"] == ["Review", "Triage"]
        assert [node["id"] for node in page["nodes"]] == [first, second]
        assert [(edge["source"], edge["target"]) for edge in page["edges"]] == [(first, second)]
        tail = client.get(url, params={"offset": 2}).json()
        assert [node["id"] for node in tail["nodes"]] == [third]
        assert not tail["edges"]
        filtered = client.get(url, params={"tag": "review"}).json()
        assert [node["id"] for node in filtered["nodes"]] == [second, third]
        assert not filtered["edges"]


def test_tagged_graph_opens_the_source_after_a_portable_round_trip(case_with_analysis):
    from fastapi.testclient import TestClient

    from fireblade.core import case_workspace as ws
    from fireblade.web.server import create_app

    root, identifier = case_with_analysis
    with TestClient(create_app(root)) as client:
        base = f"/api/cases/{identifier}"
        result = client.post(
            f"{base}/tracking/events", json={"analysis": 0, "row": 2, "tags": ["Review"]}
        )
        assert result.is_success, result.text
        original = result.json()
        assert client.post(f"{base}/package").is_success
        archive = client.get(f"{base}/package/download").content
        imported = client.post(
            "/api/cases/import-package", files={"file": ("copy.fireblade", archive)}
        )
        assert imported.is_success, imported.text
        copied = imported.json()["id"]
        copied_base = f"/api/cases/{copied}"
        folder = InvestigationLibrary(root).folder(copied)
        assert ws.load(folder)["evidence_events"][0]["origin"]["record"].startswith("analyses/")

        def restore_legacy_record(workspace):
            origin = workspace["evidence_events"][0]["origin"]
            origin["record"] = original["origin"]["record"]
            origin.pop("record_resolution")

        ws.mutate(folder, restore_legacy_record)
        legacy_path = folder / original["origin"]["record"]
        legacy_path.touch()
        graph = client.get(f"{copied_base}/tracking/graph").json()
        [node] = graph["nodes"]
        [unresolved] = node["evidence"]["records"]
        assert unresolved["unresolved"] and unresolved["record"] == ""
        legacy_path.unlink()

        graph = client.get(f"{copied_base}/tracking/graph").json()
        [node] = graph["nodes"]
        [origin] = node["evidence"]["records"]
        row = client.get(
            f"{copied_base}/marked-row", params={"record": origin["record"], "line": origin["line"]}
        )
        assert row.json() == {"analysis": 0, "row": 2}
        reopened = client.get(f"{copied_base}/tracking/row", params={"analysis": 0, "row": 2})
        assert reopened.json()["event"]["id"] == original["id"]
        retagged = client.post(
            f"{copied_base}/tracking/events", json={"analysis": 0, "row": 2, "tags": ["Follow-up"]}
        )
        assert retagged.json()["id"] == original["id"]
        [saved] = ws.load(folder)["evidence_events"]
        assert saved["tags"] == ["Follow-up"]
        assert saved["origin"]["record"] == origin["record"]
        assert client.post(f"{copied_base}/package").is_success
        archive = client.get(f"{copied_base}/package/download").content
        recopied = client.post(
            "/api/cases/import-package", files={"file": ("second-copy.fireblade", archive)}
        )
        assert recopied.is_success, recopied.text
        second_copy_base = f"/api/cases/{recopied.json()['id']}"
        graph = client.get(f"{second_copy_base}/tracking/graph").json()
        [node] = graph["nodes"]
        assert node["id"] == original["id"]
        [record] = node["evidence"]["records"]
        params = {"record": record["record"], "line": record["line"]}
        assert client.get(f"{second_copy_base}/marked-row", params=params).json() == {
            "analysis": 0,
            "row": 2,
        }


def test_a_machine_is_declared_and_reaches_the_graph(service):
    """The desktop's "Machine ou compte" dialog, and what the graph reads."""
    library, identifier = service
    machine = library.add_entity(
        identifier,
        {
            "kind": "machine",
            "label": "SRV-DC01",
            "hostname": "srv-dc01",
            "ip": "10.0.0.5",
            "os": "Windows Server 2022",
        },
    )
    assert machine["kind"] == "machine"
    assert machine["hostname"] == "srv-dc01"
    account = library.add_entity(identifier, {"kind": "account", "label": "admin.svc"})
    assert account["kind"] == "account"
    workspace = library.workspace(identifier)
    assert {item["label"] for item in workspace["entities"]} == {"SRV-DC01", "admin.svc"}
    graph = library.graph(identifier)
    assert any(item["label"] == "SRV-DC01" for item in graph["nodes"])
    with pytest.raises(ServiceError):
        library.add_entity(identifier, {"kind": "machine", "label": "  "})
    with pytest.raises(ServiceError):
        library.add_entity(identifier, {"kind": "nonsense", "label": "x"})


def test_indicators_are_tracked_and_removed(service):
    """A tracked list, not only a pasted scan: the case remembers it."""
    library, identifier = service
    single = library.add_indicator(identifier, "192.0.2.66", label="C2 candidate")
    assert single["added"] == 1
    batch = library.add_indicator(identifier, "192.0.2.66\nevil.example.com\nnot-an-ioc!!")
    assert batch["added"] == 1 or batch["skipped"] >= 1
    tracked = library.workspace(identifier)["iocs"]
    assert any(item["value"] == "192.0.2.66" for item in tracked)
    assert any(item["value"] == "evil.example.com" for item in tracked)
    identity = next(item["id"] for item in tracked if item["value"] == "192.0.2.66")
    library.remove_indicator(identifier, identity)
    assert all(item["value"] != "192.0.2.66" for item in library.workspace(identifier)["iocs"])
    with pytest.raises(ServiceError):
        library.add_indicator(identifier, "   ")
    with pytest.raises((ValueError, ServiceError)):
        library.remove_indicator(identifier, "not-an-id")


RULE_TEXT = """title: Suspicious Service Path
id: 11111111-2222-3333-4444-555555555555
author: Test analyst
date: 2026-06-01
status: test
level: high
logsource:
    product: windows
    service: system
detection:
    selection:
        EventID: 7045
    condition: selection
"""


def _fake_pack(tmp_path):
    pack = tmp_path / "tools"
    rules = pack / "Hayabusa" / "rules" / "hayabusa" / "builtin"
    rules.mkdir(parents=True)
    (rules / "susp.yml").write_text(RULE_TEXT, encoding="utf-8")
    return pack


def test_detection_rules_are_listed_edited_and_toggled(service, tmp_path):
    """The desktop's "Règles de détection" dialog, over HTTP."""
    library, _identifier = service
    library.tools_root = _fake_pack(tmp_path)
    library.plugins_root = tmp_path / "plugins"
    listing = library.rules_inventory()
    assert listing["count"] == 1
    rule = listing["rules"][0]
    assert rule["title"] == "Suspicious Service Path"
    assert rule["level"] == "high"
    assert rule["enabled"] is True

    text = library.rule_text("susp.yml")["text"]
    assert "EventID: 7044" not in text
    library.save_rule("susp.yml", text.replace("7045", "7044"))
    edited = library.rules_inventory()["rules"][0]
    assert edited["source"] == "user"
    assert "7044" in library.rule_text("susp.yml")["text"]

    library.set_rule_enabled("susp.yml", False)
    assert library.rules_inventory()["rules"][0]["enabled"] is False
    assert library.rules_inventory(changed_only=True)["count"] == 1

    library.reset_rule("susp.yml")
    back = library.rules_inventory()["rules"][0]
    assert back["source"] == "pack"
    assert "7045" in library.rule_text("susp.yml")["text"]

    with pytest.raises(ValueError):
        library.save_rule("susp.yml", "title: only a title\n")
    with pytest.raises(ValueError):
        library.save_rule("susp.txt", text)


def test_the_rules_need_a_tool_pack(service):
    library, _identifier = service
    library.tools_root = None
    with pytest.raises(ServiceError):
        library.rules_inventory()


def test_global_rules_reach_every_analysis_that_has_the_column(service, tmp_path):
    """The desktop's "Règles globales": one book, applied wherever the column fits."""
    library, identifier = service
    library.plugins_root = tmp_path / "plugins"
    saved = library.save_global_rules(
        [
            {
                "column": "User",
                "operator": "eq",
                "value": "alice",
                "background": "#ffe08a",
                "foreground": "#202020",
                "bold": True,
                "enabled": True,
            }
        ],
        headers=["User", "SourceIP"],
    )
    assert saved["saved"] == 1
    assert library.global_rules()["stored"] == 1
    assert library.global_rules(identifier=identifier, index=0)["applied"] == 1

    state = library.global_rules(identifier, 0)
    assert state["stored"] == 1
    assert state["enabled"] is True
    assert state["applied"] == 1
    assert state["effective"][0]["column"] == 2, state["effective"]
    assert state["rules"][0]["column_name"] == "User"

    # An analysis without that column keeps its rows uncoloured, and says why.
    other = library.save_global_rules(
        [{"column": "Domain", "operator": "contains", "value": "corp", "enabled": True}]
    )
    assert other["saved"] == 1
    state = library.global_rules(identifier, 0)
    assert state["applied"] == 0
    assert state["skipped"], "a rule whose column is absent must be reported, not silently dropped"

    library.set_global_rules_enabled(False)
    assert library.global_rules(identifier, 0)["enabled"] is False
    library.set_global_rules_enabled(True)

    data = library.global_rules_file()
    assert b"fireblade-global-rules" in data
    imported = library.import_global_rules(data)
    assert imported["imported"] == 1
    with pytest.raises(ValueError):
        library.import_global_rules(b'{"format": "something else"}')


def test_the_coverage_check_reads_the_case_and_keeps_its_report(service):
    """The desktop's "Vérification des imports et diagnostics", over HTTP."""
    library, identifier = service
    result = library.coverage(identifier, expected="observed")
    report = result["report"]
    assert report["format"] == "fireblade-coverage"
    assert report["expected_profile"] == "observed"
    assert result["analyses"] == 1
    assert result["counts"].get("error", 0) == 0 or report["findings"]
    # every finding says what it costs and what to do about it
    for finding in report["findings"]:
        assert finding["stage"] and finding["severity"] in ("info", "warning", "error")
        assert finding["reason"]
        assert finding["action"] or finding["code"] == "operation"
    named = [item for item in report["findings"] if item.get("label")]
    assert named, "a finding names its analysis as the screen does, not by the file holding it"
    kept = library.coverage_report(identifier)
    assert kept["report"]["created"] == report["created"]
    data = library.coverage_export(identifier)
    assert b"fireblade-coverage" in data
    flat = library.coverage_export(identifier, as_csv=True)
    assert b"Severity" in flat
    with pytest.raises(ServiceError):
        library.coverage(identifier, expected="nonsense")


def test_coverage_checks_the_expected_readers_against_the_collection(
    service, tmp_path, monkeypatch
):
    library, identifier = service
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    source = evidence / "System.evtx"
    source.write_bytes(b"ElfFile\0" + b"\0" * 48)
    (evidence / "not-selected.txt").write_text("Outside the selected single-file scope.")
    pack = tmp_path / "pack"
    evtx = pack / "EvtxECmd"
    evtx.mkdir(parents=True)
    (evtx / "EvtxECmd.dll").touch()
    dotnet = pack / "dotnet"
    dotnet.mkdir()
    for binary in ("dotnet", "dotnet.exe"):
        (dotnet / binary).touch()

    def parse_evtx(command, cwd, log, timeout=3600):
        target = Path(command[command.index("--csv") + 1]) / "events.csv"
        target.write_text("EventID,Computer,RecordID\n4624,PC01,12\n")

    monkeypatch.setattr("fireblade.core.collection.execute", parse_evtx)
    result = library.import_source(identifier, source, tools_root=pack)
    assert result["status"] == "complete"
    files = library.collection_files(identifier)["files"]
    assert [(item["name"], item["tools"], item["status"]) for item in files] == [
        ("System.evtx", ["EvtxECmd"], "complete")
    ]

    report = library.coverage(identifier, expected_tools=["EvtxECmd", "RECmd"])["report"]
    assert [item["path"] for item in report["findings"] if item["code"] == "missing_family"] == [
        "RECmd"
    ]
    assert all(
        item["code"] not in ("no_inventory", "uninventoried_file") for item in report["findings"]
    )


def test_the_timeline_exports_a_verified_file(service):
    """The desktop's "Exporter la chronologie": rows written and counted."""
    library, identifier = service
    payload = library.timeline(identifier)
    assert payload["extent"]["rows"] == 3
    data, receipt = library.timeline_export(identifier)
    assert data.startswith(b"\xef\xbb\xbf"), "the desktop writes a BOM for Excel"
    text = data.decode("utf-8-sig")
    assert text.splitlines()[0].startswith("Date_UTC")
    assert len(text.strip().splitlines()) == 4, "three rows and the header"
    assert receipt["written"] == receipt["expected"] == 3
    assert receipt["sha256"] == hashlib.sha256(data).hexdigest()


def test_rows_without_a_date_join_the_timeline_on_request(tmp_path):
    """A row the sender never dated is shown when the analyst asks for it."""
    root = tmp_path / "cases"
    root.mkdir()
    book = InvestigationLibrary(root)
    data = book.create("Undated case", "One row without a date", "windows")
    identifier = data["id"]
    folder = book.folder(identifier)
    analysis = folder / "analysis-1.duckdb"
    source = tmp_path / "undated.csv"
    with source.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp", "Artifact", "User", "SourceIP"])
        writer.writerow(["2026-11-02T10:00:00Z", "EVTX", "alice", "192.0.2.10"])
        writer.writerow(["", "Prefetch", "bob", "192.0.2.20"])
    case = Case(analysis)
    try:
        case.import_csv(source)
        info = dict(case.info)
    finally:
        case.close()
    snapshot = AnalysisSnapshot(path=str(analysis), source_info=info, view=View(), header_state=b"")
    book.save(identifier, [snapshot], 0, [], None, data["revision"])
    library = Library(root)
    instant = int(datetime(2026, 11, 2, 10, 0, tzinfo=UTC).timestamp() * 1_000_000_000)
    try:
        whole = library.timeline(identifier)
        assert whole["extent"]["rows"] == 2, "no window: every row is there"
        assert whole["extent"]["dated"] == 1
        # A window keeps the dated rows; the undated one joins only when asked.
        windowed = library.timeline(identifier, start=instant, end=instant)
        assert windowed["extent"]["rows"] == 1
        with_undated = library.timeline(
            identifier, start=instant, end=instant, include_undated=True
        )
        assert with_undated["extent"]["rows"] == 2
        assert with_undated["count"] == 2
        data_bytes, receipt = library.timeline_export(
            identifier, start=instant, end=instant, include_undated=True
        )
        assert receipt["written"] == 2
        assert "Assumed_UTC_zone" in data_bytes.decode("utf-8-sig").splitlines()[0]
    finally:
        library.close()


def test_an_indicator_hunt_covers_every_analysis_and_respects_the_filters(tmp_path):
    """The desktop's IOC tab: one list, the whole case, each view's own filters."""
    from fireblade.core.models import Filter

    root = tmp_path / "cases"
    root.mkdir()
    book = InvestigationLibrary(root)
    data = book.create("Hunt case", "Indicators across two analyses", "windows")
    identifier = data["id"]
    folder = book.folder(identifier)
    documents = []
    rows = [
        ["2026-11-02T10:00:00Z", "EVTX", "alice", "192.0.2.10"],
        ["2026-11-02T10:01:00Z", "Prefetch", "bob", "host.evil.example.com"],
        ["2026-11-02T10:02:00Z", "EVTX", "carol", "plain.example.com"],
    ]
    for number, keep in ((1, None), (2, "EVTX")):
        analysis = folder / f"analysis-{number}.duckdb"
        source = tmp_path / f"rows-{number}.csv"
        with source.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["Timestamp", "Artifact", "User", "SourceIP"])
            writer.writerows(rows)
        case = Case(analysis)
        try:
            case.import_csv(source)
            info = dict(case.info)
        finally:
            case.close()
        view = View(filters=[Filter(1, "eq", keep)]) if keep else View()
        documents.append(
            AnalysisSnapshot(path=str(analysis), source_info=info, view=view, header_state=b"")
        )
    book.save(identifier, documents, 0, [], None, data["revision"])
    library = Library(root)
    try:
        single = library.ioc_scan(identifier, 0, "192.0.2.10")
        assert single["indicators"] == 1
        assert len(single["hits"]) == 1, "the address is in one row of the first analysis"

        whole = library.ioc_scan(identifier, 0, "192.0.2.10", all_analyses=True)
        assert {item["analysis"] for item in whole["hits"]} == {0, 1}
        assert whole["scanned"] == 6, "every row of both analyses is read"

        filtered = library.ioc_scan(
            identifier, 0, "192.0.2.10", all_analyses=True, respect_filters=True
        )
        assert filtered["scanned"] == 5, "the EVTX filter holds one of the six rows back"

        with_sub = library.ioc_scan(identifier, 0, "evil.example.com", include_subdomains=True)
        without_sub = library.ioc_scan(identifier, 0, "evil.example.com", include_subdomains=False)
        assert len(with_sub["hits"]) == 1, "host.evil.example.com is found under the domain"
        assert not without_sub["hits"], "without sub-domains the same value is not a match"
    finally:
        library.close()


def test_group_summaries_and_the_order_of_the_groups(service):
    """The desktop's "Résumés et tri des groupes": aggregates, and how groups rank."""
    library, identifier = service
    plain = library.rows(identifier, 0, groups=[1], limit=10)
    assert plain["grouped"] is True
    assert plain["rows"] and len(plain["rows"][0]) == 2, "a group row is a value and a count"

    with_summary = library.rows(
        identifier, 0, groups=[1], limit=10, summaries=[(2, "distinct", "text")]
    )
    assert with_summary["summaries"][0]["operation"] == "distinct"
    assert with_summary["summaries"][0]["name"] == "User"
    assert len(with_summary["rows"][0]) == 3, "the summary rides beside the count"

    by_value = library.rows(
        identifier, 0, groups=[1], limit=10, order="value", order_descending=False
    )
    values = [str(row[0]) for row in by_value["rows"]]
    assert values == sorted(values), "groups sorted by their value, ascending"

    by_count = library.rows(
        identifier, 0, groups=[1], limit=10, order="count", order_descending=True
    )
    counts = [row[1] for row in by_count["rows"]]
    assert counts == sorted(counts, reverse=True)

    with pytest.raises(ServiceError):
        library.rows(identifier, 0, groups=[1], summaries=[(2, "sum", "text")])
    with pytest.raises(ServiceError):
        library.rows(identifier, 0, groups=[1], order="summary")


def test_the_named_date_windows_come_from_the_core(service):
    library, _identifier = service
    names = [item["name"] for item in library.date_ranges()["ranges"]]
    for expected in ("Today", "Yesterday", "ThisWeek", "LastWeek", "Earlier"):
        assert expected in names


def test_an_import_runs_in_the_background_and_can_be_followed(service, tmp_path):
    """A collection takes minutes: it runs in a job, not inside the request."""
    import time

    library, identifier = service
    source = tmp_path / "extra.csv"
    _write_csv(source)
    started = library.start_import_job(identifier, source)
    assert started["status"] == "running"
    state = None
    for _ in range(300):
        state = library.import_job(started["job"])
        if state["status"] not in ("running", "cancelling"):
            break
        time.sleep(0.1)
    assert state is not None and state["status"] == "complete", state
    assert state["result"]["analyses"] >= 1
    assert state["log"], "the job keeps the lines the collection reported"
    # A finished job cannot be cancelled twice, and says so instead of lying.
    again = library.cancel_import_job(started["job"])
    assert again["cancelled"] is False
    with pytest.raises(ServiceError):
        library.import_job("not-a-job")


def test_a_stopped_import_ends_as_stopped_and_never_as_complete(service, tmp_path):
    """Stop is a request the job honours whenever it comes, even before the first file is read."""
    import time

    library, identifier = service
    folder = tmp_path / "many"
    folder.mkdir()
    rows = "".join(f"2026-11-01T10:{n:02d}:00Z,PC{n}\n" for n in range(40))
    for number in range(500):
        (folder / f"f{number:03d}.csv").write_text("Time,Host\n" + rows)
    started = library.start_import_job(identifier, folder)
    assert library.cancel_import_job(started["job"])["cancelled"] is True
    state = None
    for _ in range(600):
        state = library.import_job(started["job"])
        if state["status"] not in ("running", "cancelling"):
            break
        time.sleep(0.1)
    assert state is not None and state["status"] == "cancelled", state
    assert state["message"].startswith("Import stopped"), state["message"]
    result = state.get("result") or {}
    assert result.get("status", "cancelled") == "cancelled"
    kept = result.get("analyses", 0)
    assert kept < 500, "a stop at once must not have read the whole folder"
    # what was written stays in the case: it opens and lists exactly those analyses
    assert len(library.case(identifier)["analyses"]) >= kept


def test_catscale_job_reports_an_unread_nested_archive(service, tmp_path):
    import io
    import tarfile
    import time

    library, identifier = service
    source = tmp_path / "catscale_partial.tar.gz"
    with tarfile.open(source, "w:gz") as archive:
        for name, content in (
            ("Logs/auth.log", b"Nov  2 10:00:00 node sshd[614]: Imported event\n"),
            ("Logs/old/archive.tar.gz", b"broken compressed data"),
        ):
            entry = tarfile.TarInfo(f"catscale_out/{name}")
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    job = library.start_import_job(identifier, source)["job"]
    for _ in range(300):
        state = library.import_job(job)
        if state["status"] not in ("running", "cancelling"):
            break
        time.sleep(0.1)

    assert state["status"] == "complete_with_warnings", state
    assert state["result"]["analyses"] == 1
    assert state["result"]["incomplete_members"] == 1
    assert "1 archive member(s) could not be read" in state["message"]
    row = library.collection_files(identifier)["files"][-1]
    assert row["status"] == "attention"
    assert "Logs/old/archive.tar.gz" in row["reason"]
    assert row["member_count"] == 3
    members = library.collection_members(identifier, row["collection"], row["path"], unread=True)
    assert members["total"] == 1 and members["counts"]["complete"] == 1
    assert members["members"][0]["path"].endswith("Logs/old/archive.tar.gz")
    assert members["members"][0]["reason"]
    paged = library.collection_members(
        identifier, row["collection"], row["path"], limit=1, offset=1
    )
    assert paged["total"] == 3 and len(paged["members"]) == 1
    found = library.collection_members(
        identifier, row["collection"], row["path"], search="auth.log"
    )
    assert found["total"] == 1 and found["members"][0]["rows"] == 1


def test_an_import_that_read_nothing_says_why_not_that_the_format_was_unknown(service, tmp_path):
    """A hive whose reader is absent is a file that could not be read, not an unknown format."""
    library, identifier = service
    folder = tmp_path / "hives"
    folder.mkdir()
    (folder / "UsrClass.dat").write_bytes(b"regf" + b"\x00" * 4096)
    result = library.import_source(identifier, folder, organization="artifacts")
    assert result["analyses"] == 0
    assert "could not be read" in result["message"], result["message"]
    assert "format was not recognised" not in result["message"]
    listing = library.imports(identifier)
    reasons = [
        item.get("reason", "")
        for entry in listing["collections"]
        for item in entry.get("files", [])
    ]
    assert reasons and not any(
        "Moteur" in reason or "construction" in reason for reason in reasons
    ), reasons


def test_unread_files_are_listed_with_the_readers_that_can_retry(service):
    library, identifier = service
    listing = library.unread_files(identifier)
    assert listing["count"] == 0, "the fixture case read everything it was given"
    assert set(listing["readers"]) == {"text", "html", "csv", "pdf", "sqlite"}
    with pytest.raises(ServiceError):
        library.retry_file(identifier, "import-nope", "/tmp/whatever", "text")
    with pytest.raises(ServiceError):
        library.retry_file(identifier, "import-x", "/tmp/whatever", "nonsense")


def test_a_report_can_leave_as_a_pdf(service):
    """The container has no Qt: the Host writes the PDF itself, from the same HTML."""
    library, identifier = service
    built = library.report(identifier, "A test report", "Written by the suite")
    assert built["name"].endswith(".html")
    made = library.report_pdf(identifier, built["name"])
    assert made["name"].endswith(".pdf")
    assert made["bytes"] > 800
    path = library.library.folder(identifier) / "reports" / made["name"]
    data = path.read_bytes()
    assert data.startswith(b"%PDF-1.4")
    assert data.rstrip().endswith(b"%%EOF")
    assert b"/Type /Catalog" in data and b"/Type /Pages" in data
    assert b"Kogarasu Host" in data
    # The text of the report is in the content streams, not just a header.
    assert b"test report" in data or b"A test report" in data
    with pytest.raises(ServiceError):
        library.report_pdf(identifier, "../case.json")


def test_each_report_download_keeps_its_title_audience_and_document_type(case_with_analysis):
    from io import BytesIO

    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    pypdf = pytest.importorskip("pypdf")
    root, identifier = case_with_analysis
    reports = f"/api/cases/{identifier}/reports"
    with TestClient(create_app(root)) as client:
        for route, subject in (
            ("report", "Investigation report"),
            ("client-report", "Client report"),
        ):
            title = f"Étude & scope ({subject})"
            result = client.post(f"/api/cases/{identifier}/{route}", json={"title": title})
            result.raise_for_status()
            name = result.json()["name"]
            assert client.get(f"{reports}/{name}").headers["content-type"].startswith("text/html")
            pdf = client.post(f"{reports}/{name}/pdf")
            pdf.raise_for_status()
            response = client.get(pdf.json()["url"])
            assert response.headers["content-type"] == "application/pdf"
            assert "attachment" in response.headers["content-disposition"]
            reader = pypdf.PdfReader(BytesIO(response.content))
            assert (reader.metadata.title, reader.metadata.subject) == (title, subject)
            assert title in reader.pages[0].extract_text()


def test_a_disk_is_walked_in_the_background(service, tmp_path):
    """The desktop's "Analyser un disque…": a volume walked, its artifacts read."""
    import time

    library, identifier = service
    volume = tmp_path / "volume"
    (volume / "Windows" / "System32" / "winevt" / "Logs").mkdir(parents=True)
    source = volume / "Windows" / "System32" / "winevt" / "Logs" / "System.evtx"
    _write_csv(source)  # the extension is what the walk looks at
    started = library.start_disk_job(identifier, str(volume), "mounted")
    assert started["status"] == "running"
    state = None
    for _ in range(600):
        state = library.import_job(started["job"])
        if state["status"] not in ("running", "cancelling"):
            break
        time.sleep(0.1)
    assert state is not None, "the job must answer"
    # The CSV named .evtx was acquired, but its native reader could not
    # produce an EVTX analysis. This is not an unqualified success.
    assert state["status"] == "complete_with_warnings", state
    disk = state["result"]["disk"]
    assert disk["visited"] >= 1 and disk["extracted"] == 1
    [receipt] = library.imports(identifier, reader_details=True)["collections"]
    [file] = receipt["files"]
    assert file["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert file["status"] in ("attention", "error")
    assert any(run["status"] == "error" for run in file["runs"])
    with pytest.raises(ServiceError):
        library.start_disk_job(identifier, str(volume), "nonsense")


@pytest.mark.parametrize("filename", ["source.img", "synthetic-fat.E01"])
def test_disk_job_registers_the_image_and_rejects_a_changed_registered_source(tmp_path, filename):
    import shutil
    import time

    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app
    from tests.core.test_disk import fat_image

    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Disks", "", "linux")["id"]
    source = tmp_path / filename
    if source.suffix == ".E01":
        shutil.copyfile(Path(__file__).resolve().parents[1] / "data/ewf" / filename, source)
    else:
        fat_image(source)
    original = hashlib.sha256(source.read_bytes()).digest()
    with TestClient(create_app(root)) as client:
        base = f"/api/cases/{case}"
        start = client.post(base + "/disk-jobs", json={"source": str(source), "kind": "image"})
        assert start.status_code == 200, start.text
        job = start.json()["job"]
        for _ in range(250):
            status = client.get(f"/api/import-jobs/{job}").json()
            if status["status"] not in ("running", "cancelling"):
                break
            time.sleep(0.02)
        assert status["status"] == "complete", status
        images = client.get(base + "/disk-images").json()["images"]
        assert len(images) == 1
        assert status["result"]["image"] == images[0]
        assert status["result"]["analyses_added"] == 1
        assert hashlib.sha256(source.read_bytes()).digest() == original
        with source.open("ab") as stream:
            stream.write(b"changed")
        refused = client.post(
            base + "/disk-jobs", json={"kind": "image", "image_id": images[0]["id"]}
        )
        assert refused.status_code == 400
        assert "changed" in refused.json()["detail"]


def test_coverage_uses_the_inventory_of_a_completed_disk_import(service, tmp_path):
    import time

    library, identifier = service
    volume = tmp_path / "volume"
    log = volume / "var" / "log" / "auth.log"
    log.parent.mkdir(parents=True)
    log.write_text("2026-11-03T12:00:00Z host sshd[42]: Accepted publickey for alice\n")
    job = library.start_disk_job(identifier, str(volume), "mounted")["job"]
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        state = library.import_job(job)
        if state["status"] not in ("running", "cancelling"):
            break
        time.sleep(0.1)
    assert state["status"] == "complete", state
    assert state["result"]["analyses_added"] == 1

    report = library.coverage(identifier, expected="linux_logs", verify_hashes=True)["report"]
    assert "LinuxLogs" in report["observed_readers"]
    assert not {"missing_family", "no_inventory"}.intersection(
        finding["code"] for finding in report["findings"]
    )


def test_a_colour_rule_can_carry_a_statistic(service):
    """The desktop's "Valeurs les plus élevées", "Doublons", "Au-dessus de la moyenne"."""
    library, identifier = service
    library.save_rules(
        identifier,
        0,
        [
            {
                "column": 1,
                "operator": "contains",
                "value": "",
                "statistic": "top",
                "stat_rank": "2",
                "background": "#ffe08a",
            },
            {
                "column": 1,
                "operator": "contains",
                "value": "",
                "statistic": "duplicate",
                "background": "#d9f2c4",
            },
        ],
    )
    rules = library.rules(identifier, 0)["rules"]
    assert len(rules) == 2
    top = rules[0]
    assert top["statistic"] == "top"
    assert top["resolved"]["values"], "a resolved statistic names its values"
    assert len(top["resolved"]["values"]) <= 2
    duplicates = rules[1]
    assert duplicates["resolved"]["values"], "Artifact repeats, so a duplicate rule names it"
    with pytest.raises(ServiceError):
        library.save_rules(
            identifier,
            0,
            [{"column": 1, "operator": "contains", "value": "", "statistic": "nonsense"}],
        )


def test_a_rule_can_select_the_values_above_the_average(tmp_path):
    """A numeric column, an average, and the rows above it."""
    root = tmp_path / "cases"
    root.mkdir()
    book = InvestigationLibrary(root)
    data = book.create("Averages", "Numeric column", "windows")
    identifier = data["id"]
    folder = book.folder(identifier)
    analysis = folder / "analysis-1.duckdb"
    source = tmp_path / "numbers.csv"
    with source.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp", "Artifact", "Bytes"])
        writer.writerow(["2026-11-02T10:00:00Z", "EVTX", "100"])
        writer.writerow(["2026-11-02T10:01:00Z", "EVTX", "200"])
        writer.writerow(["2026-11-02T10:02:00Z", "Prefetch", "900"])
    case = Case(analysis)
    try:
        case.import_csv(source)
        info = dict(case.info)
    finally:
        case.close()
    snapshot = AnalysisSnapshot(path=str(analysis), source_info=info, view=View(), header_state=b"")
    book.save(identifier, [snapshot], 0, [], None, data["revision"])
    library = Library(root)
    try:
        library.save_rules(
            identifier,
            0,
            [
                {
                    "column": 2,
                    "operator": "contains",
                    "value": "",
                    "statistic": "above_avg",
                    "value_column": 2,
                    "background": "#cfe3ff",
                }
            ],
        )
        rule = library.rules(identifier, 0)["rules"][0]
        assert rule["resolved"]["compare"] == "ge"
        assert rule["resolved"]["threshold"] == pytest.approx(400.0)
        assert rule["resolved"]["strict"] is True
    finally:
        library.close()


def test_the_recognised_profile_can_be_applied_to_an_analysis(service):
    """The desktop's "Appliquer le profil détecté": dates, booleans, sort, colours."""
    library, identifier = service
    found = library.profiles_for(identifier, 0)
    assert found["headers"] == 4
    if found["matched"]:
        applied = library.apply_profile(identifier, 0)
        assert applied["profile"]
        state = library.profiles_for(identifier, 0)
        assert state["timestamps"] == found["timestamps"]
        assert state["booleans"] == found["booleans"]
    else:
        with pytest.raises(ServiceError):
            library.apply_profile(identifier, 0)


def test_a_timeline_entry_opens_its_source_row(service):
    library, identifier = service
    payload = library.timeline(identifier)
    source, row_id = payload["rows"][0][0], payload["rows"][0][1]
    row = library.timeline_source_row(identifier, source, row_id)
    assert row["analysis"] == source
    assert len(row["columns"]) == len(row["values"]) == 4
    assert row["values"][1] in ("EVTX", "Prefetch")
    with pytest.raises(ServiceError):
        library.timeline_source_row(identifier, source, 999999)


def test_the_timeline_can_read_each_analysis_through_its_filters(service):
    library, identifier = service
    whole = library.timeline(identifier)
    filtered = library.timeline(identifier, respect_filters=True)
    assert filtered["extent"]["rows"] <= whole["extent"]["rows"]
    assert filtered["count"] >= 0


def test_the_client_report_is_the_one_the_client_receives(service):
    """The client receives reviewed indicators while inventory-only assets stay in the case."""
    library, identifier = service
    library.add_entity(identifier, {"kind": "machine", "label": "SRV-DC01"})
    library.add_indicator(identifier, "192.0.2.66", label="Reviewed address", status="confirmed")
    made = library.client_report(
        identifier, title="Rapport client de test", analyst="Training Analyst"
    )
    assert made["name"].startswith("client-") and made["name"].endswith(".html")
    assert made["actions"] == 0 and made["indicators"] >= 1
    path = library.library.folder(identifier) / "reports" / made["name"]
    text = path.read_text(encoding="utf-8")
    assert "CONFIDENTIAL" in text and "CONFIDENTIEL" not in text
    assert "Rapport client de test" in text
    assert "SRV-DC01" not in text
    assert "192.0.2.66" in text
    assert "Training Analyst" in text
    # the PDF flavour comes from the same HTML
    made_pdf = library.client_report(identifier, title="Rapport client PDF", pdf=True)
    assert made_pdf["name"].endswith(".pdf")
    data = (library.library.folder(identifier) / "reports" / made_pdf["name"]).read_bytes()
    assert data.startswith(b"%PDF-1.4")


def test_the_findings_of_a_detection_are_grouped_for_the_report(tmp_path):
    """group_alerts over an analysis that carries the Hayabusa columns."""
    root = tmp_path / "cases"
    root.mkdir()
    book = InvestigationLibrary(root)
    data = book.create("Findings", "Hayabusa columns", "windows")
    identifier = data["id"]
    folder = book.folder(identifier)
    analysis = folder / "analysis-1.duckdb"
    source = tmp_path / "alerts.csv"
    with source.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp", "RuleTitle", "Computer", "Level", "Channel", "EventID"])
        writer.writerow(
            ["2026-11-02T10:00:00Z", "Suspicious Service Path", "SRV", "high", "System", "7045"]
        )
        writer.writerow(
            ["2026-11-02T10:05:00Z", "Suspicious Service Path", "SRV", "high", "System", "7045"]
        )
    case = Case(analysis)
    try:
        case.import_csv(source)
        info = dict(case.info)
    finally:
        case.close()
    source_info = dict(info, path=str(source))
    snapshot = AnalysisSnapshot(
        path=str(analysis), source_info=source_info, view=View(), header_state=b""
    )
    book.save(identifier, [snapshot], 0, [], None, data["revision"])
    library = Library(root)
    try:
        groups, incidents = library.findings(identifier)
        assert groups, "two alerts under the same rule are one group"
        assert getattr(groups[0], "count", 0) >= 1
    finally:
        library.close()


def test_the_findings_route_shapes_the_groups(tmp_path):
    """A group carries what the maps need: a start, a level, a count, a host."""
    root = tmp_path / "cases"
    root.mkdir()
    book = InvestigationLibrary(root)
    data = book.create("Groups", "Findings for the maps", "windows")
    identifier = data["id"]
    folder = book.folder(identifier)
    analysis = folder / "analysis-1.duckdb"
    source = tmp_path / "alertes hayabusa.csv"
    with source.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp", "RuleTitle", "Computer", "Level", "Channel", "EventID"])
        # A minute apart: one burst. An hour apart would be three groups, by design.
        for minute in (0, 1, 2):
            writer.writerow(
                [
                    f"2026-11-02T10:0{minute}:00Z",
                    "Suspicious Service Path",
                    "SRV",
                    "high",
                    "System",
                    "7045",
                ]
            )
    case = Case(analysis)
    try:
        case.import_csv(source)
        info = dict(case.info)
    finally:
        case.close()
    snapshot = AnalysisSnapshot(
        path=str(analysis), source_info=dict(info, path=str(source)), view=View(), header_state=b""
    )
    book.save(identifier, [snapshot], 0, [], None, data["revision"])
    library = Library(root)
    try:
        payload = library.findings_view(identifier)
        assert payload["count"] == 1, "three alerts of one rule on one host are one group"
        group = payload["groups"][0]
        assert group["start"] and group["level"] == "high" and group["count"] == 3
        assert group["host"] == "SRV"
        assert payload["incidents"], "the incident window is reported too"
    finally:
        library.close()


def test_a_rule_can_paint_a_scale(tmp_path):
    """The visual fields survive the round trip, and the bounds come back resolved."""
    root = tmp_path / "cases"
    root.mkdir()
    book = InvestigationLibrary(root)
    data = book.create("Visual", "Rules that paint", "windows")
    identifier = data["id"]
    folder = book.folder(identifier)
    analysis = folder / "analysis-1.duckdb"
    source = tmp_path / "numbers.csv"
    with source.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Host", "Count"])
        for value in (5, 10, 20):
            writer.writerow(["SRV", value])
    case = Case(analysis)
    try:
        case.import_csv(source)
        info = dict(case.info)
    finally:
        case.close()
    snapshot = AnalysisSnapshot(
        path=str(analysis), source_info=dict(info, path=str(source)), view=View(), header_state=b""
    )
    book.save(identifier, [snapshot], 0, [], None, data["revision"])
    library = Library(root)
    try:
        rules = [
            {
                "column": 1,
                "operator": "not_empty",
                "value": "",
                "background": "#ffffff",
                "foreground": "#006000",
                "visual": "bar",
                "bound_mode": "auto",
                "target": 1,
            }
        ]
        library.save_rules(identifier, 0, rules)
        kept = library.rules(identifier, 0)["rules"][0]
        assert kept["visual"] == "bar"
        # "automatic" is resolved against the data: 5..20, not 0..100.
        assert float(kept["minimum"]) == 5 and float(kept["maximum"]) == 20
        # A three-colour scale: "50 %" becomes the middle value of the span.
        scale = [
            {
                "column": 1,
                "operator": "not_empty",
                "value": "",
                "background": "#ffffff",
                "foreground": "#006000",
                "visual": "scale3",
                "bound_mode": "auto",
                "middle_mode": "percent",
                "middle_value": "50",
                "middle_color": "#ffffbf",
                "target": 1,
            }
        ]
        library.save_rules(identifier, 0, scale)
        kept_scale = library.rules(identifier, 0)["rules"][0]
        assert kept_scale["visual"] == "scale3"
        assert 12.0 <= float(kept_scale["middle_value"]) <= 13.0, kept_scale["middle_value"]
        bad = dict(rules[0], visual="sparkline")
        with pytest.raises(ServiceError):
            library.save_rules(identifier, 0, [bad])
    finally:
        library.close()


def test_a_workbook_offers_its_sheets(tmp_path):
    """An XLSX is a table, not an artefact: the sheet is chosen, then read."""
    from openpyxl import Workbook

    root = tmp_path / "cases"
    root.mkdir()
    book = InvestigationLibrary(root)
    data = book.create("Workbook", "Two sheets", "windows")
    identifier = data["id"]
    workbook = tmp_path / "inventory.xlsx"
    sheets = Workbook()
    first = sheets.active
    first.title = "Machines"
    first.append(["Host", "Score"])
    first.append(["WS-001", 7])
    second = sheets.create_sheet("Accounts")
    second.append(["Account", "Rights"])
    second.append(["admin.svc", "domain admin"])
    sheets.save(workbook)
    workbook_hash = hashlib.sha256(workbook.read_bytes()).hexdigest()
    library = Library(root)
    try:
        names = library.excel_sheets(workbook)["sheets"]
        assert names == ["Machines", "Accounts"]
        preview = library.preview_source(workbook)
        assert preview["kind"] == "table"
        assert preview["sheet"] == "Machines" and preview["sheets"] == names
        assert [column["name"] for column in preview["columns"]] == ["Host", "Score"]
        made = library.import_table(identifier, workbook, sheet="Accounts", label="Account review")
        assert made["analyses"] == 1 and made["sheet"] == "Accounts"
        assert made["rows"] == 1 and made["label"] == "Account review"
        opened = library.rows(identifier, 0, limit=5)
        assert opened["columns"][1:] == ["Account", "Rights"]
        assert opened["rows"][0][1:] == ["admin.svc", "domain admin"]
        report = library.coverage(identifier, verify_hashes=True)["report"]
        assert report["sources"][0]["read"] == report["sources"][0]["selected"] == 1
        assert "source_verified" in {item["code"] for item in report["findings"]}
        assert hashlib.sha256(workbook.read_bytes()).hexdigest() == workbook_hash
        with pytest.raises(ServiceError):
            library.import_table(identifier, workbook, sheet="Nope")
    finally:
        library.close()


def test_a_closed_analysis_stays_in_the_case(tmp_path):
    """Closing a tab keeps the analysis in the session, and it opens again."""
    root = tmp_path / "cases"
    root.mkdir()
    book = InvestigationLibrary(root)
    data = book.create("Closed", "Two analyses", "windows")
    identifier = data["id"]
    folder = book.folder(identifier)
    snapshots = []
    for number in (1, 2):
        analysis = folder / f"analysis-{number}.duckdb"
        source = tmp_path / f"table-{number}.csv"
        source.write_text("Host,Score\nSRV,1\n", encoding="utf-8")
        case = Case(analysis)
        try:
            case.import_csv(source)
            info = dict(case.info)
        finally:
            case.close()
        snapshots.append(
            AnalysisSnapshot(
                path=str(analysis),
                source_info=dict(info, path=str(source)),
                view=View(),
                header_state=b"",
            )
        )
    book.save(identifier, snapshots, 0, [], None, data["revision"])
    library = Library(root)
    try:
        library.close_analysis(identifier, 1)
        kept = library.closed_analyses(identifier)
        assert len(kept["closed"]) == 1
        assert kept["closed"][0]["label"].startswith("table-2")
        assert library.library.read(identifier)["analysis_count"] == 1
        made = library.reopen_analysis(identifier, 0)
        assert made["analyses"] == 2 and made["closed"] == 0
        assert library.closed_analyses(identifier)["closed"] == []
        with pytest.raises(ServiceError):
            library.reopen_analysis(identifier, 5)
    finally:
        library.close()


def test_a_machine_and_an_action_are_changed_and_removed(service):
    library, identifier = service
    machine = library.add_entity(
        identifier, {"kind": "machine", "label": "SRV-OLD", "hostname": "srv-old", "ip": "10.0.0.9"}
    )
    entity_id = machine["id"]
    library.edit_entity(identifier, entity_id, {"label": "SRV-NEW", "ip": "10.0.0.10"})
    entities = library.workspace(identifier)["entities"]
    changed = next(item for item in entities if item["id"] == entity_id)
    assert changed["label"] == "SRV-NEW" and changed["ip"] == "10.0.0.10"
    assert changed["hostname"] == "srv-old", "the untouched fields stay"
    library.remove_entity(identifier, entity_id)
    assert all(item["id"] != entity_id for item in library.workspace(identifier)["entities"])
    with pytest.raises(ValueError):
        library.remove_entity(identifier, entity_id)

    action = library.add_action(identifier, {"title": "Contain the host", "owner": "us"})
    action_id = action["id"]
    library.update_action(identifier, action_id, {"status": "done", "owner": "client"})
    kept = next(
        item for item in library.workspace(identifier)["actions"] if item["id"] == action_id
    )
    assert kept["status"] == "done" and kept["closed"], "a finished action records its closure"
    library.remove_action(identifier, action_id)
    assert all(item["id"] != action_id for item in library.workspace(identifier)["actions"])
    with pytest.raises(ValueError):
        library.remove_action(identifier, action_id)


def test_a_collected_file_is_set_aside_then_removed(tmp_path):
    """The bilan keeps the entry; the removal is refused when the hash changed."""
    import hashlib
    import json as jsonlib

    root = tmp_path / "cases"
    root.mkdir()
    book = InvestigationLibrary(root)
    data = book.create("Report", "Collection report", "windows")
    identifier = data["id"]
    folder = book.folder(identifier)
    evidence = folder / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    sample = evidence / "notes.txt"
    sample.write_text("nothing to parse here\n", encoding="utf-8")
    digest = hashlib.sha256(sample.read_bytes()).hexdigest()
    collection = folder / "collections" / "import-20260101-000000"
    collection.mkdir(parents=True)
    (collection / "collection.json").write_text(
        jsonlib.dumps(
            {
                "status": "complete",
                "files": [
                    {
                        "path": str(sample),
                        "status": "unsupported",
                        "reason": "no reader",
                        "tools": [],
                        "sha256": digest,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    library = Library(root)
    try:
        listed = library.collection_files(identifier)
        assert listed["count"] == 1 and listed["files"][0]["status"] == "unsupported"
        library.set_aside_file(identifier, collection.name, str(sample), True)
        kept = library.collection_files(identifier)["files"][0]
        assert kept["ignored"] is True and kept["reason"] == "no reader"
        library.set_aside_file(identifier, collection.name, str(sample), False)
        assert library.collection_files(identifier)["files"][0]["ignored"] is False
        # The file changed since the collection: the removal must be refused.
        sample.write_text("changed after the collection\n", encoding="utf-8")
        with pytest.raises(ValueError):
            library.remove_collection_file(identifier, collection.name, str(sample))
        assert sample.is_file()
        # Put the collected content back: the removal now goes through, and the hash stays.
        sample.write_text("nothing to parse here\n", encoding="utf-8")
        made = library.remove_collection_file(identifier, collection.name, str(sample))
        assert made["status"] == "deleted" and made["sha256"] == digest
        assert not sample.exists()
        assert library.collection_files(identifier)["files"][0]["status"] == "deleted"
    finally:
        library.close()


def test_a_rule_carries_a_group_of_conditions(service):
    """AND / OR / NOT: the tree travels whole, and comes back whole."""
    library, identifier = service
    tree = {
        "logic": "or",
        "children": [
            {"column": 0, "operator": "contains", "value": "srv"},
            {"logic": "not", "children": [{"column": 1, "operator": "eq", "value": "done"}]},
        ],
    }
    rule = {
        "column": 0,
        "operator": "contains",
        "value": "srv",
        "background": "#ffffff",
        "foreground": "#202020",
        "condition": tree,
    }
    library.save_rules(identifier, 0, [rule])
    kept = library.rules(identifier, 0)["rules"][0]
    assert kept["condition"]["logic"] == "or"
    assert len(kept["condition"]["children"]) == 2
    assert kept["condition"]["children"][1]["logic"] == "not"
    assert kept["condition"]["children"][0]["value"] == "srv"
    # A malformed tree is refused, not silently flattened.
    with pytest.raises(ServiceError):
        library.save_rules(identifier, 0, [dict(rule, condition={"logic": "xor", "children": []})])


def test_the_certificate_carries_the_photos_of_the_destruction(service, tmp_path):
    """Store the photos, destroy the case, read the certificate: the image is inside."""
    import base64
    import struct
    import zlib

    library, identifier = service

    def png(path, colour):
        # A 1x1 PNG, built by hand: no dependency, and a real image for the data URI.
        def chunk(kind, body):
            return (
                struct.pack(">I", len(body))
                + kind
                + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
            )

        raw = b"\x00" + bytes(colour)
        data = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b"")
        )
        path.write_bytes(data)
        return path

    photo = png(tmp_path / "scene.png", (200, 20, 20))
    stored = library.store_destruction_attachments(identifier, [str(photo)])
    assert stored["count"] == 1
    assert stored["attachments"][0]["sha256"]

    certificate = library.destroy(
        identifier,
        "dod3",
        "Analyst",
        "",
        "test",
        library.case(identifier)["name"],
        attachments=stored["attachments"],
    )
    html = Path(certificate["certificate"]).read_text(encoding="utf-8")
    assert "data:image/png;base64," in html
    assert base64.b64encode(photo.read_bytes()).decode()[:40] in html.replace("\n", "")


def test_a_session_travels_to_the_desktop_and_back(service):
    """Saved as the desktop's file, read back by the same core module."""
    library, identifier = service
    saved = library.save_session(identifier)
    assert saved["name"].endswith(".fireblade-session")
    assert saved["documents"] >= 1
    assert saved["bytes"] > 0

    opened = library.open_session(identifier, saved["content"])
    assert opened["added"] == saved["documents"]
    assert opened["missing"] == []
    assert all(document["path"] for document in opened["documents"])

    # A file that is not a session is refused, not half read.
    import base64

    with pytest.raises(ServiceError):
        library.open_session(identifier, base64.b64encode(b"not a session").decode())


def test_session_restores_registered_data_and_layout_without_trusting_uploaded_sources(service):
    import base64
    import json

    library, identifier = service
    saved = library.save_session(identifier)
    session = json.loads(base64.b64decode(saved["content"]))
    original = session["documents"][0]
    path = original["path"]
    provenance = original["source"]
    original.update(source={"label": "wrong evidence"}, web_display={"widths": {"1": 199}})
    original["view"]["search"] = "example"
    session["documents"].append({**original, "path": "/outside-case/unregistered.timeline"})

    def encoded():
        return base64.b64encode(json.dumps(session).encode()).decode()

    result = library.open_session(identifier, encoded())
    assert result["added"] == saved["documents"]
    assert result["missing"] == ["unregistered.timeline"]
    assert result["documents"][0]["source"] == provenance
    assert library.display(identifier, 0)["widths"] == {"1": 199}
    assert library.case(identifier)["analyses"][0]["session_view"]["search"] == "example"
    library.save_display(identifier, 0, {"widths": {"1": 240}})
    library.close_case(identifier)
    assert library.display(identifier, 0)["widths"] == {"1": 240}
    library.open_session(identifier, encoded())
    assert library.display(identifier, 0)["widths"] == {"1": 199}

    revision = library.library.read(identifier)["revision"]
    session["documents"].append({**original, "path": path})
    with pytest.raises(ServiceError, match="twice"):
        library.open_session(identifier, encoded())
    assert library.library.read(identifier)["revision"] == revision
    session["documents"] = [original]
    original["view"]["groups"] = [99999999]
    with pytest.raises(ServiceError):
        library.open_session(identifier, encoded())
    assert library.library.read(identifier)["revision"] == revision


def test_a_null_row_id_is_a_400_not_a_traceback(case_with_analysis):
    """The grouped grid sends a group's key where a row id belongs: that is the client's
    mistake to be told about, never a 500 with a stack trace."""
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    root, identifier = case_with_analysis
    client = TestClient(create_app(root), raise_server_exceptions=False)
    base = f"/api/cases/{identifier}/analyses/0"
    for path, body in [
        ("cellnotes", {"row_ids": [None]}),
        ("cellnote", {"row_id": None, "column": 0, "note": "x"}),
        ("cellnote", {"row_id": 1, "column": None, "note": "x"}),
    ]:
        answer = client.post(f"{base}/{path}", json=body)
        assert answer.status_code == 400, (path, body, answer.text)
        assert answer.json()["detail"], "the answer says what was wrong"


def test_a_service_refusal_has_the_same_shape_as_every_other_refusal(case_with_analysis):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    root, identifier = case_with_analysis
    client = TestClient(create_app(root), raise_server_exceptions=False)
    answer = client.get(f"/api/cases/{identifier}/analyses/9/rows")
    assert answer.status_code == 400
    body = answer.json()
    assert body["detail"] and body["detail"] == body["error"]


def test_the_browser_finds_its_icon(service):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    client = TestClient(create_app(service[0].root))
    answer = client.get("/favicon.ico")
    assert answer.status_code == 200 and "svg" in answer.headers["content-type"]


def test_a_plugin_in_the_hosts_plugin_folder_reaches_the_import_profiles(
    service, tmp_path, monkeypatch
):
    """The profiles are read from the folder the host names, not from the user's profile."""
    library, _identifier = service
    folder = tmp_path / "plugins"
    folder.mkdir()
    (folder / "mine.json").write_text(
        '{"name": "Mine", "signature": ["Alpha", "Beta"], "timestamp": [], "columns": []}',
        encoding="utf-8",
    )
    monkeypatch.setenv("FIREBLADE_PLUGINS", str(folder))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "nobody-writes-here"))
    assert "Mine" in [item["name"] for item in library.profiles()["profiles"]]


def test_a_profile_folder_the_process_cannot_enter_holds_no_plugin(tmp_path, monkeypatch):
    """Inside the container the user's profile is /root, which the service cannot read; that
    made every import dialog and the Profiles window answer 'Permission denied'."""
    from fireblade.core import profile_plugins

    class Locked:
        def exists(self):
            raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(profile_plugins, "Path", lambda *_a: Locked())
    assert profile_plugins.load_plugins(tmp_path) == ([], [])


def test_downloaded_exports_do_not_accumulate_in_the_temporary_folder(
    case_with_analysis, tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient

    import fireblade.web.service as host_service
    from fireblade.web.server import create_app

    root, identifier = case_with_analysis
    target = tmp_path / "download-temporaries"
    target.mkdir()
    app = create_app(root)
    monkeypatch.setattr(host_service.tempfile, "gettempdir", lambda: str(target))
    with TestClient(app) as client:
        result = client.get(f"/api/cases/{identifier}/analyses/0/export")
        assert result.status_code == 200 and "alice" in result.text
    assert not list(target.glob("fireblade-*"))


def test_a_full_disk_during_export_translation_removes_incomplete_outputs(
    service, tmp_path, monkeypatch
):
    import fireblade.web.service as host_service

    lib, identifier = service
    target = tmp_path / "download-temporaries"
    target.mkdir()
    monkeypatch.setattr(host_service.tempfile, "gettempdir", lambda: str(target))

    def fail(path, case):
        path.with_name(path.name + ".part").write_text("partial header")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(host_service, "_translate_csv_header", fail)
    with pytest.raises(OSError, match="No space left"):
        lib.export(identifier, 0)
    assert not list(target.glob("fireblade-*"))


def test_a_disconnected_download_releases_its_temporary_file(tmp_path):
    import asyncio

    from starlette.requests import ClientDisconnect

    from fireblade.web.server import TemporaryDownloadResponse

    target = tmp_path / "download.csv"
    target.write_text("Id\n1\n")

    async def disconnected_send(message):
        raise OSError("Disconnected")

    async def transfer():
        await TemporaryDownloadResponse(target)(
            {"type": "http", "method": "GET", "headers": [], "asgi": {"spec_version": "2.4"}},
            None,
            disconnected_send,
        )

    # A session-scoped synchronous Playwright fixture may own this thread's loop.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises((OSError, ClientDisconnect)):
            pool.submit(lambda: asyncio.run(transfer())).result(timeout=5)
    assert not target.exists()


def test_case_close_waits_until_a_rows_request_finishes_painting(service, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    lib, identifier = service
    entered = threading.Event()
    release = threading.Event()
    closed = threading.Event()
    paint = lib._painting

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return paint(*args, **kwargs)

    def close():
        lib.close_case(identifier)
        closed.set()

    monkeypatch.setattr(lib, "_painting", delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = pool.submit(lib.rows, identifier, 0)
        assert entered.wait(5)
        closing = pool.submit(close)
        try:
            assert not closed.wait(0.15), "The connection closed before the row styles were read"
        finally:
            release.set()
        assert rows.result(timeout=5)["total"] == 3
        closing.result(timeout=5)


@pytest.mark.parametrize("operation", ["bookmarks", "views", "rules", "columns", "empty_columns"])
def test_analysis_queries_wait_for_a_layout_change(service, monkeypatch, operation):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    lib, identifier = service
    closed = threading.Event()
    release = threading.Event()
    original_close = lib.close_case

    def delayed_close(case_id):
        original_close(case_id)
        closed.set()
        assert release.wait(5)

    monkeypatch.setattr(lib, "close_case", delayed_close)
    with ThreadPoolExecutor(max_workers=2) as pool:
        layout = pool.submit(lib.reorganize, identifier, "files")
        assert closed.wait(5)
        query = pool.submit(getattr(lib, operation), identifier, 0)
        try:
            threading.Event().wait(0.1)
            assert not query.done(), f"{operation} reopened an analysis during a layout change"
        finally:
            release.set()
        layout.result(timeout=5)
        assert query.result(timeout=5) is not None


def test_busy_case_is_not_evicted_and_other_cases_remain_usable(service, monkeypatch):
    import shutil
    import threading
    from concurrent.futures import ThreadPoolExecutor

    lib, identifier = service
    other = lib.library.create("Independent case")
    source = lib._analyses(lib.library.read(identifier))[0]["path"]
    target = lib.library.folder(other["id"]) / "other.duckdb"
    shutil.copyfile(source, target)
    lib.library.save(
        other["id"],
        [AnalysisSnapshot(str(target), {}, View(), b"")],
        0,
        [],
        None,
        other["revision"],
    )
    lib.MAX_OPEN = 1
    entered = threading.Event()
    release = threading.Event()
    paint = lib._painting

    def delayed(*args, **kwargs):
        if threading.current_thread().name.startswith("busy-case"):
            entered.set()
            assert release.wait(5)
        return paint(*args, **kwargs)

    monkeypatch.setattr(lib, "_painting", delayed)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="busy-case") as pool:
        busy = pool.submit(lib.rows, identifier, 0)
        assert entered.wait(5)
        try:
            assert lib.rows(other["id"], 0)["total"] == 3
        finally:
            release.set()
        assert busy.result(timeout=5)["total"] == 3


def test_import_file_outputs_distinguish_failed_and_partly_read_sources(service):
    import json

    lib, identifier = service
    folder = lib.library.folder(identifier) / "collections" / "import-outcomes"
    folder.mkdir(parents=True)
    entries = [
        {"path": "good.csv", "status": "complete", "runs": [{"outputs": [{"analysis": "a"}]}]},
        {"path": "failed.csv", "status": "attention", "runs": [{"error": "bad data"}]},
        {
            "path": "partial.db",
            "status": "attention",
            "runs": [{"outputs": [{"analysis": "b"}]}, {"error": "unread table"}],
        },
    ]
    (folder / "collection.json").write_text(json.dumps({"files": entries}))
    for files in [
        lib.collection_files(identifier)["files"],
        lib.imports(identifier)["collections"][0]["files"],
    ]:
        assert [file["output_count"] for file in files] == [1, 0, 1]
        assert [file["outputs"] for file in files] == ["1 analysis", "", "1 analysis"]


def test_import_reader_details_preserve_provenance_and_each_outcome(service):
    library, identifier = service
    folder = library.library.folder(identifier) / "collections" / "import-reader-details"
    folder.mkdir(parents=True)
    digest = "a" * 64
    entries = [
        {
            "path": "fixture.dat",
            "sha256": digest,
            "status": "attention",
            "runs": [
                {"tool": "Registry", "status": "error", "error": "Reader refused"},
                {
                    "tool": "Reader",
                    "status": "complete_with_warnings",
                    "warnings": ["Readable base only"],
                    "outputs": [{"analysis": "one.duckdb"}],
                    "command": ["private-path"],
                },
            ],
        }
    ]
    (folder / "collection.json").write_text(json.dumps({"files": entries}))
    compact = library.imports(identifier)["collections"][0]["files"][0]
    assert "runs" not in compact
    detail = library.imports(identifier, reader_details=True)["collections"][0]["files"][0]
    assert detail["sha256"] == digest
    assert [(r["tool"], r["status"], r["output_count"]) for r in detail["runs"]] == [
        ("Registry", "error", 0),
        ("Reader", "complete_with_warnings", 1),
    ]
    assert detail["runs"][0]["error"] == "Reader refused"
    assert detail["runs"][1]["warnings"] == ["Readable base only"]
    assert "command" not in detail["runs"][1]


@pytest.mark.parametrize(
    "parser,family",
    [("EvtxECmd", "EVTX"), ("RECmd", "Registry"), ("PECmd", "Prefetch"), ("SQLECmd", "SQLite")],
)
def test_individual_reader_tables_share_their_forensic_family(service, parser, family):
    lib, _identifier = service
    assert lib._family_of({"source_info": {"path": "opaque-table.csv", "parser": parser}}) == family


@pytest.mark.parametrize(
    ("endpoint", "body"),
    [
        ("", {"json": {"name": "Unexpected local case"}}),
        ("/import-package", {"files": {"file": ("sample.fireblade", b"fixture")}}),
        ("/{identifier}/archive", {"json": {}}),
        ("/{identifier}/restore", {"json": {}}),
    ],
)
def test_case_edition_rejects_writes_that_create_cases_in_its_volume(
    case_with_analysis, monkeypatch, endpoint, body
):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    root, identifier = case_with_analysis
    monkeypatch.setenv("FIREBLADE_EDITION", "case")
    path = f"/api/cases{endpoint.format(identifier=identifier)}"
    with TestClient(create_app(root)) as client:
        response = client.post(path, **body)
        assert response.status_code == 409, response.text
        assert [item["id"] for item in client.get("/api/cases").json()["cases"]] == [identifier]


def test_saved_profile_clock_dates_custom_exports_without_applying_grid_filters(service, tmp_path):
    from fireblade.core.sessions import read_session

    library, identifier = service
    source = tmp_path / "custom.csv"
    source.write_text("ParserClock,Message\n2026-04-04T10:00:00Z,first\n")
    library.import_source(identifier, source)
    data = library.library.read(identifier)
    docs, active = read_session(library.library.session_path(data))
    docs[-1].view.timestamp_columns = [0]
    docs[-1].view.search = "excluded by saved grid filter"
    library.library.save(identifier, docs, active, [], None, data["revision"])
    indexed = library.timeline(identifier)["sources"][-1]
    assert (indexed["dated"], indexed["column_name"]) == (1, "ParserClock")


@pytest.mark.parametrize("legacy", [False, True])
def test_case_bookmark_pages_include_closed_sources_and_resolve_before_reopening(
    case_with_analysis,
    legacy,
):
    import shutil
    from dataclasses import replace

    import duckdb
    from fastapi.testclient import TestClient

    from fireblade.core.sessions import read_session
    from fireblade.web.server import create_app

    root, identifier = case_with_analysis
    investigations = InvestigationLibrary(root)
    data = investigations.read(identifier)
    analyses, _ = read_session(investigations.session_path(data))
    second_file = investigations.folder(identifier) / "other.duckdb"
    shutil.copyfile(analyses[0].path, second_file)
    analyses.append(replace(analyses[0], path=str(second_file)))
    investigations.save(identifier, analyses, 0, [], None, data["revision"])
    path = f"/api/cases/{identifier}"
    with TestClient(create_app(root)) as client:
        for row in (1, 2):
            assert client.post(
                f"{path}/analyses/0/bookmark", json={"row_id": row, "mode": "mark"}
            ).is_success
        assert client.delete(f"{path}/analyses/0").is_success
        closed_file = Path(analyses[0].path)
        if legacy:
            with duckdb.connect(str(closed_file)) as db:
                db.execute("ALTER TABLE bookmarks RENAME TO recent_bookmarks")
                db.execute("CREATE TABLE bookmarks AS SELECT row_id, note FROM recent_bookmarks")
                db.execute("DROP TABLE recent_bookmarks")
        digest = hashlib.sha256(closed_file.read_bytes()).digest()
        first = client.get(f"{path}/bookmarks", params={"limit": 1})
        assert first.is_success, first.text
        assert first.json()["total"] == 2
        assert hashlib.sha256(closed_file.read_bytes()).digest() == digest
        second = client.get(f"{path}/bookmarks", params={"offset": 1, "limit": 1}).json()["rows"][0]
        assert second["line"] == 2 and second["record"] == "analysis-1.duckdb"
        assert len(client.get(path).json()["analyses"]) == 1
        action = client.post(f"{path}/bookmarks/open", json={"record": second["record"], "line": 2})
        assert action.is_success, action.text
        assert (action.json()["analysis"], action.json()["row"]) == (1, 2)
        assert (
            client.post(f"{path}/bookmarks/open", json={"record": "", "line": 0}).status_code == 400
        )
        assert len(client.get(path).json()["analyses"]) == 2
        edit = client.post(
            f"{path}/bookmarks/note",
            json={
                "record": second["record"],
                "line": 2,
                "note": "Unique review needle",
                "expected": "",
            },
        )
        assert edit.is_success, edit.text
        filtered = client.get(
            f"{path}/bookmarks", params={"query": "REVIEW NEEDLE", "limit": 1}
        ).json()
        assert filtered["total"] == 1 and filtered["rows"][0]["line"] == 2
        assert (
            client.get(f"{path}/bookmarks", params={"note_state": "without_note"}).json()["total"]
            == 1
        )
        assert (
            client.post(
                f"{path}/bookmarks/note",
                json={"record": second["record"], "line": 2, "note": "Stale", "expected": ""},
            ).status_code
            == 400
        )
        cleared = client.post(
            f"{path}/bookmarks/note",
            json={
                "record": second["record"],
                "line": 2,
                "note": "",
                "expected": "Unique review needle",
            },
        )
        assert cleared.is_success
        assert client.get(f"{path}/bookmarks").json()["total"] == 2


def test_legacy_empty_evtx_duplicate_is_presented_for_review_without_rewriting_report(service):
    lib, identifier = service
    folder = lib.library.folder(identifier) / "collections" / "import-legacy-evtx"
    folder.mkdir(parents=True)
    # Only historical receipts, not live source paths. Windows-style evidence paths
    # remain interpretable on a Linux Host and no source needs to be reopened.
    first = r"C:\evidence\Internet Explorer.evtx"
    second = r"C:\evidence\Microsoft-Windows-WMI-Activity%4Operational.evtx"
    copy = r"C:\backup\internet explorer.evtx"
    digest = hashlib.sha256(b"synthetic empty EVTX").hexdigest()
    prior = {
        "path": first,
        "sha256": digest,
        "status": "attention",
        "tools": ["EvtxECmd"],
        "runs": [
            {
                "tool": "EvtxECmd",
                "status": "no_output",
                "outputs": [],
                "reason": "Journal vide : aucune entrée",
            }
        ],
    }
    skipped = {
        "path": second,
        "sha256": digest,
        "status": "duplicate",
        "tools": ["EvtxECmd"],
        "duplicate_of": first,
        "reason": "Same content as Internet Explorer.evtx ; read once",
    }
    populated = dict(
        prior,
        path=r"C:\evidence\Security.evtx",
        status="complete",
        runs=[
            {"tool": "EvtxECmd", "status": "complete", "outputs": [{"analysis": "already-read"}]}
        ],
    )
    unknown = dict(
        prior,
        path=r"C:\evidence\System.evtx",
        runs=[{"tool": "EvtxECmd", "status": "error", "error": "Reader unavailable"}],
    )
    uncertain = [
        dict(skipped, path=copy),
        dict(skipped, path=r"C:\evidence\Other.evtx", sha256="b" * 64),
        dict(skipped, path=r"C:\backup\Security-renamed.evtx", duplicate_of=populated["path"]),
        dict(skipped, path=r"C:\backup\System-renamed.evtx", duplicate_of=unknown["path"]),
        dict(skipped, path=r"C:\backup\Missing.evtx", duplicate_of=r"C:\missing.evtx"),
    ]
    entries = [prior, skipped, populated, unknown, *uncertain]
    report = folder / "collection.json"
    report.write_text(json.dumps({"files": entries}), encoding="utf-8")
    before = report.read_bytes()
    for files in (
        lib.collection_files(identifier)["files"],
        lib.imports(identifier)["collections"][0]["files"],
        lib.unread_files(identifier)["files"],
    ):
        by_path = {row["path"]: row for row in files}
        row = by_path[second]
        assert row["status"] == "attention"
        assert row["recorded_status"] == "duplicate"
        assert row["needs_separate_review"] is True
        assert row["recorded_reason"] == skipped["reason"]
        assert row["duplicate_of"] == first
        assert "historically skipped" in row["reason"].lower()
        assert "no events" in row["reason"].lower()
        assert all(by_path[item["path"]]["status"] == "duplicate" for item in uncertain)
    assert report.read_bytes() == before


def test_cross_collection_legacy_evtx_review_requires_unambiguous_recorded_receipt(service):
    lib, identifier = service
    base = lib.library.folder(identifier) / "collections"
    first = base / "import-01"
    second = base / "import-02"
    third = base / "import-03"
    app = "/historical/Application.evtx"
    system = "/historical/System.evtx"
    digest = hashlib.sha256(b"synthetic empty logs").hexdigest()
    prior = {
        "path": app,
        "sha256": digest,
        "status": "attention",
        "tools": ["EvtxECmd"],
        "runs": [
            {
                "tool": "EvtxECmd",
                "status": "no_output",
                "outputs": [],
                "reason": "Empty log: no entry",
            }
        ],
    }
    skipped = {
        "path": system,
        "sha256": digest,
        "status": "duplicate",
        "tools": ["EvtxECmd"],
        "duplicate_of": app,
        "reason": "Already imported from Application.evtx",
    }
    # A receipt for another digest at the same path is irrelevant.
    other_version = dict(prior, sha256="c" * 64, status="complete")
    for folder, items in ((first, [prior, other_version]), (second, [skipped])):
        folder.mkdir(parents=True)
        (folder / "collection.json").write_text(json.dumps({"files": items}), encoding="utf-8")
    before = {folder: (folder / "collection.json").read_bytes() for folder in (first, second)}

    def projected():
        selected = lib.collection_files(identifier, collection=second.name)["files"]
        assert [row["path"] for row in selected] == [system]
        imports = lib.imports(identifier)["collections"]
        return [
            selected[0],
            next(item for item in imports if item["name"] == second.name)["files"][0],
            next(row for row in lib.unread_files(identifier)["files"] if row["path"] == system),
        ]

    for item in projected():
        assert item["status"] == "attention"
        assert item["recorded_status"] == "duplicate"
        assert item["duplicate_of"] == app

    # A second receipt with the same exact recorded path/digest but a conflicting
    # read outcome is not evidence of which receipt the old skip pointed to.
    third.mkdir()
    (third / "collection.json").write_text(
        json.dumps(
            {
                "files": [
                    dict(
                        prior,
                        status="complete",
                        runs=[
                            {
                                "tool": "EvtxECmd",
                                "status": "complete",
                                "outputs": [{"analysis": "other"}],
                            }
                        ],
                    )
                ]
            }
        ),
        encoding="utf-8",
    )
    for item in projected():
        assert item["status"] == "duplicate"
        assert not item.get("needs_separate_review")
    assert all(
        (folder / "collection.json").read_bytes() == value for folder, value in before.items()
    )
