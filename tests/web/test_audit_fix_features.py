"""Benign regressions for independent web-domain evidence-integrity findings."""

import csv

import pytest
from fastapi.testclient import TestClient

from fireblade.web import tracking
from fireblade.web.server import create_app


@pytest.fixture
def evidence(tmp_path):
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library
        identifier = library.create_case("Ordinary review", "", "windows")["id"]

        def add(name, headers, rows):
            path = tmp_path / name
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(headers)
                writer.writerows(rows)
            library.import_source(identifier, path, organization="files")
            return next(
                item for item in library.case(identifier)["analyses"] if item["label"] == name
            )

        yield client, library, identifier, add


@pytest.mark.parametrize("missing", ("unknown", "NULL", "none", "N/A", "unspecified", "0"))
def test_missing_process_identity_does_not_establish_a_parent(evidence, missing):
    """A shared absence marker is not a process reference (WF-01)."""
    client, library, identifier, add = evidence
    analysis = add(
        "processes.csv",
        (
            "Timestamp",
            "DeviceName",
            "DeviceId",
            "ActionType",
            "ProcessUniqueId",
            "InitiatingProcessUniqueId",
            "FileName",
        ),
        [
            (
                "2026-01-01T12:00:00Z",
                "office",
                "device-a",
                "ProcessCreated",
                missing,
                "",
                "shell.exe",
            ),
            (
                "2026-01-01T12:01:00Z",
                "office",
                "device-a",
                "ProcessCreated",
                "uid-200",
                missing,
                "editor.exe",
            ),
        ],
    )
    result = library.process_lineage(
        identifier, analysis=analysis["index"], row_id=2, progress=lambda *_a, **_kw: None
    )
    assert result["summary"]["parent_status"] == "unrecorded"
    assert result["edges"] == []
    assert result["anchor"]["parent_unique_id"] == missing
    scenario = client.get(f"/api/cases/{identifier}/scenario").raise_for_status().json()
    assert scenario["edges"] == []
    assert [node["detail"] for node in scenario["nodes"]] == [""]


def test_tracking_window_keeps_the_nanosecond_upper_boundary():
    """Only observations strictly later and at most 30 minutes later belong (WF-17)."""
    events = [
        dict(
            id="connection",
            kind="connection",
            machine="office",
            time="2026-01-01T12:00:00.000000001Z",
            source_ip="192.0.2.1",
            destination_ip="192.0.2.2",
            direction="unknown",
        ),
        dict(
            id="simultaneous",
            kind="process",
            machine="office",
            time="2026-01-01T12:00:00.000000001Z",
        ),
        dict(id="inside", kind="process", machine="office", time="2026-01-01T12:00:00.000000002Z"),
        dict(
            id="at-limit", kind="process", machine="office", time="2026-01-01T12:30:00.000000001Z"
        ),
        dict(id="outside", kind="process", machine="office", time="2026-01-01T12:30:00.000000002Z"),
    ]
    [connection] = tracking.relationships(events, 30)
    assert connection["followed_by"] == ["inside", "at-limit"]


@pytest.mark.parametrize("missing_guid", ("unknown", "not-a-guid"))
def test_scenario_sysmon_parent_requires_a_process_guid(evidence, missing_guid):
    """An opaque token in a GUID field does not establish a Sysmon parent."""
    client, _, identifier, add = evidence
    add(
        "processes.csv",
        ("Timestamp", "Host", "Provider", "EventID", "ProcessGuid", "ParentProcessGuid", "Image"),
        [
            (
                "2026-01-01T12:00:00Z",
                "office",
                "Microsoft-Windows-Sysmon",
                "1",
                missing_guid,
                "",
                "shell.exe",
            ),
            (
                "2026-01-01T12:01:00Z",
                "office",
                "Microsoft-Windows-Sysmon",
                "1",
                "00000000-0000-4000-8000-000000000001",
                missing_guid,
                "editor.exe",
            ),
        ],
    )
    scenario = client.get(f"/api/cases/{identifier}/scenario").raise_for_status().json()
    assert scenario["edges"] == []
    assert [node["detail"] for node in scenario["nodes"]] == ["editor.exe"]


