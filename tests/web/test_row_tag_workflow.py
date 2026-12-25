"""A quick tag follows the same source row through grouping, tracking and graph views."""

import pytest
from fastapi.testclient import TestClient

from fireblade.core import case_workspace as ws
from fireblade.web.server import create_app
from fireblade.web.service import Library


@pytest.fixture
def evidence(tmp_path):
    root = tmp_path / "cases"
    folder = tmp_path / "data"
    folder.mkdir()
    guid = "84a0f4bd-b4fe-4fd7-9e90-d57ed37e6122"
    (folder / "alert.csv").write_text(
        f"ProcessGuid,Timestamp,Message\n{guid},2026-10-12T12:15:00Z,DNS lookup\n"
        "local-id,,Other alert\n"
    )
    (folder / "endpoint.csv").write_text(f"ProcessGuid,Device_Name\n{guid},WK-14\n")
    library = Library(root)
    case = library.create_case("Row tags", "", "windows")["id"]
    library.import_source(case, folder, organization="files")
    index = next(
        item["index"] for item in library.case(case)["analyses"] if item["label"] == "alert.csv"
    )
    yield root, library, case, index
    library.close()


def test_mark_is_a_counted_group_and_source_backed_observation(evidence):
    root, lib, case, index = evidence
    lib.row_mark(case, index, 1, "H", "High", "")
    groups = lib.rows(case, index, groups=[-3])
    assert groups["rows"] == [["H", 1], ["Untagged", 1]]
    assert lib.rows(case, index, groups=[-3], path=["H"])["rows"][0][0] == 1
    assert {
        node["path"][0]
        for node in lib.rows(case, index, groups=[-3], expanded=True)["outline"]
        if node
    } == {"H", "Untagged"}
    with TestClient(create_app(root)) as client:
        base = f"/api/cases/{case}/tracking"
        [event] = client.get(base).json()["events"]
        assert event["tags"] == ["H"]
        assert event["time"] == "2026-10-12T12:15:00+00:00"
        assert event["machine"] == "WK-14"
        assert event["description"] == "DNS lookup"
        sources = event["field_sources"]
        assert sources["time"]["columns"] == ["Timestamp"]
        assert sources["description"]["columns"] == ["Message"]
        assert sources["machine"]["columns"] == ["Device_Name"]
        assert sources["machine"]["record"] != sources["time"]["record"]
        assert "ProcessGuid" in sources["machine"]["match"]
        assert client.get(base + "/graph?tag=H").json()["total"] == 1
        lib.row_mark(case, index, 1, "FP", "False positive", "H")
        assert client.get(base + "/graph?tag=H").json()["total"] == 0
        assert client.get(base + "/graph?tag=FP").json()["total"] == 1
        [event] = client.get(base + "?fp=true").json()["events"]
        assert event["verdict"] == "false_positive"
        event.update(tags=["FP", "Investigate"], description="Analyst explanation")
        assert client.post(base + "/events", json=event).is_success
        lib.row_mark(case, index, 1, "", "", "FP")
        [edited] = client.get(base + "?fp=true").json()["events"]
        assert edited["description"] == "Analyst explanation"
        assert "description" not in edited["field_sources"]
        assert edited["tags"] == ["Investigate"]
        assert lib.rows(case, index, groups=[-3])["rows"][0] == ["Investigate", 1]


def test_removing_last_quick_tag_preserves_an_action_link_to_the_observation(evidence):
    root, lib, case, index = evidence
    lib.row_mark(case, index, 1, "H", "High", "")
    with TestClient(create_app(root)) as client:
        base = f"/api/cases/{case}"
        [observation] = client.get(base + "/tracking").raise_for_status().json()["events"]
        response = client.post(
            base + "/actions",
            json={
                "title": "Review observation",
                "observation": observation["id"],
            },
        ).raise_for_status()
        lib.row_mark(case, index, 1, "", "", "H")
        assert response.json()["observation"] == observation["id"]
        retained = (
            client.get(base + "/tracking/events/" + observation["id"]).raise_for_status().json()
        )
        assert retained["tags"] == [] and retained["origin"] == observation["origin"]


