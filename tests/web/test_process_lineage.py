"""An exact process pivot returns original evidence for each established relationship."""

import csv
import json
import time

import pytest
from fastapi.testclient import TestClient

from fireblade.web.server import create_app

ROOT = "00000000-0000-4000-8000-000000000001"
PARENT = "00000000-0000-4000-8000-000000000002"
CHILD = "00000000-0000-4000-8000-000000000003"
GRANDCHILD = "00000000-0000-4000-8000-000000000004"
ELSEWHERE = "00000000-0000-4000-8000-000000000005"
SYSMON = "Microsoft-Windows-Sysmon"
CREATION = (
    "UtcTime,Computer,Provider,EventID,ProcessGuid,ParentProcessGuid,Image,CommandLine,ProcessId"
)


@pytest.fixture
def workspace(tmp_path):
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library
        case = library.create_case("Lineage evidence", "", "windows")["id"]

        def add(name, fields, rows):
            path = tmp_path / name
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(fields.split(","))
                writer.writerows(rows)
            library.import_source(case, path, organization="files")
            return next(
                item["index"] for item in library.case(case)["analyses"] if item["label"] == name
            )

        yield client, library, case, add


def create(guid, parent, image, minute, *, host="NODE-01", provider=SYSMON, event="1"):
    return (
        f"2026-10-12T10:{minute:02d}:00Z",
        host,
        provider,
        event,
        guid,
        parent,
        image,
        f"{image} /sample",
        "42",
    )


def task(client, case, **params):
    response = client.post(
        f"/api/cases/{case}/tasks", json={"kind": "process-lineage", "params": params}
    )
    assert response.is_success, response.text
    job_url = f"/api/tasks/{response.json()['job']}"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        status = client.get(job_url).json()
        if status["status"] in {"done", "failed", "cancelled"}:
            assert status["status"] == "done", status
            return status
        time.sleep(0.03)
    pytest.fail(f"Lineage job did not finish: {status}")


def test_traces_exact_parent_ancestors_child_and_recorded_activity(workspace):
    client, _, case, add = workspace
    index = add(
        "launches.csv",
        CREATION,
        [
            create(ROOT, "", "root.exe", 0),
            create(PARENT, ROOT, "parent.exe", 1),
            create(CHILD, PARENT, "child.exe", 2),
            create(GRANDCHILD, CHILD, "grandchild.exe", 3),
            create(ELSEWHERE, ROOT, "sibling.exe", 4),
            create(PARENT, "", "unrelated.exe", 1, host="NODE-02"),
            create(PARENT, "", "untrusted.exe", 1, provider="other-provider"),
        ],
    )
    add(
        "network.csv",
        "Timestamp,DeviceName,ActionType,ProcessGuid,RemoteIP",
        [
            ("2026-10-12T10:02:30Z", "NODE-01", "ConnectionSuccess", CHILD, "192.0.2.10"),
            ("2026-10-12T09:00:00Z", "NODE-01", "ConnectionSuccess", CHILD, "192.0.2.11"),
            ("2026-10-12T10:02:30Z", "NODE-02", "ConnectionSuccess", CHILD, "192.0.2.12"),
        ],
    )
    run = task(client, case, analysis=index, row_id=3)
    result = run["result"]
    nodes = {node["id"]: node for node in result["nodes"]}
    assert result["anchor"]["label"] == "child.exe"
    assert result["node_id"] == result["anchor"]["id"] == result["summary"]["process_node_id"]
    assert result["summary"]["parent_status"] == "observed"
    assert {
        (nodes[e["source"]]["label"], nodes[e["target"]]["label"])
        for e in result["edges"]
        if e["relation"] == "parent_of"
    } == {
        ("root.exe", "parent.exe"),
        ("parent.exe", "child.exe"),
        ("child.exe", "grandchild.exe"),
    }
    [network] = [e for e in result["edges"] if e["relation"] == "same_process"]
    assert nodes[network["target"]]["detail"] == "192.0.2.10"
    assert all(
        edge["confidence"] == "observed" and len(edge["records"]) == 2 for edge in result["edges"]
    )
    assert result["candidates"] == []
    assert run["progress"]["phase"] == "done"
    assert run["progress"]["done"] == run["progress"]["total"] > 1
    assert run["progress"]["percent"] == 100
    assert any("1/2" in entry for entry in run["log"])


def test_distinct_creation_records_for_a_creator_identity_remain_ambiguous(workspace):
    client, _, case, add = workspace
    index = add(
        "launches.csv",
        CREATION,
        [
            create(PARENT, "", "first.exe", 0),
            create(CHILD, PARENT, "child.exe", 2),
        ],
    )
    add("second-collection.csv", CREATION, [create(PARENT, "", "different.exe", 1)])
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == "ambiguous"
    assert result["anchor"]["parent_guid"] == PARENT
    assert result["anchor"]["reference"]
    assert not any(edge["relation"] == "parent_of" for edge in result["edges"])
    assert result["candidates"] == []