@pytest.mark.parametrize("clock", ("EventTime", "none", "split"))
def test_correlation_graph_respects_saved_source_clock(evidence, clock):
    """The odd selected clock, disabled clock and split clock all override guesses (WF-02)."""
    client, library, identifier, add = evidence
    add(
        "clocks.csv",
        ("Timestamp", "EventTime", "Date", "Time", "Timezone", "Host", "Message"),
        [
            (
                "2026-01-01T12:00:00Z",
                "2026-01-01T08:00:00Z",
                "2026-01-01",
                "08:00:00.000000001",
                "Z",
                "office",
                "opens",
            ),
            (
                "2026-01-01T12:01:00Z",
                "2026-01-01T12:00:00Z",
                "2026-01-01",
                "12:00:00.000000002",
                "Z",
                "office",
                "closes",
            ),
        ],
    )
    base = f"/api/cases/{identifier}"
    [source] = client.get(base + "/timeline").raise_for_status().json()["sources"]
    client.put(
        base + "/timeline/clock",
        json={"recorded_path": source["clock_path"], "column": clock, "timezone": "UTC"},
    ).raise_for_status()
    for row in (1, 2):
        library.row_mark(identifier, 0, row, "H", "High", "")
    graph = (
        client.get(base + "/graph/correlations", params={"minutes": 5}).raise_for_status().json()
    )
    times = {
        node["records"][0]["description"]: node["records"][0].get("time")
        for node in graph["nodes"]
        if node["kind"] == "observation"
    }
    assert (
        times
        == {
            "none": {"opens": None, "closes": None},
            "EventTime": {"opens": "2026-01-01T08:00:00Z", "closes": "2026-01-01T12:00:00Z"},
            "split": {
                "opens": "2026-01-01T08:00:00.000000001Z",
                "closes": "2026-01-01T12:00:00.000000002Z",
            },
        }[clock]
    )
    assert not any(edge["relation"] == "same_host_sequence" for edge in graph["edges"])


def test_correlations_omit_stale_source_registration(evidence):
    """A saved observation is visible but cannot certify a stale registered grid (WF-05)."""
    import json

    client, library, identifier, add = evidence
    add("sample.csv", ("Host", "Account", "Message"), [("office", "Employee A", "Reviewed")])
    library.row_mark(identifier, 0, 1, "H", "High", "")
    data = library.library.read(identifier)
    path = library.library.session_path(data)
    saved = json.loads(path.read_text())
    # A historical session metadata count from before a benign reimport is
    # inconsistent with the current analysis. No evidence bytes are modified.
    saved["documents"][0]["source"]["rows"] = 2
    path.write_text(json.dumps(saved))
    graph = client.get(f"/api/cases/{identifier}/graph/correlations").raise_for_status().json()
    assert [node["kind"] for node in graph["nodes"]] == ["observation"]
    assert graph["edges"] == []
    assert "record" not in graph["nodes"][0]["records"][0]
    assert graph["summary"]["unresolved"] == 1


@pytest.mark.parametrize("sparse", (False, True))
def test_correlation_clock_survives_merged_source_ranges(tmp_path, monkeypatch, sparse):
    """Different files in one grid retain their own previously chosen clock (WF-02)."""
    from fireblade.core import collection_organization

    sources = tmp_path / "source"
    sources.mkdir()
    (sources / "first.csv").write_text(
        "Timestamp,EventTime,Host,Message\n2026-01-01T12:00:00Z,2026-01-01T08:00:00Z,office,opens\n"
    )
    (sources / "second.csv").write_text(
        "Timestamp,EventTime,Host,Message\n"
        "2026-01-01T12:01:00Z,2026-01-01T12:00:00Z,office,closes\n"
    )
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library
        identifier = library.create_case("Merged source clocks", "", "windows")["id"]
        base = f"/api/cases/{identifier}"
        library.import_source(identifier, sources, organization="files")
        entries = client.get(base + "/timeline").raise_for_status().json()["sources"]
        assert len(entries) == 2
        for source in entries:
            clock = "EventTime" if source["name"] == "first.csv" else "none"
            client.put(
                base + "/timeline/clock",
                json={
                    "recorded_path": source["clock_path"],
                    "column": clock,
                    "timezone": "UTC",
                },
            ).raise_for_status()
            index = next(
                item["index"]
                for item in library.case(identifier)["analyses"]
                if item["label"] == source["name"]
            )
            library.row_mark(identifier, index, 1, "H", "High", "")
        if sparse:
            monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
        library.reorganize(identifier, "combined")
        [combined] = library.case(identifier)["analyses"]
        assert combined["source_info"].get("row_sources") or combined["source_info"].get(
            "storage_format"
        )
        graph = (
            client.get(base + "/graph/correlations", params={"minutes": 5})
            .raise_for_status()
            .json()
        )
    times = {
        node["records"][0]["description"]: node["records"][0].get("time")
        for node in graph["nodes"]
        if node["kind"] == "observation"
    }
    assert times == {"opens": "2026-01-01T08:00:00Z", "closes": None}
    assert not any(edge["relation"] == "same_host_sequence" for edge in graph["edges"])


