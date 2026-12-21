"""Case checklist evidence is case-local, traceable and read-only."""

import csv
import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from fireblade.web.server import create_app


def create(client, name):
    return (
        "/api/cases/"
        + client.post("/api/cases", json={"name": name}).raise_for_status().json()["id"]
    )


def ingest(client, case, path, headers, rows):
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)
    client.post(
        case + "/import", json={"source": str(path), "organization": "files"}
    ).raise_for_status()


def all_items(client, base, area):
    params = {"area": area}
    found = []
    leads = []
    for _ in range(50):
        page = client.get(base, params=params).raise_for_status().json()
        found.extend(page["findings"])
        leads.extend(page["candidates"])
        if not page["next_cursor"]:
            return found, leads
        params["cursor"] = page["next_cursor"]
    pytest.fail("checklist pagination did not end")


def test_catalogue_multi_tactic_findings_and_real_source_rows(tmp_path):
    root = tmp_path / "cases"
    with TestClient(create_app(root)) as client:
        case = create(client, "Investigation")
        other = create(client, "Other")
        base = case + "/checklist-evidence"
        catalogue = client.get(base).raise_for_status().json()["areas"]
        assert {"execution", "persistence", "impact", "lateral-movement", "credential-access"} <= {
            a["id"] for a in catalogue
        }
        empty = client.get(base, params={"area": "execution"}).raise_for_status().json()
        assert (
            empty["findings"] == empty["candidates"] == []
            and empty["notes"]
            and not empty["next_cursor"]
        )
        reviews = client.get(case + "/workspace").json()["checklist"]
        ingest(
            client,
            case,
            tmp_path / "win.csv",
            ["EventID", "Channel", "Image", "CommandLine", "EventRecordID"],
            [
                (1, "Microsoft-Windows-Sysmon/Operational", "example.exe", "-sample", 56),
                (1, "Unrelated", "decoy.exe", "Persistence", 57),
                (1, "Microsoft-Windows-Sysmon/Operational", "next.exe", "", 58),
            ],
        )
        ingest(
            client,
            case,
            tmp_path / "alerts.csv",
            ["RuleTitle", "Level", "MitreTactics", "RuleID", "EventID", "RecordID", "Computer"],
            [
                ("Test rule", "high", "TA0002 ¦ Persis | TA0040", "qa-id", 7045, 444, "LAB"),
                ("Other", "low", "Discovery", "other", 10, 44, "LAB"),
            ],
        )
        ingest(
            client,
            case,
            tmp_path / "persistence.csv",
            ["Notes", "Image"],
            [("Persistence, execution, impact", "not evidence")],
        )
        ingest(
            client,
            other,
            tmp_path / "other.csv",
            ["EventID", "Channel", "Image"],
            [(1, "Microsoft-Windows-Sysmon/Operational", "PRIVATE OTHER CASE")],
        )
        findings, candidates = all_items(client, base, "execution")
        assert [f["title"] for f in findings] == ["Test rule"]
        assert len(candidates) == 2 and any("example.exe" in i["title"] for i in candidates)
        assert all(i["reason"] and i["source"] and i["proof"] for i in findings + candidates)
        for area in ("persistence", "impact"):
            findings, leads = all_items(client, base, area)
            assert [f["title"] for f in findings] == ["Test rule"] and leads == []
        assert "PRIVATE OTHER CASE" not in json.dumps(candidates)
        candidate = next(i for i in candidates if "example.exe" in i["title"])
        payload = {k: candidate[k] for k in ("record", "line", "proof")}
        known = client.post(base + "/source", json=payload).raise_for_status().json()
        assert known["row_id"] == candidate["row_id"] and "example.exe" in known["values"]
        assert (
            known["reference"]["record"] == candidate["record"]
            and known["reference"]["line"] == candidate["line"]
        )
        assert client.post(other + "/checklist-evidence/source", json=payload).status_code in (
            400,
            404,
            409,
        )
        assert client.post(
            base + "/source", json={**payload, "record": "../../other.duckdb"}
        ).status_code in (400, 409, 422)
        assert client.get(base, params={"area": "unknown"}).status_code in (400, 404, 422)
        assert client.get(case + "/workspace").json()["checklist"] == reviews
        db = root / case.rsplit("/", 1)[1] / candidate["record"]
        before = hashlib.sha256(db.read_bytes()).digest()
        all_items(client, base, "execution")
        client.post(base + "/source", json=payload).raise_for_status()
        assert hashlib.sha256(db.read_bytes()).digest() == before
        db.rename(db.with_suffix(".removed"))
        assert client.post(base + "/source", json=payload).status_code in (404, 409)