def test_conflicting_creation_records_for_selected_process_do_not_select_a_lifetime(workspace):
    client, _, case, add = workspace
    index = add(
        "launches.csv",
        CREATION,
        [
            create(PARENT, "", "parent.exe", 0),
            create(CHILD, PARENT, "child.exe", 2),
            create(CHILD, ROOT, "different-child.exe", 3),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == "ambiguous"
    assert result["anchor"]["parent_guid"] == PARENT
    assert not any(edge["relation"] == "parent_of" for edge in result["edges"])


def test_pid_reuse_keeps_security_creator_fields_without_inventing_a_parent(workspace):
    client, _, case, add = workspace
    index = add(
        "windows-security.csv",
        "TimeCreated,Computer,Provider,EventId,NewProcessId,NewProcessName,CreatorProcessId,CreatorProcessName",
        [
            (
                "2026-10-12T10:00:00Z",
                "NODE-01",
                "Microsoft-Windows-Security-Auditing",
                4688,
                "0x2a",
                "original.exe",
                "0x1",
                "system.exe",
            ),
            (
                "2026-10-12T10:01:00Z",
                "NODE-01",
                "Microsoft-Windows-Security-Auditing",
                4688,
                "0x2a",
                "reused.exe",
                "0x1",
                "system.exe",
            ),
            (
                "2026-10-12T10:02:00Z",
                "NODE-01",
                "Microsoft-Windows-Security-Auditing",
                4688,
                "0x33",
                "child.exe",
                "0x2a",
                "reused.exe",
            ),
        ],
    )
    result = task(client, case, analysis=index, row_id=3)["result"]
    assert result["anchor"]["parent_pid"] == "0x2a"
    assert result["anchor"]["parent_image"] == "reused.exe"
    assert result["summary"]["parent_status"] == "no_identity"
    assert result["edges"] == result["candidates"] == []


def test_later_creator_does_not_establish_a_parent(workspace):
    client, _, case, add = workspace
    index = add(
        "late-parent.csv",
        CREATION,
        [
            create(CHILD, PARENT, "child.exe", 1),
            create(PARENT, "", "late.exe", 2),
        ],
    )
    result = task(client, case, analysis=index, row_id=1)["result"]
    assert result["summary"]["parent_status"] == "unresolved_time"
    assert result["anchor"]["parent_guid"] == PARENT
    assert result["edges"] == []


def test_activity_before_creation_does_not_inherit_the_later_process_tree(workspace):
    client, _, case, add = workspace
    add(
        "launches.csv",
        CREATION,
        [create(PARENT, "", "parent.exe", 0), create(CHILD, PARENT, "child.exe", 2)],
    )
    index = add(
        "older-activity.csv",
        "Timestamp,Host,ActionType,ProcessGuid,FileName",
        [
            ("2026-10-12T10:01:00Z", "NODE-01", "FileCreated", CHILD, "sample.txt"),
        ],
    )
    result = task(client, case, analysis=index, row_id=1)["result"]
    assert result["summary"]["parent_status"] == "unresolved_time"
    assert result["summary"]["process_node_id"] is None
    assert result["edges"] == []


def test_verified_copies_of_one_creation_do_not_make_its_identity_ambiguous(workspace):
    client, _, case, add = workspace
    parent = [create(PARENT, "", "parent.exe", 0)]
    add("source.csv", CREATION, parent)
    add("verified-copy.csv", CREATION, parent)
    index = add("child.csv", CREATION, [create(CHILD, PARENT, "child.exe", 1)])
    result = task(client, case, analysis=index, row_id=1)["result"]
    assert result["summary"]["parent_status"] == "observed"
    [edge] = result["edges"]
    assert len(edge["records"]) == 2
    assert "ParentProcessGuid" in edge["explanation"]
    assert edge["records"][0]["guid"] == PARENT


def test_malformed_event_data_does_not_hide_independent_structured_fields(workspace):
    client, _, case, add = workspace
    malformed = json.dumps({"EventData": {"Data": "not a named entry"}})
    index = add(
        "events.csv",
        CREATION + ",Payload",
        [
            (*create(PARENT, "", "parent.exe", 0), malformed),
            (*create(CHILD, PARENT, "child.exe", 1), malformed),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == "observed"
    assert result["anchor"]["parent_guid"] == PARENT


def test_recorded_termination_before_child_prevents_the_parent_link(workspace):
    client, _, case, add = workspace
    index = add(
        "launches.csv",
        CREATION,
        [
            create(PARENT, "", "parent.exe", 0),
            create(PARENT, "", "parent.exe", 1, event="5"),
            create(CHILD, PARENT, "child.exe", 2),
        ],
    )
    result = task(client, case, analysis=index, row_id=3)["result"]
    assert result["summary"]["parent_status"] == "unresolved_time"
    assert result["anchor"]["parent_guid"] == PARENT
    assert result["edges"] == []


def test_bounded_scan_does_not_certify_an_incompletely_checked_creator(workspace, monkeypatch):
    from fireblade.web import process_lineage

    client, _, case, add = workspace
    index = add(
        "launches.csv",
        CREATION,
        [
            create(PARENT, "", "parent.exe", 0),
            create(CHILD, PARENT, "child.exe", 2),
        ],
    )
    add("another-lifetime.csv", CREATION, [create(PARENT, "", "different.exe", 1)])
    monkeypatch.setattr(process_lineage, "MAX_CREATION_ROWS", 1)
    run = task(client, case, analysis=index, row_id=2)
    result = run["result"]
    assert result["summary"]["limited"]
    assert result["summary"]["scanned"] == 1
    assert result["edges"] == []
    assert run["progress"]["done"] == run["progress"]["total"] == 3


def test_uncitable_creation_cannot_make_an_otherwise_duplicate_identity_unique(
    workspace, monkeypatch
):
    from fireblade.web import grid_review

    client, _, case, add = workspace
    index = add(
        "launches.csv",
        CREATION,
        [create(PARENT, "", "parent.exe", 0), create(CHILD, PARENT, "child.exe", 2)],
    )
    add("uncitable.csv", CREATION, [create(PARENT, "", "different.exe", 1)])
    record_keys = grid_review.record_keys

    def refuse_missing_provenance(library, folder, analysis, rows):
        if analysis.info.get("path", "").endswith("uncitable.csv"):
            raise OSError("Source metadata missing")
        return record_keys(library, folder, analysis, rows)

    monkeypatch.setattr(grid_review, "record_keys", refuse_missing_provenance)
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["limited"]
    assert result["summary"]["parent_status"] != "observed"
    assert result["edges"] == []


def test_incompatible_provider_and_event_aliases_cannot_establish_creation(workspace):
    client, _, case, add = workspace
    index = add(
        "contradictory.csv",
        CREATION + ",Channel,EventCode",
        [
            (*create(PARENT, "", "parent.exe", 0), "Security", 3),
            (*create(CHILD, PARENT, "child.exe", 1), "Security", 3),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] != "observed"
    assert result["edges"] == []


@pytest.mark.parametrize(("pid", "image"), [("43", "parent.exe"), ("77", "different.exe")])
def test_recorded_parent_pid_and_image_can_veto_an_exact_identity_match(workspace, pid, image):
    client, _, case, add = workspace
    index = add(
        "contradictory-creator.csv",
        CREATION + ",ParentProcessId,ParentImage",
        [
            (*create(PARENT, "", "parent.exe", 0)[:-1], 77, "", ""),
            (*create(CHILD, PARENT, "child.exe", 1), pid, image),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == "ambiguous"
    assert result["anchor"]["parent_pid"] == pid
    assert result["edges"] == []


def test_lineage_uses_event_time_instead_of_the_analysis_display_clock(workspace):
    client, library, case, add = workspace
    index = add(
        "device-events.csv",
        "Timestamp,FileModifiedUtc,DeviceName,DeviceId,ActionType,ProcessUniqueId,InitiatingProcessUniqueId,FileName",
        [
            (
                "2026-10-12T10:02:00Z",
                "2026-10-12T10:00:00Z",
                "NODE-01",
                "device-a",
                "ProcessCreated",
                "uid-100",
                "",
                "parent.exe",
            ),
            (
                "2026-10-12T10:01:00Z",
                "2026-10-12T10:01:00Z",
                "NODE-01",
                "device-a",
                "ProcessCreated",
                "uid-200",
                "uid-100",
                "child.exe",
            ),
        ],
    )
    library._case_for(case, index).review_timestamps = [1]
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == "unresolved_time"
    assert result["edges"] == []


@pytest.mark.parametrize(
    "substitute", ("unrecognized_heading", "outside_event_data", "duplicate_json")
)
def test_unsupported_creator_fields_do_not_establish_a_parent(workspace, substitute):
    client, _, case, add = workspace
    parent = create(PARENT, "", "parent.exe", 0)
    child = create(CHILD, "", "child.exe", 2)
    if substitute == "unrecognized_heading":
        fields = CREATION.replace("ParentProcessGuid", "!Parent[Process]Guid?")
        child = create(CHILD, PARENT, "child.exe", 2)
    else:
        fields = CREATION + ",Payload"
        payload = (
            f'<Event><UserData><Data Name="ParentProcessGuid">{PARENT}</Data></UserData></Event>'
            if substitute == "outside_event_data"
            else f'{{"EventData":{{"Data":{{"ParentProcessGuid":"{ROOT}","ParentProcessGuid":"{PARENT}"}}}}}}'
        )
        parent = (*parent, "")
        child = (*child, payload)
    index = add("unsupported-fields.csv", fields, [parent, child])
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] != "observed"
    assert result["edges"] == []


def test_replaced_analysis_cannot_supply_a_verified_parent(workspace, tmp_path):
    from fireblade.core.engine import Case

    client, library, case, add = workspace
    index = add("child.csv", CREATION, [create(CHILD, PARENT, "child.exe", 2)])
    parent = add("parent.csv", CREATION, [create(PARENT, "", "parent.exe", 0)])
    details = next(item for item in library.case(case)["analyses"] if item["index"] == parent)
    handle = library._open.pop((case, parent), None)
    if handle:
        handle.close()
    replacement = tmp_path / "replacement.csv"
    replacement.write_text(CREATION + "\n" + ",".join(create(PARENT, "", "another.exe", 0)) + "\n")
    database = tmp_path / "replacement.timeline"
    changed = Case(database)
    try:
        changed.import_csv(replacement)
    finally:
        changed.close()
    database.replace(details["path"])
    result = task(client, case, analysis=index, row_id=1)["result"]
    assert result["summary"]["limited"]
    assert result["summary"]["parent_status"] != "observed"
    assert result["edges"] == []


def test_conflicting_pid_cannot_attach_same_process_activity(workspace):
    client, _, case, add = workspace
    process = add(
        "launches.csv",
        CREATION,
        [
            create(PARENT, "", "parent.exe", 0),
            create(CHILD, PARENT, "child.exe", 1),
        ],
    )
    activity = add(
        "file.csv",
        "Timestamp,Host,ActionType,ProcessGuid,ProcessId,FileName",
        [
            ("2026-10-12T10:02:00Z", "NODE-01", "FileCreated", CHILD, "0x2b", "sample.txt"),
        ],
    )
    graph = task(client, case, analysis=process, row_id=2)["result"]
    assert [edge["relation"] for edge in graph["edges"]] == ["parent_of"]
    pivot = task(client, case, analysis=activity, row_id=1)["result"]
    assert pivot["summary"]["parent_status"] == "ambiguous"
    assert pivot["edges"] == []


def test_structured_evtx_payload_and_source_reference_survive_relayout(workspace):
    client, library, case, add = workspace

    def payload(guid, parent, image, minute):
        fields = {
            "ProcessGuid": guid,
            "ParentProcessGuid": parent,
            "Image": image,
            "UtcTime": f"2026-10-12 10:{minute:02d}:00",
        }
        return json.dumps(
            {"EventData": {"Data": [{"@Name": k, "#text": v} for k, v in fields.items()]}}
        )

    index = add(
        "exported-event-log.csv",
        "TimeCreated,Computer,Provider,EventId,Payload",
        [
            ("2026-10-12 10:00:00", "NODE-01", SYSMON, 1, payload(PARENT, "", "parent.exe", 0)),
            ("2026-10-12 10:01:00", "NODE-01", SYSMON, 1, payload(CHILD, PARENT, "child.exe", 1)),
        ],
    )
    add(
        "different-log.csv",
        "Timestamp,Host,ActionType,ProcessGuid,FileName",
        [
            ("2026-10-12T10:02:00Z", "NODE-01", "FileCreated", CHILD, "sample.txt"),
        ],
    )
    first = task(client, case, analysis=index, row_id=2)["result"]
    assert first["summary"]["parent_status"] == "observed"
    library.reorganize(case, "combined")
    second = task(client, case, reference=first["anchor"]["reference"])["result"]
    assert second["summary"]["parent_status"] == "observed"
    assert first["anchor"]["reference"] == second["anchor"]["reference"]
    for node in second["nodes"]:
        response = client.get(f"/api/cases/{case}/tracking/source", params=node["reference"])
        assert response.is_success, response.text
        assert response.json()["reference"] == node["reference"]


def test_device_unique_ids_resolve_activity_to_the_correct_creation(workspace):
    client, _, case, add = workspace
    add(
        "device-process.csv",
        "Timestamp,DeviceName,DeviceId,ActionType,ProcessUniqueId,InitiatingProcessUniqueId,FileName",
        [
            (
                "2026-10-12T10:00:00Z",
                "NODE-01",
                "device-a",
                "ProcessCreated",
                "uid-100",
                "",
                "parent.exe",
            ),
            (
                "2026-10-12T10:01:00Z",
                "NODE-01",
                "device-a",
                "ProcessCreated",
                "uid-200",
                "uid-100",
                "child.exe",
            ),
            (
                "2026-10-12T10:00:00Z",
                "NODE-01",
                "device-b",
                "ProcessCreated",
                "uid-100",
                "",
                "unrelated.exe",
            ),
        ],
    )
    index = add(
        "device-network.csv",
        "Timestamp,DeviceName,DeviceId,ActionType,InitiatingProcessUniqueId,RemoteIP",
        [
            (
                "2026-10-12T10:02:00Z",
                "NODE-01",
                "device-a",
                "ConnectionSuccess",
                "uid-200",
                "192.0.2.10",
            ),
        ],
    )
    result = task(client, case, analysis=index, row_id=1)["result"]
    assert result["summary"]["parent_status"] == "observed"
    nodes = {node["id"]: node for node in result["nodes"]}
    assert nodes[result["summary"]["process_node_id"]]["label"] == "child.exe"
    assert result["anchor"]["kind"] == "activity"
    assert {node["label"] for node in nodes.values() if node["kind"] == "process"} == {
        "parent.exe",
        "child.exe",
    }


def test_measured_ids_and_numeric_positions_are_required(workspace):
    client, _, case, _ = workspace
    for params in (
        {"analysis": -1, "row_id": 1},
        {"analysis": 0, "row_id": True},
        {"analysis": 0, "row_id": 1.5},
    ):
        response = client.post(
            f"/api/cases/{case}/tasks", json={"kind": "process-lineage", "params": params}
        )
        assert response.status_code == 400


def test_flattened_windows_event_json_links_only_named_eventdata(workspace):
    client, library, case, add = workspace
    events = [
        {
            "Event": {
                "System": {
                    "Computer": "WK-01",
                    "Channel": "Microsoft-Windows-Sysmon/Operational",
                    "EventID": 1,
                    "TimeCreated": {"@SystemTime": f"2026-10-12T10:0{row}:00Z"},
                    "Execution": {"@ProcessID": 9000},
                },
                "EventData": {
                    "ProcessGuid": guid,
                    "ParentProcessGuid": parent,
                    "Image": image,
                    "ProcessId": pid,
                },
                "UserData": {"ParentImage": "unrelated.exe"},
            }
        }
        for row, (guid, parent, image, pid) in enumerate(
            [(PARENT, "", "parent.exe", 100), (CHILD, PARENT, "child.exe", 200)]
        )
    ]
    name = "windows-events.json"
    path = library.library.folder(case).parent / name
    path.write_text(json.dumps(events))
    library.import_source(case, path, organization="files")
    [entry] = library.case(case)["analyses"]
    result = task(client, case, analysis=entry["index"], row_id=2)["result"]
    assert result["summary"]["parent_status"] == "observed"
    assert result["anchor"]["pid"] == "200"
    assert result["anchor"]["parent_image"] == ""
    assert [r["row"] for r in result["edges"][0]["records"]] == [1, 2]


@pytest.mark.parametrize("as_json", [True, False], ids=["json-details", "verbose-profile"])
def test_hayabusa_fields_show_reported_launcher_and_its_source(workspace, as_json):
    client, _, case, add = workspace
    fields = {"Proc": "child.exe", "PID": "44", "ParentProc": "console.exe", "ParentPID": "42"}
    details = (
        json.dumps(fields)
        if as_json
        else " ¦ ".join(f"{key}: {value}" for key, value in fields.items())
    )
    index = add(
        "hayabusa.csv",
        "Timestamp,RuleTitle,Level,Computer,Channel,EventID,RecordID,Details,ExtraFieldInfo",
        [
            (
                "2026-10-12T10:01:00Z",
                "Process Creation",
                "low",
                "WK-01",
                "Sysmon",
                1,
                3,
                details,
                "-",
            )
        ],
    )
    result = task(client, case, analysis=index, row_id=1)["result"]
    assert result["anchor"]["label"] == "child.exe"
    assert result["anchor"]["parent_image"] == "console.exe"
    assert result["anchor"]["parent_pid"] == "42"
    assert result["anchor"]["reference"]["line"] == 1
    assert result["edges"] == []


def test_native_security_fields_suggest_one_earlier_same_host_process_by_pid(workspace):
    client, _, case, add = workspace
    fields = (
        "Timestamp,Computer,Channel,EventID,NewProcessId,NewProcessName,ProcessId,ParentProcessName"
    )
    index = add(
        "security.csv",
        fields,
        [
            ("2026-10-12T10:00:00Z", "WK-02", "Sec", 4688, 42, "elsewhere.exe", 4, "system.exe"),
            ("2026-10-12T10:01:00Z", "WK-01", "Sec", 4688, 42, "console.exe", 4, "system.exe"),
            ("2026-10-12T10:02:00Z", "WK-01", "Sec", 4688, 99, "child.exe", "0x2a", "console.exe"),
            ("2026-10-12T10:03:00Z", "WK-01", "Sec", 4688, 42, "later.exe", 4, "system.exe"),
        ],
    )
    result = task(client, case, analysis=index, row_id=3)["result"]
    assert result["anchor"]["pid"] == "99"
    assert result["anchor"]["parent_pid"] == "0x2a"
    assert result["edges"] == []
    [lead] = result["candidates"]
    assert lead["confidence"] == "candidate" and lead["record"]["reference"]["line"] == 2


@pytest.mark.parametrize(
    "termination,stamp,child_host",
    [
        (True, "2026-10-12T10:00:00Z", "WK-01"),
        (False, "2026-10-12T10:02:00Z", "WK-01"),
        (False, "2026-10-12T10:01:00", "WK-01"),
        (False, "2026-10-12T10:00:00Z", ""),
    ],
)
def test_pid_candidate_requires_an_earlier_live_process_and_scoped_clock(
    workspace, termination, stamp, child_host
):
    client, _, case, add = workspace
    fields = (
        "TimeCreated,Computer,Channel,EventId,NewProcessId,NewProcessName,ProcessId,ProcessName"
    )
    rows = [(stamp, "WK-01", "Security", 4688, "0x2a", "parent.exe", "0x4", "")]
    if termination:
        rows.append(
            ("2026-10-12T10:01:00Z", "WK-01", "Security", 4689, "", "", "0x2a", "parent.exe")
        )
    rows.append(
        ("2026-10-12T10:02:00Z", child_host, "Security", 4688, "0x55", "child.exe", "0x2a", "")
    )
    index = add("security.csv", fields, rows)
    result = task(client, case, analysis=index, row_id=len(rows))["result"]
    assert result["anchor"]["pid"] == "0x55" and result["anchor"]["parent_pid"] == "0x2a"
    assert result["edges"] == result["candidates"] == []


def test_hayabusa_flattened_detail_fields_link_explicit_guids_with_matching_clocks(workspace):
    client, _, case, add = workspace
    index = add(
        "hayabusa-json.csv",
        "Timestamp,RuleTitle,Computer,Channel,EventID,RecordID,Details.Proc,Details.PID,ExtraFieldInfo.ProcessGuid,Details.ParentPGUID",
        [
            (
                "2026-10-12T10:00:00Z",
                "Start",
                "WK-01",
                "Sysmon",
                1,
                21,
                "parent.exe",
                100,
                PARENT,
                "",
            ),
            (
                "2026-10-12T10:01:00Z",
                "Start",
                "WK-01",
                "Sysmon",
                1,
                22,
                "child.exe",
                200,
                CHILD,
                PARENT,
            ),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == "observed"
    assert result["edges"][0]["records"][0]["label"] == "parent.exe"


def test_named_eventdata_array_fields_are_paired_by_their_json_index(workspace):
    client, _, case, add = workspace
    index = add(
        "windows-event-array.csv",
        "TimeCreated,Computer,Channel,EventID,Event.EventData.Data[0].@Name,Event.EventData.Data[1].#text,Event.EventData.Data[1].@Name,Event.EventData.Data[0].#text",
        [
            (
                "2026-10-12T10:00:00Z",
                "WK-01",
                "Sysmon",
                1,
                "ProcessGuid",
                "",
                "ParentProcessGuid",
                PARENT,
            ),
            (
                "2026-10-12T10:01:00Z",
                "WK-01",
                "Sysmon",
                1,
                "ParentProcessGuid",
                CHILD,
                "ProcessGuid",
                PARENT,
            ),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == "observed"
    assert result["edges"][0]["records"][0]["guid"] == PARENT


def test_hayabusa_aggregate_cannot_claim_a_single_source_process(workspace):
    client, _, case, add = workspace
    index = add(
        "aggregate.csv",
        CREATION + ",RuleTitle,RecordID",
        [
            (*create(PARENT, "", "parent.exe", 0), "Create", "10"),
            (*create(CHILD, PARENT, "child.exe", 1), "Multiple starts", "11 ¦ 12"),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["edges"] == result["candidates"] == []


def test_child_creation_can_identify_its_creator_even_when_its_own_guid_is_absent(workspace):
    client, _, case, add = workspace
    index = add(
        "partial-sysmon.csv",
        CREATION,
        [
            create(PARENT, "", "parent.exe", 0),
            create("", PARENT, "child.exe", 2),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == "observed"
    [link] = result["edges"]
    assert link["relation"] == "parent_of"
    assert [row["row"] for row in link["records"]] == [1, 2]


def test_generic_process_export_preserves_reported_parent_but_never_draws_a_launch(workspace):
    client, _, case, add = workspace
    index = add(
        "process-export.csv",
        "Host,Timestamp,Process,PID,Parent,PPID,Command",
        [
            (
                "WK-01",
                "2026-10-12T10:00:00Z",
                "terminal",
                "18",
                "login",
                "10",
                "/bin/terminal --local",
            ),
        ],
    )
    result = task(client, case, analysis=index, row_id=1)["result"]
    assert result["anchor"]["label"] == "terminal"
    assert result["anchor"]["parent_image"] == "login" and result["anchor"]["parent_pid"] == "10"
    assert result["edges"] == result["candidates"] == []


def test_evtxecmd_writer_pid_is_separate_from_mapped_sysmon_process_ids(workspace):
    client, _, case, add = workspace
    fields = "RecordNumber,EventRecordId,TimeCreated,Computer,EventId,Channel,ProcessId,ThreadId,ChunkNumber,PayloadData1,PayloadData4,PayloadData5,ExecutableInfo"
    index = add(
        "evtxecmd.csv",
        fields,
        [
            (
                1,
                21,
                "2026-10-12T10:00:00Z",
                "WK-01",
                1,
                "Sysmon",
                800,
                4,
                0,
                f"ProcessID: 120, ProcessGUID: {{{PARENT}}}",
                "",
                "",
                "console.exe",
            ),
            (
                2,
                22,
                "2026-10-12T10:01:00Z",
                "WK-01",
                1,
                "Sysmon",
                800,
                4,
                0,
                f"ProcessID: 124, ProcessGUID: {{{CHILD}}}",
                "ParentProcess: console.exe",
                f"ParentProcessID: 120, ParentProcessGUID: {{{PARENT}}}",
                "child.exe --inventory",
            ),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["anchor"]["pid"] == "124"
    assert (
        result["anchor"]["parent_pid"] == "120"
        and result["anchor"]["parent_image"] == "console.exe"
    )
    assert result["summary"]["parent_status"] == "observed"


@pytest.mark.parametrize("with_payload", [False, True])
def test_evtxecmd_security_does_not_use_the_event_writer_as_the_creator(workspace, with_payload):
    client, _, case, add = workspace
    fields = "RecordNumber,EventRecordId,TimeCreated,Computer,EventId,Channel,ProcessId,ThreadId,ChunkNumber,PayloadData1,PayloadData2,PayloadData3,Payload"

    def mapped(row, minute, child, creator):
        payload = (
            {"EventData": {"NewProcessId": child, "ProcessId": creator}} if with_payload else None
        )
        return (
            row,
            row,
            f"2026-10-12T10:0{minute}:00Z",
            "WK-01",
            4688,
            "Security",
            800,
            4,
            0,
            "Parent process: ",
            f"PID: {child}",
            f"Parent PID: {creator}",
            json.dumps(payload) if payload else "",
        )

    index = add(
        "security-evtxecmd.csv", fields, [mapped(1, 0, "0x30", "0x4"), mapped(2, 1, "0x40", "0x30")]
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["anchor"]["parent_pid"] == "0x30"
    assert result["anchor"]["pid"] == "0x40"
    assert not result["edges"]
    assert result["candidates"][0]["record"]["reference"]["line"] == 1


@pytest.mark.parametrize("ambiguous", [False, True])
def test_hayabusa_default_sysmon_profile_checks_the_complete_label_sequence(workspace, ambiguous):
    client, _, case, add = workspace

    def rendered(proc, pid, guid, parent_pid, parent_guid):
        return " ¦ ".join(
            f"{key}: {value}"
            for key, value in [
                ("Cmdline", proc),
                ("Proc", proc),
                ("User", "analyst"),
                ("ParentCmdline", "console.exe"),
                ("LID", "1"),
                ("LGUID", ROOT),
                ("PID", pid),
                ("PGUID", guid),
                ("ParentPID", parent_pid),
                ("ParentPGUID", parent_guid),
                ("Description", "-"),
                ("Product", "-"),
                ("Company", "-"),
                ("Hashes", "-"),
            ]
        )

    details = rendered("child.exe", 200, CHILD, 100, PARENT)
    if ambiguous:
        details = details.replace("Cmdline: child.exe", f"Cmdline: child.exe ¦ ParentPGUID: {ROOT}")
    index = add(
        "default-details.csv",
        "Timestamp,RuleTitle,Channel,EventID,Computer,RecordID,Details",
        [
            (
                "2026-10-12T10:00:00Z",
                "Start",
                "Sysmon",
                1,
                "WK-01",
                1,
                rendered("console.exe", 100, PARENT, 4, ROOT),
            ),
            ("2026-10-12T10:01:00Z", "Start", "Sysmon", 1, "WK-01", 2, details),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["anchor"]["parent_command"] == "console.exe"
    assert bool(result["edges"]) is (not ambiguous)


def test_catscale_process_snapshot_keeps_its_reported_pid_and_command(workspace):
    client, _, case, add = workspace
    index = add(
        "processes.csv",
        "Hôte,Type,Horodatage,PID,PPID,Commande",
        [
            ("node", "Processes", "10:00", "42", "1", "/usr/bin/python app.py --flag"),
        ],
    )
    result = task(client, case, analysis=index, row_id=1)["result"]
    assert result["anchor"]["host"] == "node"
    assert result["anchor"]["parent_pid"] == "1"
    assert result["anchor"]["command"] == "/usr/bin/python app.py --flag"
    assert "snapshot" in result["summary"]["parent_explanation"].lower()
    assert result["edges"] == result["candidates"] == []


def test_conflicting_full_paths_on_different_volumes_veto_a_pid_candidate(workspace):
    client, _, case, add = workspace
    index = add(
        "security-paths.csv",
        "Timestamp,Computer,Channel,EventID,NewProcessId,NewProcessName,ProcessId,ParentProcessName",
        [
            (
                "2026-10-12T10:00:00Z",
                "WK-01",
                "Security",
                4688,
                42,
                r"C:\Windows\parent.exe",
                4,
                "",
            ),
            (
                "2026-10-12T10:01:00Z",
                "WK-01",
                "Security",
                4688,
                99,
                "child.exe",
                42,
                r"D:\Temp\parent.exe",
            ),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["edges"] == result["candidates"] == []


def test_snapshot_recovers_reported_launcher_from_an_independent_audit_row(workspace, tmp_path):
    client, library, case, add = workspace
    index = add(
        "processes.csv",
        "Timestamp,Computer,Channel,EventID,NewProcessId,NewProcessName,ProcessId,ParentProcessName",
        [
            ("2026-10-12T10:00:00Z", "WK-01", "Security", 4688, 77, "shell.exe", 4, ""),
            ("2026-10-12T10:01:00Z", "WK-01", "Security", 4688, 42, "child.exe", 77, "shell.exe"),
        ],
    )
    source = tmp_path / "volatile.txt"
    source.write_text(
        "CSName\tCaptureTimeUtc\tProcessId\tExecutablePath\tParentProcessId\n"
        "wk-01\t2026-10-12T10:02:00\t0x2a\tC:\\Tools\\CHILD.EXE\t\n"
    )
    library.import_source(case, source)
    snapshot = next(item for item in library.case(case)["analyses"] if item["index"] != index)
    result = task(client, case, analysis=snapshot["index"], row_id=2)["result"]
    assert result["anchor"]["parent_pid"] == ""
    assert result["anchor"]["image"] == r"C:\Tools\CHILD.EXE"
    assert result["edges"] == []
    [report] = result["parent_reports"]
    assert report["confidence"] == "correlated"
    assert report["record"]["analysis"] == index and report["record"]["reference"]["line"] == 2
    [candidate] = result["candidates"]
    assert candidate["record"]["image"] == "shell.exe"
    assert [row["reference"]["line"] for row in candidate["records"]] == [1, 2, 2]
    assert source.read_text().endswith("CHILD.EXE\t\n")


@pytest.mark.parametrize(
    "obstacle", ["reused", "ended", "wrong_host", "naive", "different_path", "late"]
)
def test_snapshot_parent_report_requires_one_compatible_lifetime(workspace, obstacle):
    client, _, case, add = workspace
    stamp = "2026-10-12T10:01:00Z"
    rows = [(stamp, "WK-01", "Security", 4688, 42, r"C:\Tools\child.exe", 77, "shell.exe")]
    if obstacle == "reused":
        rows.insert(
            0, ("2026-10-12T10:00:00Z", "WK-01", "Security", 4688, 42, "older.exe", 4, "system")
        )
    if obstacle == "ended":
        rows.append(("2026-10-12T10:01:30Z", "WK-01", "Security", 4689, "", "", 42, ""))
    add(
        "audit.csv",
        "Timestamp,Computer,Channel,EventID,NewProcessId,NewProcessName,ProcessId,ParentProcessName",
        rows,
    )
    snapshot = add(
        "snapshot.csv",
        "CaptureTimeUtc,Timestamp,Computer,ProcessName,ProcessId,ParentProcessId",
        [
            (
                "",
                "2026-10-12T10:02:00"
                if obstacle == "naive"
                else "2026-10-12T10:00:00Z"
                if obstacle == "late"
                else "2026-10-12T10:02:00Z",
                "WK-02" if obstacle == "wrong_host" else "WK-01",
                r"D:\Temp\child.exe" if obstacle == "different_path" else "child.exe",
                42,
                "",
            )
        ],
    )
    result = task(client, case, analysis=snapshot, row_id=1)["result"]
    assert result.get("parent_reports", []) == result["edges"] == result["candidates"] == []


def test_creation_with_empty_parent_recovers_only_a_matching_start_report(workspace):
    client, _, case, add = workspace
    anchor = add("sysmon.csv", CREATION, [create(CHILD, "", r"C:\BIN\run.exe", 1)])
    audit = add(
        "audit.csv",
        "Timestamp,Computer,Channel,EventID,NewProcessId,NewProcessName,ProcessId,ParentProcessName",
        [
            (
                "2026-10-12T11:01:00+01:00",
                "node-01",
                "Security",
                4688,
                "0x2a",
                r"c:\bin\RUN.exe",
                77,
                "shell.exe",
            )
        ],
    )
    result = task(client, case, analysis=anchor, row_id=1)["result"]
    [report] = result["parent_reports"]
    assert report["record"]["parent_image"] == "shell.exe"
    assert report["record"]["analysis"] == audit and report["record"]["reference"]["line"] == 1
    assert result["anchor"]["parent_image"] == ""
    assert result["edges"] == []


def test_activity_and_configurations_provide_cited_image_context_only(workspace):
    client, _, case, add = workspace
    selected = add(
        "launch.csv", CREATION, [create(CHILD, "", r"C:\Program Files\Agent\agent.exe", 1)]
    )
    srum = add(
        "srum.csv",
        "Timestamp,ExeInfo,AppId,Sid",
        [("2026-10-12T11:00:00Z", r"C:\Program Files\Agent\agent.exe", 42, "S-1-5-18")],
    )
    service = add(
        "services.csv",
        "Computer,ServiceName,PathName,Description",
        [
            (
                "NODE-01",
                "Example",
                r'"C:\Program Files\Agent\agent.exe" --service',
                "Inventory service",
            ),
            ("NODE-02", "OtherHost", r'"C:\Program Files\Agent\agent.exe" --service', ""),
            ("NODE-01", "OtherVolume", r'"D:\Program Files\Agent\agent.exe" --service', ""),
        ],
    )
    schedule = add(
        "scheduled.csv",
        "HostName,TaskName,Task To Run",
        [
            ("node-01", "Nightly", r'"C:\Program Files\Agent\agent.exe" --daily'),
            ("node-01", "Report", r'cmd.exe /c echo "C:\Program Files\Agent\agent.exe"'),
        ],
    )
    result = task(client, case, analysis=selected, row_id=1)["result"]
    assert result["edges"] == result["candidates"] == []
    contexts = {
        (row["family"], row["record"]["analysis"], row["record"]["reference"]["line"]): row
        for row in result["context"]
    }
    assert set(contexts) == {
        ("SRUM", srum, 1),
        ("Windows service", service, 1),
        ("Scheduled task", schedule, 1),
    }
    assert contexts["SRUM", srum, 1]["host_status"] == "unknown"
    assert all(record["confidence"] == "context" for record in contexts.values())


def test_snapshot_parent_pid_can_be_located_in_the_same_capture(workspace):
    client, _, case, add = workspace
    index = add(
        "ps.csv",
        "Host,CaptureTimeUtc,PID,PPID,ProcessName",
        [
            ("PC", "2026-10-12T10:02:00", 77, 4, "shell.exe"),
            ("PC", "2026-10-12T10:02:00", 42, 77, "child.exe"),
        ],
    )
    add(
        "other-capture.csv",
        "Host,CaptureTimeUtc,PID,PPID,ProcessName",
        [
            ("PC", "2026-10-12T10:03:00", 77, 4, "other.exe"),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    [lead] = result["candidates"]
    assert lead["basis"] == "same_snapshot"
    assert lead["record"]["analysis"] == index and lead["record"]["reference"]["line"] == 1
    assert result["edges"] == []


def test_endpoint_ids_keep_the_creating_and_initiating_pids_distinct(workspace):
    client, _, case, add = workspace
    index = add(
        "device.csv",
        "Timestamp,DeviceName,DeviceId,ActionType,ProcessUniqueId,FileName,ProcessId,InitiatingProcessUniqueId,InitiatingProcessFileName,InitiatingProcessId,EPID",
        [
            (
                "2026-10-12T10:00:00Z",
                "pc",
                "device1",
                "ProcessCreated",
                "start-1",
                "shell.exe",
                77,
                "",
                "",
                4,
                "sensor-1",
            ),
            (
                "2026-10-12T10:01:00Z",
                "pc",
                "device1",
                "ProcessCreated",
                "start-2",
                "child.exe",
                42,
                "start-1",
                "shell.exe",
                77,
                "sensor-2",
            ),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["anchor"]["pid"] == "42" and result["anchor"]["parent_pid"] == "77"
    assert result["anchor"]["epid"] == "sensor-2"
    assert result["summary"]["parent_status"] == "observed"
    assert result["edges"][0]["records"][0]["reference"]["line"] == 1


def test_wmi_property_blocks_preserve_the_original_parent_field_line(workspace, tmp_path):
    client, library, case, add = workspace
    index = add("event.csv", CREATION, [create(CHILD, "", r"C:\Tools\child.exe", 1)])
    source = tmp_path / "process-list.txt"
    source.write_text(
        "CSName=NODE-01\nCreationDate=20261012110100.000000+060\n"
        "ExecutablePath=C:\\Tools\\child.exe\nProcessId=42\nParentProcessId=77\n\n"
        "CSName=NODE-02\nExecutablePath=C:\\Tools\\other.exe\nProcessId=42\nParentProcessId=88\n"
    )
    library.import_source(case, source)
    result = task(client, case, analysis=index, row_id=1)["result"]
    [report] = result["parent_reports"]
    record = report["record"]
    assert record["parent_pid"] == "77" and record["source_span"] == [1, 5]
    assert record["reference"]["line"] == 4 and record["parent_reference"]["line"] == 5
    proof = client.get(
        f"/api/cases/{case}/tracking/source", params=record["parent_reference"]
    ).json()
    assert proof["row_id"] == 5
    raw = task(client, case, reference=record["parent_reference"])["result"]
    assert (
        raw["anchor"]["reference"]["line"] == 5 and raw["anchor"]["image"] == r"C:\Tools\child.exe"
    )
    assert raw["anchor"]["host"] == "NODE-01"
    assert result["edges"] == []


def test_srum_anchor_can_inspect_full_path_launches_without_claiming_an_instance(workspace):
    client, _, case, add = workspace
    launch = add(
        "starts.csv",
        CREATION,
        [
            create(CHILD, "", r"C:\Tools\child.exe", 1),
            create(ROOT, "", r"D:\Temp\child.exe", 1),
        ],
    )
    selected = add(
        "srum.csv",
        "SRUM_Table,Timestamp,Application,User",
        [
            ("AppResourceUseInfo", "2026-10-12T10:15:00Z", r"C:\Tools\CHILD.EXE", "LOCAL SYSTEM"),
        ],
    )
    result = task(client, case, analysis=selected, row_id=1)["result"]
    [context] = result["context"]
    assert (context["family"], context["confidence"], context["host_status"]) == (
        "Process creation",
        "context",
        "unknown",
    )
    assert context["record"]["analysis"] == launch and context["record"]["reference"]["line"] == 1
    assert result["edges"] == result["parent_reports"] == result["candidates"] == []


def test_snapshot_start_must_agree_with_the_pid_history_at_capture(workspace):
    client, _, case, add = workspace
    add(
        "audit.csv",
        "Timestamp,Computer,Channel,EventID,NewProcessId,NewProcessName,ProcessId,ParentProcessName",
        [
            ("2026-10-12T10:00:00Z", "pc", "Security", 4688, 42, "child.exe", 77, "shell.exe"),
            ("2026-10-12T10:01:00Z", "pc", "Security", 4688, 42, "new.exe", 88, "other.exe"),
        ],
    )
    selected = add(
        "snapshot.csv",
        "Host,CaptureTimeUtc,StartTimeUtc,ProcessId,ProcessName",
        [("pc", "2026-10-12T10:02:00", "2026-10-12T10:00:00", 42, "child.exe")],
    )
    result = task(client, case, analysis=selected, row_id=1)["result"]
    assert result["parent_reports"] == result["candidates"] == result["edges"] == []


def test_correlated_childs_parent_guid_resolves_the_launchers_source(workspace):
    _, library, case, add = workspace
    index = add(
        "sysmon.csv",
        CREATION,
        [
            (*create(PARENT, "", r"C:\Windows\shell.exe", 0)[:-1], 77),
            create(CHILD, PARENT, r"C:\Tools\child.exe", 1),
        ],
    )
    selected = add(
        "snapshot.csv",
        "Host,CaptureTimeUtc,PID,ProcessName",
        [("NODE-01", "2026-10-12T10:02:00", 42, "child.exe")],
    )
    progress = []
    result = library.process_lineage(
        case, analysis=selected, row_id=1, progress=lambda _message, **stats: progress.append(stats)
    )
    amounts = [stage["done"] for stage in progress]
    percentages = [stage["percent"] for stage in progress if stage.get("percent") is not None]
    assert amounts == sorted(amounts)
    assert percentages == sorted(percentages) and percentages[-1] == 100
    [lead] = result["candidates"]
    assert lead["basis"] == "reported_identity" and lead["confidence"] == "candidate"
    assert lead["record"]["image"] == r"C:\Windows\shell.exe"
    assert [(row["analysis"], row["reference"]["line"]) for row in lead["records"]] == [
        (index, 1),
        (index, 2),
        (selected, 1),
    ]
    assert result["edges"] == []


def test_generic_filename_and_pid_do_not_identify_a_process_snapshot(workspace):
    client, _, case, add = workspace
    add(
        "audit.csv",
        "Timestamp,Computer,Channel,EventID,NewProcessId,NewProcessName,ProcessId,ParentProcessName",
        [("2026-10-12T10:00:00Z", "pc", "Security", 4688, 42, "child.exe", 77, "shell.exe")],
    )
    index = add(
        "files.csv",
        "Timestamp,Host,PID,FileName",
        [("2026-10-12T10:01:00Z", "pc", 42, "child.exe")],
    )
    result = task(client, case, analysis=index, row_id=1)["result"]
    assert result["edges"] == result["parent_reports"] == result["candidates"] == []


def test_windows_installation_events_keep_configuration_separate_from_launches(workspace):
    client, _, case, add = workspace
    exe = r"C:\Program Files\Example\agent.exe"
    selected = add("launches.csv", CREATION, [create(CHILD, "", exe, 1)])
    schedule = f'<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Actions><Exec><Command>{exe}</Command></Exec></Actions></Task>'
    index = add(
        "configuration-events.csv",
        "TimeCreated,Computer,Provider,Channel,EventID,EventData",
        [
            (
                "2026-10-12T10:00:00Z",
                "NODE-01",
                "Service Control Manager",
                "System",
                7045,
                json.dumps({"ServiceName": "Inventory", "ImagePath": f'"{exe}" --service'}),
            ),
            (
                "2026-10-12T10:00:00Z",
                "NODE-01",
                "Microsoft-Windows-Security-Auditing",
                "Security",
                4698,
                json.dumps({"TaskName": "Inventory task", "TaskContent": schedule}),
            ),
            (
                "2026-10-12T10:00:00Z",
                "NODE-01",
                "Other provider",
                "Other channel",
                4698,
                json.dumps({"TaskName": "Untrusted", "TaskContent": schedule}),
            ),
        ],
    )
    result = task(client, case, analysis=selected, row_id=1)["result"]
    assert {
        (item["family"], item["record"]["analysis"], item["record"]["reference"]["line"])
        for item in result["context"]
    } == {("Windows service", index, 1), ("Scheduled task", index, 2)}
    assert result["edges"] == result["candidates"] == []


def test_snapshot_parent_must_record_a_capture_clock_to_place_it_in_same_snapshot(workspace):
    client, _, case, add = workspace
    index = add(
        "ps.csv",
        "Host,CaptureTimeUtc,StartTimeUtc,PID,PPID,ProcessName",
        [
            ("PC", "", "2026-10-12T10:02:00", 77, 4, "shell.exe"),
            ("PC", "2026-10-12T10:02:00", "", 42, 77, "child.exe"),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["candidates"] == result["edges"] == []


@pytest.mark.parametrize("alias_source", ["column", "eventdata"])
def test_disagreeing_parent_paths_veto_exact_guid_even_with_the_same_basename(
    workspace, alias_source
):
    client, _, case, add = workspace
    first = r"C:\Windows\parent.exe"
    second = r"D:\Temp\PARENT.exe"
    field = "ParentProcessName" if alias_source == "column" else "EventData"
    alias = second if alias_source == "column" else json.dumps({"ParentImage": second})
    index = add(
        "aliases.csv",
        CREATION + ",ParentImage," + field,
        [
            (*create(PARENT, "", first, 0), "", ""),
            (*create(CHILD, PARENT, "child.exe", 1), first, alias),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == "ambiguous"
    assert result["edges"] == result["candidates"] == []


@pytest.mark.parametrize(
    "creator_image,expected",
    [(r"C:\Windows\parent.exe", "observed"), (r"D:\Temp\parent.exe", "ambiguous")],
)
def test_parent_basename_alias_cannot_hide_a_more_specific_child_path(
    workspace, creator_image, expected
):
    client, _, case, add = workspace
    index = add(
        "aliases.csv",
        CREATION + ",ParentImage,ParentProcessName",
        [
            (*create(PARENT, "", creator_image, 0), "", ""),
            (*create(CHILD, PARENT, "child.exe", 1), "PARENT.EXE", r"c:\windows\Parent.exe"),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == expected
    assert bool(result["edges"]) is (expected == "observed")


def test_conflicting_image_aliases_in_a_creator_record_cannot_support_an_edge(workspace):
    client, _, case, add = workspace
    index = add(
        "aliases.csv",
        CREATION + ",ExecutablePath,ParentImage",
        [
            (*create(PARENT, "", r"C:\Windows\parent.exe", 0), r"D:\Temp\parent.exe", ""),
            (*create(CHILD, PARENT, "child.exe", 1), "", r"C:\Windows\parent.exe"),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["edges"] == result["candidates"] == []


@pytest.mark.parametrize(
    "aliases,first,second",
    [
        ("ParentImage,Parent", r"C:\Windows\parent.exe", r"D:\Temp\parent.exe"),
        ("ParentProcessId,PPID", "0x2a", "96"),
    ],
)
def test_export_parent_aliases_cannot_contradict_a_recorded_launch(
    workspace, aliases, first, second
):
    client, _, case, add = workspace
    index = add(
        "aliases.csv",
        CREATION + "," + aliases,
        [
            (*create(PARENT, "", r"C:\Windows\parent.exe", 0), "", ""),
            (*create(CHILD, PARENT, "child.exe", 1), first, second),
        ],
    )
    result = task(client, case, analysis=index, row_id=2)["result"]
    assert result["summary"]["parent_status"] == "ambiguous"
    assert result["edges"] == result["candidates"] == []