def test_checklist_finds_lacunary_provider_and_tactic_aliases(evidence):
    """SQL must not discard rows the authoritative classifier recognizes (WF-08)."""
    client, _, identifier, add = evidence
    add(
        "events.csv",
        ("EventID", "Provider", "ProviderName", "Image"),
        [
            ("1", "", "Microsoft-Windows-Sysmon", "editor.exe"),
            ("1", " ", "Microsoft-Windows-Sysmon", "viewer.exe"),
            ("1", "Other provider", "Microsoft-Windows-Sysmon", "not-a-match.exe"),
        ],
    )
    add(
        "review.csv",
        ("RuleTitle", "Level", "RuleID", "MitreTactics", "MitreTacticsShort"),
        [("Sample review", "high", "review-demo", "", "Execution")],
    )
    base = f"/api/cases/{identifier}/checklist-evidence"
    page = client.get(base, params={"area": "execution"}).raise_for_status().json()
    assert {item["title"] for item in page["candidates"]} == {"editor.exe", "viewer.exe"}
    assert [item["title"] for item in page["findings"]] == ["Sample review"]


def test_checklist_classifies_complete_long_audit_json(evidence, tmp_path):
    """Complete structured fields are used for classification, not the preview (WF-09)."""
    client, library, identifier, _ = evidence
    source = tmp_path / "audit.log"
    source.write_text(
        'type=EXECVE msg=audit(1710000000.1:42): argc=2 a0="/usr/bin/printf" a1="'
        + "ordinary note " * 100
        + '"\n'
    )
    library.import_source(identifier, source, organization="files")
    base = f"/api/cases/{identifier}/checklist-evidence"
    page = client.get(base, params={"area": "execution"}).raise_for_status().json()
    [candidate] = page["candidates"]
    assert candidate["title"] == "/usr/bin/printf"
    payload = {key: candidate[key] for key in ("record", "line", "proof")}
    preview = client.post(base + "/source", json=payload).raise_for_status().json()
    assert preview["truncated"]
    assert candidate["line"] == preview["reference"]["line"] == 1


def test_checklist_reports_exceeded_classification_budget(evidence, tmp_path):
    client, library, identifier, _ = evidence
    source = tmp_path / "audit.log"
    source.write_text(
        'type=EXECVE msg=audit(1710000000.1:42): argc=2 a0="/usr/bin/printf" a1="'
        + "ordinary note " * 6000
        + '"\n'
    )
    library.import_source(identifier, source, organization="files")
    page = (
        client.get(f"/api/cases/{identifier}/checklist-evidence", params={"area": "execution"})
        .raise_for_status()
        .json()
    )
    assert page["candidates"] == []
    assert any("classification limit" in note.lower() for note in page["notes"])


def _recorded_copy(library, identifier):
    """Save a tiny ordinary file with its recorded receipt, no actual disk acquisition."""
    from hashlib import sha256

    from fireblade.core import case_workspace as ws

    folder = library.library.folder(identifier)
    capture = ws.identifier()
    contents = b"ordinary collection copy\n"
    path = folder / "Disks" / "explorer" / capture / "evidence.bin"
    path.parent.mkdir(parents=True)
    path.write_bytes(contents)
    ws.mutate(
        folder,
        lambda data: data.setdefault("disk_files", []).append(
            {
                "id": capture,
                "image": ws.identifier(),
                "disk": "sample.img",
                "file": "/example.txt",
                "partition": 0,
                "name": "example.txt",
                "size": len(contents),
                "kind": "file",
                "sha256": sha256(contents).hexdigest(),
                "collected": ws.stamp(),
            }
        ),
    )
    return capture, contents, path