def test_bulk_quick_tags_are_atomic_and_keep_source_links(evidence):
    root, lib, case, index = evidence
    lib.row_mark(case, index, 2, "L", "Low", "")
    recorded = lib._grid_session(case, index)["recorded_path"]
    targets = [{"row": 1, "expected": ""}, {"row": 2, "expected": "L"}]
    path = f"/api/cases/{case}/analyses/{index}/row-marks"
    payload = dict(rows=targets, code="H", label="High", recorded_path=recorded)
    with TestClient(create_app(root)) as client:
        invalid = dict(payload, rows=[targets[0], {"row": 3, "expected": ""}])
        stale = dict(payload, rows=[targets[0], {"row": 2, "expected": ""}])
        for attempt in (invalid, stale, dict(payload, recorded_path="some-other.csv")):
            assert client.post(path, json=attempt).status_code == 400
            marks = lib.rows(case, index)["row_marks"]
            assert {row: mark["code"] for row, mark in marks.items()} == {2: "L"}

        applied = client.post(path, json=payload).raise_for_status().json()
        assert {row: mark["code"] for row, mark in applied.items()} == {"1": "H", "2": "H"}
        assert lib.rows(case, index, groups=[-3])["rows"] == [["H", 2]]
        events = client.get(f"/api/cases/{case}/tracking").json()["events"]
        assert {event["origin"]["line"]: event["tags"] for event in events} == {1: ["H"], 2: ["H"]}
        assert next(e for e in events if e["origin"]["line"] == 1)["machine"] == "WK-14"

        clear = dict(
            payload, rows=[{"row": row, "expected": "H"} for row in (1, 2)], code="", label=""
        )
        assert client.post(path, json=clear).raise_for_status().json() == {"1": {}, "2": {}}
        assert lib.rows(case, index)["row_marks"] == {}


def test_pages_share_validated_tag_index_until_the_workspace_is_replaced(evidence, monkeypatch):
    import os

    _, lib, case, index = evidence
    folder = lib.library.folder(case)
    lib.row_mark(case, index, 1, "H", "High", "")
    reads = []
    load = ws.load

    def counted(folder):
        reads.append(folder)
        return load(folder)

    monkeypatch.setattr(ws, "load", counted)
    assert lib.rows(case, index)["row_marks"][1]["code"] == "H"
    assert lib.rows(case, index, groups=[-3])["rows"] == [["H", 1], ["Untagged", 1]]
    assert lib.rows(case, index, limit=1, offset=1)["row_marks"] == {}
    assert len(reads) == 1

    path = ws.path_of(folder)
    original = path.stat()
    lib.row_mark(case, index, 1, "V", "View", "H")
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    reads.clear()
    assert lib.rows(case, index)["row_marks"][1]["code"] == "V"
    assert lib.rows(case, index, groups=[-3])["rows"] == [["Untagged", 1], ["V", 1]]
    assert len(reads) == 1
    path.unlink()
    assert lib.rows(case, index)["row_marks"] == {}
    assert lib.rows(case, index, groups=[-3])["rows"] == [["Untagged", 2]]


def test_an_old_quick_mark_is_in_the_tagged_graph(evidence):
    root, lib, case, index = evidence
    folder = lib.library.folder(case)
    ref = lib._evidence_reference(case, lib._case_for(case, index), 2)
    ws.mutate(
        folder,
        lambda data: data.update(
            row_marks={
                ref["record"]: {
                    "2": {"code": "V", "label": "Verify", "machine": "", "file": "alert.csv"}
                }
            }
        ),
    )
    with TestClient(create_app(root)) as client:
        base = f"/api/cases/{case}/tracking"
        graph = client.get(base + "/graph?tag=V").json()
        assert graph["total"] == 1
        [node] = graph["nodes"]
        assert node["machine"] == ""
        assert node["time"] is None
        assert client.delete(base + "/events/" + node["id"]).is_success
        assert lib.rows(case, index)["row_marks"] == {}


