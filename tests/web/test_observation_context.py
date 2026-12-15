"""Case-wide evidence matches stay attributable and never rewrite analyst notes."""

import csv
import json
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from fireblade.web.observation_context import columns, description
from fireblade.web.server import create_app


@pytest.mark.parametrize(
    "fields, expected",
    [
        (
            {"Provider": "Microsoft-Windows-Sysmon", "EventID": "22", "QueryName": "test.example"},
            "DNS query",
        ),
        ({"Channel": "Security", "EventID": "4625", "TargetUserName": "review"}, "Failed logon"),
        ({"Channel": "System", "EventID": "7045", "ServiceName": "agent"}, "Service installation"),
        (
            {
                "Provider": "Microsoft-Windows-PowerShell",
                "EventID": "4104",
                "ScriptBlockText": "example",
            },
            "PowerShell script block",
        ),
        (
            {"Program": "sshd", "Message": "Failed password for invalid user"},
            "SSH authentication failed",
        ),
        (
            {"RuleTitle": "Potential beacon", "MitreTactics": "TA0011"},
            "Detection flagged possible command and control",
        ),
        ({"DestinationIp": "192.0.2.1", "MitreTags": "Discovery"}, ""),
        ({"EventID": "4104", "Channel": "An unrelated producer"}, ""),
    ],
)
def test_context_uses_structured_evidence_and_respects_the_provider(fields, expected):
    assert description(columns(fields), {"file": "events.csv"}).startswith(expected)
    if not expected:
        assert description(columns(fields), {"file": "events.csv"}) == ""


def test_quick_tag_correlates_closed_sources_and_preserves_manual_description(tmp_path):
    process = "3d219cd9-1df9-4aea-aec1-e7be56b7ce13"
    parent = "91aa527d-4c79-420a-af41-8f68252b64cb"
    collected = tmp_path / "data"
    collected.mkdir()
    (collected / "process.csv").write_text(
        "Provider,EventID,Computer,ProcessGuid,ParentProcessGuid,Image,CommandLine,Timestamp\n"
        f"Microsoft-Windows-Sysmon,1,WK-01,{process},{parent},pwsh.exe,pwsh -NoProfile,2026-10-12T12:15:00Z\n"
        "Microsoft-Windows-Sysmon,1,WK-010,,,explorer.exe,,2026-10-12T12:16:00Z\n"
    )
    with (collected / "other.csv").open("w", newline="") as source:
        rows = csv.writer(source)
        rows.writerow(["Provider", "EventID", "Computer", "EventData", "Timestamp"])
        for machine, payload, time in (
            (
                "wk-01",
                {"ProcessGuid": "{" + process.upper() + "}", "QueryName": "example.org"},
                "12:15:04",
            ),
            ("WK-02", {"ProcessGuid": process, "QueryName": "unrelated.example"}, "12:15:05"),
            ("WK-01", {"ProcessGuid": parent}, "12:14:00"),
            ("WK-01", {"Message": process}, "12:15:06"),
        ):
            rows.writerow(
                [
                    "Microsoft-Windows-Sysmon",
                    22 if "QueryName" in payload else 1,
                    machine,
                    json.dumps(payload),
                    f"2026-10-12T{time}Z",
                ]
            )
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        lib = app.state.library
        case = lib.create_case("Case correlation", "", "windows")["id"]
        lib.import_source(case, collected, organization="files")
        indices = {item["label"]: item["index"] for item in lib.case(case)["analyses"]}
        lib.close_analysis(case, indices["other.csv"])
        index = next(
            item["index"] for item in lib.case(case)["analyses"] if item["label"] == "process.csv"
        )
        base = f"/api/cases/{case}"
        preview = (
            client.get(f"{base}/tracking/row", params={"analysis": index, "row": 1})
            .raise_for_status()
            .json()
        )
        assert preview["suggestions"]["description"].startswith("PowerShell process")
        assert "same process uuid on the same host" in preview["suggestions"]["description"]
        assert "recorded parent process" in preview["suggestions"]["description"]
        assert "DNS query — example.org" in preview["suggestions"]["description"]
        assert {ref["line"] for ref in preview["context"]["matches"]} == {1, 3}
        assert all(ref["columns"] == ["EventData"] for ref in preview["context"]["matches"])
        assert not preview["context"]["limited"]

        lib.row_mark(case, index, 1, "H", "High", "")
        lib.row_mark(case, index, 2, "L", "Low", "")
        [entry] = (
            client.get(f"{base}/tracking", params={"machine": "WK-01", "q": "PowerShell"})
            .raise_for_status()
            .json()["events"]
        )
        assert entry["context"] == preview["context"]
        assert entry["description"] == preview["suggestions"]["description"]
        report = client.get(
            f"{base}/tracking/export/xlsx", params={"machine": "wk-01"}
        ).raise_for_status()
        rows = list(load_workbook(BytesIO(report.content), read_only=True)["Chronologie"].values)
        assert len(rows) == 2 and "PowerShell process" in rows[1][3]

        action = (
            client.post(
                f"{base}/actions",
                json={
                    "title": "Review the script",
                    "observation": entry["id"],
                    "reference": "IR-123",
                },
            )
            .raise_for_status()
            .json()
        )
        queue = (
            client.get(f"{base}/workspace", params={"actions_only": "true"})
            .raise_for_status()
            .json()
        )
        assert queue["actions"][0]["observation"] == entry["id"]
        assert action["reference"] == "IR-123"
        assert "iocs" not in queue
        assert (
            client.post(
                f"{base}/actions", json={"title": "Bad source", "observation": "0" * 32}
            ).status_code
            == 400
        )

        path = f"{base}/tracking/events/{entry['id']}"
        entry["description"] = "Analyst verified the script contents"
        client.post(f"{base}/tracking/events", json=entry).raise_for_status()
        client.post(f"{path}/context").raise_for_status()
        lib.row_mark(case, index, 1, "M", "Medium", "H")
        edited = client.get(path).raise_for_status().json()
        assert edited["description"] == entry["description"]
        assert edited["context"]["matches"]