def test_collected_file_survives_two_portable_transfers(evidence):
    """The case-owned copy stays downloadable after repeated package handoffs (WF-06)."""
    client, library, identifier, _ = evidence
    capture, contents, _path = _recorded_copy(library, identifier)
    for step in range(3):
        response = client.get(f"/api/cases/{identifier}/disk-files/{capture}")
        assert response.is_success, (step, response.text)
        assert response.content == contents
        if step < 2:
            library.export_package(identifier)
            identifier = library.import_package(library.package_file(identifier))["id"]


def test_collected_file_receipt_detects_incomplete_copy(evidence):
    """A partial ordinary copy must not be returned as the collected file."""
    client, library, identifier, _ = evidence
    capture, _contents, path = _recorded_copy(library, identifier)
    # Model a partial disk-copy restore, on synthetic data only.
    path.write_bytes(b"ordinary collection")
    result = client.get(f"/api/cases/{identifier}/disk-files/{capture}")
    assert result.status_code in (404, 409)
    assert "copy" in result.json()["detail"].lower()


@pytest.mark.parametrize(
    "payload",
    (
        {"title": "Ordinary review and observations — " * 10},
        {"title": "Report label", "redactions": [{"value": "label", "replacement": "x" * 240}]},
    ),
)
def test_preview_rejects_an_unreadable_draft_title(evidence, payload):
    """Creation previews enforce the draft contract before token persistence (WF-07)."""
    client, _, identifier, _ = evidence
    base = f"/api/cases/{identifier}"
    response = client.post(base + "/client-report", json={**payload, "preview": True})
    assert response.status_code == 400
    assert "title" in response.json()["detail"].lower()
    assert client.get(base + "/report-drafts").raise_for_status().json()["drafts"] == []


def test_legacy_invalid_draft_does_not_hide_healthy_drafts(evidence):
    """Unreadable old drafts remain on disk but no longer block the case list."""
    import json
    from uuid import uuid4

    client, library, identifier, _ = evidence
    base = f"/api/cases/{identifier}/report-drafts"
    healthy = client.post(base, json={"title": "Readable draft"}).raise_for_status().json()
    root = library.library.folder(identifier) / "report-drafts"
    payload = json.loads((root / (healthy["id"] + ".json")).read_text())
    bad_id = uuid4().hex
    legacy = root / (bad_id + ".json")
    legacy.write_text(json.dumps(dict(payload, id=bad_id, title="Old lengthy title " * 30)))
    listed = client.get(base).raise_for_status().json()
    assert [item["id"] for item in listed["drafts"]] == [healthy["id"]]
    assert listed.get("warnings")
    assert legacy.is_file()
    assert (
        client.get(base + "/" + healthy["id"]).raise_for_status().json()["title"]
        == "Readable draft"
    )


def test_legacy_nested_collection_receipts_are_visible(tmp_path):
    import json

    from fireblade.web import case_information

    receipt = (
        tmp_path / "case-extra" / "case-extra" / "collections" / "import-sample" / "collection.json"
    )
    receipt.parent.mkdir(parents=True)
    receipt.write_text(
        json.dumps(
            {
                "files": [
                    {
                        "path": "recorded/Sample.zip",
                        "kind": "archive",
                        "size": 42,
                        "sha256": "1" * 64,
                    }
                ]
            }
        )
    )
    [archive] = case_information._archives(tmp_path)
    assert (archive["name"], archive["size"], archive["sha256"]) == ("Sample.zip", 42, "1" * 64)
    [item] = tracking.inventory(tmp_path)
    assert item["name"] == "Sample.zip"
    assert item["sha256"] == "1" * 64


def test_technical_report_translates_generated_words_not_evidence(evidence):
    """An analyst title, source header and filter operand may be homonyms of UI labels (WF-15)."""
    from lxml import html

    client, library, identifier, add = evidence
    text = "Aucun filtre ET Signets uniquement"
    add("review.csv", ("Analyse", "Description"), [(text, "Contrôle de couverture")])
    result = library.report(
        identifier,
        "Contrôle de couverture",
        "",
        bookmarks_only=False,
        live={"index": 0, "filters": [{"column": 0, "operator": "eq", "value": text}]},
    )
    document = html.fromstring(client.get(result["url"]).raise_for_status().content)
    assert document.findtext("head/title") == "Contrôle de couverture"
    assert document.findtext("body/h1") == "Contrôle de couverture"
    assert "Coverage check" in [node.text_content() for node in document.xpath("//h2")]
    assert document.xpath("//tr[th = 'Analyse']/td/pre/text()") == [text]
    assert document.xpath("//tr[th = 'Filters applied']/td/pre/text()") == [
        "Analyse Equal to (exact) " + text
    ]