def test_tag_colour_count_and_source_are_visible_in_browser(evidence):
    from _browser import browser_page, serving

    root, _, _, _ = evidence
    with serving(root) as base, browser_page(base, "Row tags") as page:
        page.set_default_timeout(5000)
        mark = page.locator('#body tr[data-row="1"] .markcell .cb')
        mark.click()
        page.get_by_role("button", name="Quick tag for row 1, High").wait_for()
        cell = page.locator('#body tr[data-row="1"] td[data-cell="0"]')
        assert cell.evaluate("el => getComputedStyle(el).backgroundColor") == "rgb(255, 235, 138)"
        page.get_by_role("button", name="Configure quick tags").click()
        page.get_by_label("H row colour", exact=True).fill("#aabbcc")
        page.get_by_label("H letter colour", exact=True).fill("#123456")
        page.click("#quick-marks-save")
        assert cell.evaluate("el => getComputedStyle(el).backgroundColor") == "rgb(170, 187, 204)"
        assert mark.evaluate("el => getComputedStyle(el).color") == "rgb(18, 52, 86)"
        page.locator("#head [data-bookmark-group]").drag_to(page.locator("#groupbar"))
        group = page.locator('#body tr[data-group="H"]')
        group.wait_for()
        assert group.locator(".group-count").inner_text() == "1"
        group.click()
        cell.click(button="right")
        page.click('#row-menu [data-act="track-row"]')
        page.locator("#tracking-modal.show").wait_for()
        assert page.locator("#track-machine").input_value() == "WK-14"
        link = page.get_by_role("link", name="Source for Machine")
        with page.expect_popup() as popup:
            link.click()
        proof = popup.value
        proof.locator(".field-evidence").filter(has_text="Device_Name").wait_for()
        assert "WK-14" in proof.locator(".field-evidence").inner_text()


def test_conflicting_correlations_and_bare_process_keys_remain_unknown(evidence):
    root, lib, case, index = evidence
    extra = root.parent / "conflict.csv"
    extra.write_text(
        "ProcessGuid,Machine,Timestamp\n84a0f4bd-b4fe-4fd7-9e90-d57ed37e6122,OTHER,2026-10-12T08:00:00Z\nlocal-id,PC2,2026-10-12T09:00:00Z\n"
    )
    lib.import_source(case, extra, organization="files")
    for row in (1, 2):
        lib.row_mark(case, index, row, "V", "Verify", "")
    with TestClient(create_app(root)) as client:
        events = client.get(f"/api/cases/{case}/tracking").json()["events"]
        assert all(not e["machine"] and "machine" not in e["field_sources"] for e in events)
        assert events[1]["time"] is None


@pytest.mark.parametrize("other_host", ["HOST-B", "host-a", ""])
def test_event_uuid_prefill_requires_compatible_recorded_hosts(tmp_path, other_host):
    app = create_app(tmp_path / "cases")
    event_uuid = "a1111111-1111-4111-8111-111111111111"
    selected = tmp_path / "selected.csv"
    selected.write_text(f"Computer,EventUuid,Description\nHOST-A,{event_uuid},Selected event\n")
    supplemental = tmp_path / "supplemental.csv"
    supplemental.write_text(
        "Computer,EventUuid,Timestamp,SourceIp,DestinationIp\n"
        f"{other_host},{event_uuid},2026-10-12T10:01:00Z,192.0.2.1,192.0.2.2\n"
    )
    with TestClient(app) as client:
        lib = app.state.library
        case = lib.create_case("Review event evidence", "", "windows")["id"]
        for source in (selected, supplemental):
            lib.import_source(case, source, organization="files")
        result = (
            client.get(f"/api/cases/{case}/tracking/row", params={"analysis": 0, "row": 1})
            .raise_for_status()
            .json()
        )

    suggestions, proofs = result["suggestions"], result["field_sources"]
    assert suggestions["machine"] == "HOST-A"
    expected = {
        "time": "2026-10-12T10:01:00+00:00",
        "source_ip": "192.0.2.1",
        "destination_ip": "192.0.2.2",
    }
    if other_host == "HOST-B":
        assert not (expected.keys() & suggestions.keys())
        assert not (expected.keys() & proofs.keys())
    else:
        assert {field: suggestions[field] for field in expected} == expected
        assert all(proofs[field]["file"].endswith("supplemental.csv") for field in expected)