def test_cursor_stays_in_its_case_and_area_and_bounds_large_reads(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as client:
        case = create(client, "Big review")
        other = create(client, "Unrelated")
        base = case + "/checklist-evidence"
        ingest(
            client,
            case,
            tmp_path / "events.csv",
            ["EventID", "Channel", "Image"],
            [(1, "System", "provider unrelated to process creation")] * 2500
            + [(1, "Security", "different event type")] * 2500
            + [(1, "Microsoft-Windows-Sysmon/Operational", f"process-{i}") for i in range(100)],
        )
        first = client.get(base, params={"area": "execution"}).raise_for_status().json()
        assert first["next_cursor"] and 0 < len(first["candidates"]) <= 30 and first["notes"]
        assert client.get(
            other + "/checklist-evidence",
            params={"area": "execution", "cursor": first["next_cursor"]},
        ).status_code in (400, 409)
        assert client.get(
            base, params={"area": "persistence", "cursor": first["next_cursor"]}
        ).status_code in (400, 409)
        _, leads = all_items(client, base, "execution")
        assert len(leads) == 100
        assert len({(i["record"], i["line"]) for i in leads}) == 100


@pytest.mark.parametrize("body", [b"", b"null", b"{}"], ids=["omitted", "null", "empty-object"])
def test_reopen_without_a_source_precondition(tmp_path, body):
    with TestClient(create_app(tmp_path / "cases")) as client:
        case = create(client, "Legacy reopen")
        ingest(client, case, tmp_path / "first.csv", ["Name"], [("first",)])
        ingest(client, case, tmp_path / "second.csv", ["Name"], [("second",)])
        client.delete(case + "/analyses/1").raise_for_status()
        result = client.post(
            case + "/closed/0/reopen", content=body, headers={"content-type": "application/json"}
        ).raise_for_status()
        assert result.json() == {"index": 1, "analyses": 2, "closed": 0}
        rows = client.get(case + "/analyses/1/rows").raise_for_status().json()["rows"]
        assert rows[0][1:] == ["second"]


def test_original_row_survives_reorganization_close_and_reopen(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as client:
        case = create(client, "Working layout")
        base = case + "/checklist-evidence"
        ingest(
            client,
            case,
            tmp_path / "sample.csv",
            ["EventID", "Channel", "Image"],
            [(1, "Microsoft-Windows-Sysmon/Operational", "first.exe")],
        )
        ingest(client, case, tmp_path / "another.csv", ["Name"], [("second",)])
        _, leads = all_items(client, base, "execution")
        assert len(leads) == 1
        item = leads[0]
        proof = {k: item[k] for k in ("record", "line", "proof")}
        client.post(case + "/reorganize", json={"mode": "artifacts"}).raise_for_status()
        selected = client.post(base + "/source", json=proof).raise_for_status().json()
        assert "first.exe" in selected["values"]
        client.delete(case + f"/analyses/{selected['analysis']}").raise_for_status()
        found, candidates = all_items(client, base, "execution")
        assert not found and len(candidates) == 1 and candidates[0]["analysis"] is None
        closed = client.post(base + "/source", json=proof).raise_for_status().json()
        assert closed["analysis"] is None and isinstance(closed["closed_index"], int)
        endpoint = case + f"/closed/{closed['closed_index']}/reopen"
        for invalid in ({"recorded_path": None}, {"recorded_path": 0}, {"wrong_key": "path"}):
            assert client.post(endpoint, json=invalid).status_code == 400
        assert client.post(endpoint, json={"recorded_path": "wrong"}).status_code == 409
        client.post(endpoint, json={"recorded_path": closed["recorded_path"]}).raise_for_status()
        current = client.post(base + "/source", json=proof).raise_for_status().json()
        assert current["analysis"] is not None
        page = (
            client.get(
                case + f"/analyses/{current['analysis']}/rows",
                params={"source_row": current["row_id"]},
            )
            .raise_for_status()
            .json()
        )
        assert page["recorded_path"] == current["recorded_path"]


def test_parser_backed_linux_records_use_real_structured_fields(tmp_path):
    raw = tmp_path / "node-20261102-1000" / "Persistence"
    raw.mkdir(parents=True)
    (raw / "node-20261102-1000-cron-tab-list.txt").write_text(
        "root\n@reboot /opt/start --mode test\nENDOFUSERCRON\n"
    )
    (raw / "node-20261102-1000-systemctl_service_status.txt").write_text(
        "ssh.service loaded active running OpenBSD Secure Shell server\n"
    )
    audit = tmp_path / "audit.log"
    audit.write_text(
        'type=EXECVE msg=audit(1710000000.1:42): argc=1 a0="/usr/bin/example"\n'
        + "type=USER_AUTH msg=audit(1710000000.1:43): pid=27\n"
    )
    with TestClient(create_app(tmp_path / "cases")) as client:
        case = create(client, "Linux review")
        base = case + "/checklist-evidence"
        for path in (raw.parent, audit):
            client.post(
                case + "/import", json={"source": str(path), "organization": "artifacts"}
            ).raise_for_status()
        _, items = all_items(client, base, "persistence")
        assert {r["title"] for r in items} == {"/opt/start --mode test", "ssh.service"}
        _, items = all_items(client, base, "execution")
        assert len(items) == 1 and "/usr/bin/example" in items[0]["title"]


def test_catalogue_never_opens_case_session_or_databases(tmp_path, monkeypatch):
    from fireblade.web import checklist_evidence

    monkeypatch.setattr(
        checklist_evidence, "_state", lambda *_: pytest.fail("A catalogue lookup scanned the case")
    )
    with TestClient(create_app(tmp_path / "cases")) as client:
        case = create(client, "Quick catalogue")
        assert client.get(case + "/checklist-evidence").json()["areas"]
        assert client.get("/api/cases/" + "0" * 32 + "/checklist-evidence").status_code == 404


def test_checklist_uses_only_registered_case_files_and_validated_grid_ranges(tmp_path):
    root = tmp_path / "cases"
    with TestClient(create_app(root)) as client:
        case = create(client, "Local")
        owner = create(client, "Other")
        base = case + "/checklist-evidence"
        headers = ["EventID", "Channel", "Image"]
        ev = "Microsoft-Windows-Sysmon/Operational"
        for route, name in ((case, "local"), (owner, "other")):
            ingest(
                client, route, tmp_path / (name + ".csv"), headers, [(1, ev, name + "-example.exe")]
            )
        _, current = all_items(client, base, "execution")
        _, foreign = all_items(client, owner + "/checklist-evidence", "execution")
        source = current[0]
        proof = {k: source[k] for k in ("record", "line", "proof")}
        local = root / case.rsplit("/", 1)[1]
        other = root / owner.rsplit("/", 1)[1] / foreign[0]["record"]
        session = local / json.loads((local / "case.json").read_text())["session"]
        layout = json.loads(session.read_text())
        layout["documents"][0]["path"] = str(other)
        session.write_text(json.dumps(layout))
        response = client.get(base, params={"area": "execution"}).json()
        assert response["candidates"] == [] and response["notes"]
        assert client.post(base + "/source", json=proof).status_code == 409
        layout["documents"][0]["path"] = str(local / source["record"])
        layout["documents"][0]["source"]["rows"] = 10
        session.write_text(json.dumps(layout))
        assert client.get(base, params={"area": "execution"}).json()["candidates"] == []
        assert client.post(base + "/source", json=proof).status_code == 409


def test_a_cached_analysis_handle_cannot_name_an_atomically_replaced_source(tmp_path):
    import os
    import shutil

    from fireblade.core.analysis_storage import connect_analysis

    root = tmp_path / "cases"
    with TestClient(create_app(root)) as client:
        case = create(client, "Open grid")
        base = case + "/checklist-evidence"
        ingest(
            client,
            case,
            tmp_path / "sample.csv",
            ["EventID", "Channel", "Image"],
            [(1, "Microsoft-Windows-Sysmon/Operational", "first.exe")],
        )
        _, items = all_items(client, base, "execution")
        item = items[0]
        client.get(case + f"/analyses/{item['analysis']}/rows").raise_for_status()
        original = root / case.rsplit("/", 1)[1] / item["record"]
        replacement = original.with_suffix(".copy")
        library = client.app.state.library
        key = (case.rsplit("/", 1)[1], item["analysis"])
        cached = library._open[key]
        identity = cached.review_source_identity
        # NTFS needs the connection closed; retain the cached Case and old identity.
        cached.close()
        assert library._open[key] is cached and cached.review_source_identity == identity
        proof = {k: item[k] for k in ("record", "line", "proof")}
        client.post(base + "/source", json=proof).raise_for_status()
        digest = hashlib.sha256(original.read_bytes()).digest()
        shutil.copy2(original, replacement)
        os.replace(replacement, original)
        assert hashlib.sha256(original.read_bytes()).digest() == digest
        # Reattach storage without refreshing the cached Case or its recorded identity.
        cached.db = connect_analysis(original)
        assert library._open[key] is cached and cached.review_source_identity == identity
        assert client.post(base + "/source", json=proof).status_code == 409
        _, after = all_items(client, base, "execution")
        assert after == []


def test_original_record_addresses_follow_portable_case_import(tmp_path):
    incoming = tmp_path / "inputs"
    incoming.mkdir()
    with TestClient(create_app(tmp_path / "cases")) as client:
        route = create(client, "Source handoff")
        base = route + "/checklist-evidence"
        ingest(
            client,
            route,
            incoming / "observations.csv",
            ["EventID", "Channel", "Image"],
            [(1, "Microsoft-Windows-Sysmon/Operational", "portable.exe")],
        )
        ingest(client, route, incoming / "unrelated.csv", ["Name"], [("ignore",)])
        client.post(route + "/reorganize", json={"mode": "combined"}).raise_for_status()
        _, original = all_items(client, base, "execution")
        assert len(original) == 1
        response = client.post(route + "/package")
        assert response.status_code == 200, response.text
        package = response.json()
        blob = client.get(package["url"]).raise_for_status().content
        imported = (
            client.post("/api/cases/import-package", files={"file": ("case.fireblade", blob)})
            .raise_for_status()
            .json()
        )
        new = "/api/cases/" + imported["id"] + "/checklist-evidence"
        _, received = all_items(client, new, "execution")
        assert len(received) == 1
        proof = {k: received[0][k] for k in ("record", "line", "proof")}
        resolved = client.post(new + "/source", json=proof).raise_for_status().json()
        assert "portable.exe" in resolved["values"]