def test_coverage_keeps_invalid_timestamp_sample_verbatim(evidence):
    """Generated diagnostics are localized; the invalid field being diagnosed is not."""
    _, library, identifier, add = evidence
    add(
        "clocks.csv",
        ("Timestamp", "Host"),
        [("Analyse", "office"), ("2026-01-01T12:00:00Z", "office")],
    )
    report = library.coverage(identifier)["report"]
    issue = next(item for item in report["findings"] if item["code"] == "undated")
    assert issue["stage"] == "Timeline"
    assert issue["metrics"]["invalid_examples"] == [{"row_id": 1, "value": "Analyse"}]


def test_declared_account_keeps_its_notes_and_identity():
    """A graph declaration is attributed to the node of its own kind (WF-14)."""
    from fireblade.core import attack_graph
    from fireblade.web import graph_evidence

    entity = {"kind": "account", "label": "Employee A", "notes": "Analyst declaration"}
    workspace = {"entities": [entity]}
    graph = graph_evidence.build(attack_graph.build([], workspace), [], workspace, {})
    [account] = graph["nodes"]
    assert account["kind"] == "account"
    assert account["evidence"]["declared"] == entity


def test_machine_alias_and_same_named_account_keep_declared_evidence():
    from fireblade.core import attack_graph
    from fireblade.core.findings import Group
    from fireblade.web import graph_evidence

    group = Group(
        key="alert-review",
        title="Recorded event",
        level="info",
        host="office.local",
        channel="Review",
        event_ids=("1",),
        tactics="",
        techniques="",
        rule_id="review",
        rule_file="",
        start=None,
        end=None,
        count=5,
        samples=[1, 3],
        analysis=0,
        source="source.timeline",
    )
    machine = {
        "kind": "machine",
        "label": "Office",
        "hostname": "office.local",
        "notes": "Machine declaration",
    }
    account = {"kind": "account", "label": "office.local", "notes": "Account declaration"}
    workspace = {"entities": [machine, account]}
    graph = graph_evidence.build(
        attack_graph.build([group], workspace), [group], workspace, {"analysis": 0}
    )
    [host] = [node for node in graph["nodes"] if node["kind"] == "host"]
    [user] = [node for node in graph["nodes"] if node["kind"] == "account"]
    assert host["evidence"]["declared"] == machine
    assert user["evidence"]["declared"] == account
    assert host["evidence"]["alerts"] == 5
    assert host["evidence"]["items"][0]["rows_total"] == 5
    assert host["evidence"]["items"][0]["key"] == "alert-review"
    assert host["evidence"]["items"][0]["rows"] == [1, 3]


def test_tracking_row_guard_rejects_stale_displayed_analysis(evidence):
    """A delayed grid request cannot switch to whichever analysis now occupies the slot."""
    client, library, identifier, add = evidence
    first = add("first.csv", ("Host", "Message"), [("office", "First record")])
    add("second.csv", ("Host", "Message"), [("office", "Second record")])
    base = f"/api/cases/{identifier}"
    library.close_analysis(identifier, first["index"])
    response = client.get(
        base + "/tracking/row",
        params={
            "analysis": first["index"],
            "row": 1,
            "recorded_path": first["recorded_path"],
        },
    )
    assert response.status_code in (400, 409)
    current = (
        client.get(base + "/tracking/row", params={"analysis": 0, "row": 1})
        .raise_for_status()
        .json()
    )
    assert current["suggestions"]["description"] == "Second record"


def test_tracking_bookmarks_reject_a_stale_analysis_slot(evidence):
    client, library, identifier, add = evidence
    first = add("first.csv", ("Host", "Message"), [("office", "First record")])
    second = add("second.csv", ("Host", "Message"), [("office", "Second record")])
    library.bookmark(identifier, second["index"], 1, "Second observation")
    library.close_analysis(identifier, first["index"])
    base = f"/api/cases/{identifier}"
    response = client.post(
        base + "/tracking/bookmarks",
        json={
            "analysis": first["index"],
            "recorded_path": first["recorded_path"],
        },
    )
    assert response.status_code in (400, 409)
    assert client.get(base + "/tracking").raise_for_status().json()["events"] == []