def test_tag_uses_populated_clock_and_explicit_network_field(tmp_path):
    root = tmp_path / "cases"
    evidence = tmp_path / "rows.csv"
    evidence.write_text(
        "Timestamp,LastWriteTimeUtc,SourceIP,Message\n,2026-11-02T03:04:05,192.0.2.10,Test event\n"
    )
    lib = Library(root)
    try:
        case = lib.create_case("Clock fallback", "", "windows")["id"]
        lib.import_source(case, evidence, organization="files")
        lib.row_mark(case, 0, 1, "M", "Medium", "")
        [event] = ws.load(lib.library.folder(case))["evidence_events"]
        assert event["source_ip"] == "192.0.2.10"
        assert event["kind"] == "observation"
        assert event["time"] == "2026-11-02T03:04:05+00:00"
        assert event["field_sources"]["time"]["columns"] == ["LastWriteTimeUtc"]
        assert event["field_sources"]["source_ip"]["columns"] == ["SourceIP"]
    finally:
        lib.close()


def test_retag_rechecks_automatic_fields_when_evidence_changes(evidence):
    root, lib, case, index = evidence
    lib.row_mark(case, index, 1, "M", "Medium", "")
    conflicting = root.parent / "more.csv"
    conflicting.write_text("ProcessGuid,Machine\n84a0f4bd-b4fe-4fd7-9e90-d57ed37e6122,OTHER\n")
    lib.import_source(case, conflicting, organization="files")
    lib.row_mark(case, index, 1, "H", "High", "M")
    [event] = ws.load(lib.library.folder(case))["evidence_events"]
    assert event["machine"] == ""
    assert "machine" not in event["field_sources"]


def test_local_and_remote_ip_without_direction_do_not_claim_traffic_flow(tmp_path):
    root = tmp_path / "cases"
    evidence = tmp_path / "endpoints.csv"
    evidence.write_text("LocalIP,RemoteIP\n192.0.2.50,192.0.2.60\n")
    lib = Library(root)
    try:
        case = lib.create_case("Unspecified network direction", "", "windows")["id"]
        lib.import_source(case, evidence, organization="files")
        lib.row_mark(case, 0, 1, "H", "High", "")
        [event] = ws.load(lib.library.folder(case))["evidence_events"]
        assert not event["source_ip"] and not event["destination_ip"]
        assert event["kind"] == "observation"
    finally:
        lib.close()


def test_closed_sources_still_supply_proof_without_reopening_the_grid(evidence):
    root, lib, case, index = evidence
    endpoint = next(item for item in lib.case(case)["analyses"] if item["label"] == "endpoint.csv")
    lib.close_analysis(case, endpoint["index"])
    lib.row_mark(case, index, 1, "M", "Medium", "")
    [event] = ws.load(lib.library.folder(case))["evidence_events"]
    assert event["machine"] == "WK-14"
    source = event["field_sources"]["machine"]
    with TestClient(create_app(root)) as client:
        response = client.get(
            f"/api/cases/{case}/tracking/source",
            params={"record": source["record"], "line": source["line"]},
        )
        assert response.is_success, response.text
        proof = response.json()
        assert proof["values"][proof["columns"].index("Device_Name")] == "WK-14"
        assert proof["reference"]["record"] == source["record"]
    assert [a["label"] for a in lib.closed_analyses(case)["closed"]] == ["endpoint.csv"]


