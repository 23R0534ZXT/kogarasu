import base64
import json

import duckdb
import pytest
from fastapi.testclient import TestClient

from fireblade.core.engine import Case
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.web.server import create_app


def test_closed_only_session_round_trips_through_the_host(tmp_path):
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library.library
        data = library.create("Closed views")
        path = library.folder(data["id"]) / "saved.timeline"
        csv = tmp_path / "source.csv"
        csv.write_text("value\noriginal\n")
        case = Case(path)
        try:
            source = case.import_csv(csv)
        finally:
            case.close()
        closed = AnalysisSnapshot(str(path), source, View(), b"")
        library.save(data["id"], [], -1, [], None, data["revision"], closed=[closed])
        endpoint = f"/api/cases/{data['id']}/session"
        saved = client.get(endpoint).raise_for_status().json()
        session = json.loads(base64.b64decode(saved["content"]))
        assert session["documents"] == [] and session["active"] == -1
        session["closed"][0]["view"]["search"] = "restored"
        modified = base64.b64encode(json.dumps(session).encode()).decode()
        reopened = client.post(endpoint + "/open", json={"content": modified}).raise_for_status()
        assert reopened.json()["active"] == -1
        saved = client.get(endpoint).raise_for_status().json()
        assert (
            json.loads(base64.b64decode(saved["content"]))["closed"][0]["view"]["search"]
            == "restored"
        )


def test_rule_threshold_uses_only_finite_numbers_and_keeps_user_views(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as client:
        case = client.post("/api/cases", json={"name": "Finite rules"}).raise_for_status().json()
        base = f"/api/cases/{case['id']}"
        client.post(
            base + "/upload?organization=files",
            files={"file": ("values.csv", b"Value,Missing\n1,NaN\n3,Inf\nNaN,-Inf\nInf,NaN\n")},
        ).raise_for_status()
        analysis = base + "/analyses/0"
        rules = [
            {
                "column": column,
                "operator": "contains",
                "value": "",
                "statistic": "above_avg",
                "value_column": column,
                "background": "#cfe3ff",
            }
            for column in (0, 1)
        ]
        client.post(analysis + "/rules", json={"rules": rules}).raise_for_status()
        finite, missing = client.get(analysis + "/rules").raise_for_status().json()["rules"]
        assert finite["resolved"]["threshold"] == pytest.approx(2.0)
        assert "resolved" not in missing
        client.post(analysis + "/views", json={"name": "__Review", "view": {}}).raise_for_status()
        assert client.get(analysis + "/views").json()["views"] == ["__Review"]
        assert (
            client.post(
                analysis + "/views", json={"name": "__fireblade_display__", "view": {}}
            ).status_code
            == 400
        )


@pytest.mark.parametrize("corrupt_database", [False, True])
def test_legacy_graph_keeps_each_alert_with_its_own_file(tmp_path, corrupt_database):
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library
        case = library.create_case("Legacy detections")["id"]
        folder = library.library.folder(case)
        for key, name, host in (
            ("import-a", "Alertes Hayabusa.csv", "WORKSTATION-A"),
            ("import-b", "hayabusa.csv", "WORKSTATION-B"),
        ):
            collection = folder / "collections" / key
            result = collection / "results" / "hayabusa-001" / name
            result.parent.mkdir(parents=True)
            result.write_text(f"RuleTitle,Computer,Level,EventID\nFixture rule,{host},high,7\n")
            receipt = {}
            if corrupt_database:
                db = collection / "analyses" / "alerts.timeline"
                db.parent.mkdir()
                with duckdb.connect(str(db)):
                    pass
                receipt = {
                    "detection": {
                        "status": "complete",
                        "outputs": [
                            {"csv": str(result), "analysis": str(db)},
                        ],
                    }
                }
            (collection / "collection.json").write_text(json.dumps(receipt))
        graph = client.get(f"/api/cases/{case}/graph").raise_for_status().json()
        assert graph["source"]["file"] == ""
        origins = {
            node["label"]: [item["source"] for item in node["evidence"]["items"]]
            for node in graph["nodes"]
            if node["kind"] == "host"
        }
        assert origins == {
            "WORKSTATION-A": ["import-a/Alertes Hayabusa.csv"],
            "WORKSTATION-B": ["import-b/hayabusa.csv"],
        }


def test_external_collection_is_checked_and_linked_to_its_original_record(tmp_path, monkeypatch):
    volumes = tmp_path / "volumes"
    external = volumes / "Drive"
    external.mkdir(parents=True)
    monkeypatch.setenv("FIREBLADE_IMPORT_STORAGE", str(volumes))
    with TestClient(create_app(tmp_path / "cases")) as client:
        case = (
            client.post("/api/cases", json={"name": "External evidence"}).raise_for_status().json()
        )
        base = f"/api/cases/{case['id']}"
        client.post(
            base + "/upload?destination=Drive&organization=files",
            files={
                "file": (
                    "events.csv",
                    b"EventID,Channel,Image\n1,Microsoft-Windows-Sysmon/Operational,notepad.exe\n",
                )
            },
        ).raise_for_status()
        coverage = client.post(base + "/coverage").raise_for_status().json()["report"]
        assert not coverage["stale"]
        assert "no_inventory" not in {item["code"] for item in coverage["findings"]}
        checklist = (
            client.get(base + "/checklist-evidence?area=execution").raise_for_status().json()
        )
        [evidence] = checklist["candidates"]
        proof = {field: evidence[field] for field in ("record", "line", "proof")}
        verified = (
            client.post(base + "/checklist-evidence/source", json=proof).raise_for_status().json()
        )
        assert verified["reference"] == {"record": evidence["record"], "line": 1}
        assert "notepad.exe" in verified["values"]
        external.rename(volumes / "Offline")
        previous = client.get(base + "/coverage?run=false").raise_for_status().json()["report"]
        assert previous["stale"]
        assert client.get(base + "/coverage/export?csv=true").status_code == 400
        assert client.post(base + "/checklist-evidence/source", json=proof).status_code == 409