def test_new_tracking_observation_rejects_a_stale_analysis_slot(evidence):
    client, library, identifier, add = evidence
    first = add("first.csv", ("Host", "Message"), [("office", "First record")])
    add("second.csv", ("Host", "Message"), [("office", "Second record")])
    library.close_analysis(identifier, first["index"])
    base = f"/api/cases/{identifier}"
    response = client.post(
        base + "/tracking/events",
        json={
            "analysis": first["index"],
            "recorded_path": first["recorded_path"],
            "row": 1,
            "description": "My observation",
        },
    )
    assert response.status_code in (400, 409)
    assert client.get(base + "/tracking").raise_for_status().json()["events"] == []


def test_catscale_correlations_use_event_host_not_collection_host(evidence, tmp_path):
    """ING-11 preserves collector identity but event relations use the actual event host."""
    client, library, identifier, _ = evidence
    logs = tmp_path / "catscale_out" / "Logs"
    logs.mkdir(parents=True)
    source = logs / "collector-20260101-1200-auth.log"
    source.write_text(
        "Jan  1 12:00:00 event-host service[7]: normal event\n"
        "Jan  1 12:00:01 collector service[8]: local event\n"
    )
    library.import_source(identifier, source, organization="files")
    entry = next(
        item
        for item in library.case(identifier)["analyses"]
        if item["source_info"]["parser"] == "CatScale"
    )
    base = f"/api/cases/{identifier}"
    index = entry["index"]
    row = (
        client.get(base + "/tracking/row", params={"analysis": index, "row": 1})
        .raise_for_status()
        .json()
    )
    assert row["origin"]["machine"] == "event-host"
    assert row["suggestions"]["machine"] == "event-host"
    assert row["field_sources"]["machine"]["columns"] == ["Hôte déclaré"]
    for position in (1, 2):
        library.row_mark(identifier, index, position, "H", "High", "")
    graph = client.get(base + "/graph/correlations").raise_for_status().json()
    assert {node["label"] for node in graph["nodes"] if node["kind"] == "host"} == {
        "event-host",
        "collector",
    }
    lineage = library.process_lineage(
        identifier, analysis=index, row_id=1, progress=lambda *_a, **_kw: None
    )
    assert lineage["anchor"]["host"] == "event-host"
    assert lineage["edges"] == []


def test_context_search_includes_structured_array_event_fields(evidence):
    """A flattened normal service-install record must remain available as context, not a launch."""
    _, library, identifier, add = evidence
    exe = r"C:\Program Files\Example\inventory.exe"
    selected = add(
        "launches.csv",
        ("UtcTime", "Computer", "Provider", "EventID", "ProcessGuid", "Image"),
        [
            (
                "2026-01-01T12:00:00Z",
                "office",
                "Microsoft-Windows-Sysmon",
                "1",
                "00000000-0000-4000-8000-000000000001",
                exe,
            )
        ],
    )
    config = add(
        "configuration.csv",
        (
            "TimeCreated",
            "Computer",
            "Provider",
            "Channel",
            "EventID",
            "Event.EventData.Data[0].@Name",
            "Event.EventData.Data[0].#text",
            "Event.EventData.Data[1].@Name",
            "Event.EventData.Data[1].#text",
        ),
        [
            (
                "2026-01-01T11:59:00Z",
                "office",
                "Service Control Manager",
                "System",
                "7045",
                "ServiceName",
                "Inventory",
                "ImagePath",
                f'"{exe}" --service',
            )
        ],
    )
    result = library.process_lineage(
        identifier, analysis=selected["index"], row_id=1, progress=lambda *_a, **_kw: None
    )
    assert [(item["family"], item["record"]["analysis"]) for item in result["context"]] == [
        ("Windows service", config["index"]),
    ]
    assert result["edges"] == []


def test_alert_clock_without_recorded_zone_is_not_verified():
    """Identical clock readings are not proof of one UTC instant without a known zone."""
    from fireblade.web.alert_evidence import comparable

    assert comparable("time", "2026-01-01T12:00:00", "2026-01-01T12:00:00Z", {}) is None
    assert comparable("time", "2026-01-01T13:00:00+01:00", "2026-01-01T12:00:00Z", {}) is True