def test_closed_sources_still_count_towards_conflicting_host_evidence(evidence):
    root, lib, case, index = evidence
    other = root.parent / "conflicting.csv"
    other.write_text("ProcessGuid,Machine\n84a0f4bd-b4fe-4fd7-9e90-d57ed37e6122,OTHER\n")
    lib.import_source(case, other, organization="files")
    conflict = next(a for a in lib.case(case)["analyses"] if a["label"] == "conflicting.csv")
    lib.close_analysis(case, conflict["index"])
    lib.row_mark(case, index, 1, "H", "High", "")
    [event] = ws.load(lib.library.folder(case))["evidence_events"]
    assert not event["machine"]
    assert "machine" not in event["field_sources"]


def test_historical_quick_mark_on_closed_grid_recovers_citations(evidence):
    root, lib, case, index = evidence
    folder = lib.library.folder(case)
    ref = lib._evidence_reference(case, lib._case_for(case, index), 1)
    ws.mutate(
        folder,
        lambda data: data.update(
            row_marks={
                ref["record"]: {
                    "1": {"code": "V", "label": "Verify", "machine": "", "file": "alert.csv"}
                }
            }
        ),
    )
    lib.close_analysis(case, index)
    with TestClient(create_app(root)) as client:
        [event] = client.get(f"/api/cases/{case}/tracking").json()["events"]
        assert event["machine"] == "WK-14"
        assert event["field_sources"]["time"]["columns"] == ["Timestamp"]


def test_tag_uses_the_same_profile_clock_as_the_timeline(tmp_path):
    import csv

    from fireblade.core.profile_catalog import CATALOG

    columns = next(profile["signature"] for profile in CATALOG if profile["name"] == "PECmd")
    evidence = tmp_path / "prefetch.csv"
    with evidence.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerow(
            {"SourceCreated": "2023-02-01T04:05:06Z", "LastRun": "2026-04-04T06:07:08Z"}
        )
    lib = Library(tmp_path / "cases")
    try:
        case = lib.create_case("Clock choice", "", "windows")["id"]
        lib.import_source(case, evidence, organization="files")
        lib.apply_profile(case, 0)
        lib.row_mark(case, 0, 1, "H", "High", "")
        [event] = ws.load(lib.library.folder(case))["evidence_events"]
        assert event["time"].startswith("2023-02-01")
        assert "SourceCreated" in event["field_sources"]["time"]["columns"][0]
        assert "SourceCreated" in event["field_sources"]["time"]["columns"]
        proof = event["field_sources"]["time"]
        assert proof["inputs"]["SourceCreated"] == "2023-02-01T04:05:06Z"
        assert proof["conversion"]["column"] == "Fireblade_UTC_SourceCreated"
        assert proof["conversion"]["timezone"] == "UTC"
    finally:
        lib.close()


def test_retag_keeps_only_the_fields_the_analyst_overrode(evidence):
    root, lib, case, index = evidence
    lib.row_mark(case, index, 1, "H", "High", "")
    with TestClient(create_app(root)) as client:
        base = f"/api/cases/{case}/tracking"
        [event] = client.get(base).json()["events"]
        event.update(description="Analyst note", level="critical")
        assert client.post(base + "/events", json=event).is_success
        lib.row_mark(case, index, 1, "FP", "False positive", "H")
        [event] = client.get(base + "?fp=true").json()["events"]
        assert event["verdict"] == "false_positive"
        assert event["level"] == "critical" and event["description"] == "Analyst note"
        lib.row_mark(case, index, 1, "", "", "FP")
        [event] = client.get(base).json()["events"]
        assert event["verdict"] == "open" and event["level"] == "critical"
