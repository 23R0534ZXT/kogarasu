"""Hayabusa alerts resolve to the original source record in the current layout."""

import csv
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app


def load_records(client, route, directory, mode=None):
    raw = directory / "logs"
    for subfolder, detail in (
        ("a", "Other log with the same record number"),
        ("b", "Original service event"),
    ):
        path = raw / subfolder / "System.csv"
        path.parent.mkdir(parents=True)
        path.write_text(
            "TimeCreated,EventRecordId,Computer,Channel,EventId,MapDescription\n"
            f"2026-11-02T10:00:00.1234000Z,47,LAB-01,System,7045,{detail}\n"
        )
    client.post(
        route + "/import", json={"source": str(raw), "organization": "files"}
    ).raise_for_status()
    if mode:
        client.post(route + "/reorganize", json={"mode": mode}).raise_for_status()
    alerts = directory / "alerts.csv"
    with alerts.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "Timestamp",
                "RuleTitle",
                "Level",
                "Computer",
                "Channel",
                "EventID",
                "RecordID",
                "Fireblade_EVTX_Source",
            ]
        )
        base = [
            "2026-11-02T10:00:00.123Z",
            "Synthetic service install",
            "high",
            "LAB-01",
            "Sys",
            "7045",
        ]
        writer.writerow([*base, "47", str(raw / "b" / "System.csv")])
        writer.writerow(
            [*base, "47 ¦ 48", json.dumps([str(raw / a / "System.csv") for a in ("a", "b")])]
        )
        writer.writerow([*base, "48", str(alerts)])
    client.post(
        route + "/import", json={"source": str(alerts), "organization": "files"}
    ).raise_for_status()
    analyses = client.get(route).raise_for_status().json()["analyses"]
    return next(item["index"] for item in analyses if item["label"] == alerts.name)


@pytest.mark.parametrize("mode", ["artifacts", "combined"])
def test_exact_alert_source_survives_merged_layout_and_refuses_aggregates(
    tmp_path, monkeypatch, mode
):
    from fireblade.core import collection_organization

    if mode == "combined":
        monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Exact alert evidence")["id"]
    route = f"/api/cases/{identifier}"
    with TestClient(create_app(root)) as client:
        alert = load_records(client, route, tmp_path / "evidence", mode)
        base = f"{route}/analyses/{alert}/rows"
        proof = client.get(base + "/1/alert-evidence").raise_for_status().json()
        assert proof["source"]["row_id"] == 2
        assert {field["key"] for field in proof["fields"] if field["verified"]} >= {
            "record",
            "host",
            "channel",
            "time",
        }
        assert "Original service event" in proof["source"]["values"]
        assert "Other log with the same record number" not in proof["source"]["values"]
        reused = client.post(base + "/1/source").raise_for_status().json()
        assert reused["row_id"] == 2 and reused["matches"] == 1
        assert client.get(base + "/2/alert-evidence").raise_for_status().json()["source"] is None
        assert client.post(base + "/2/source").status_code == 400
        assert client.get(base + "/3/alert-evidence").raise_for_status().json()["source"] is None
        for _ in range(2):
            exported = client.post(route + "/package", json={"include_sources": True})
            assert exported.status_code == 200, exported.text
            packed = client.get(exported.json()["url"]).raise_for_status().content
            copied = (
                client.post("/api/cases/import-package", files={"file": ("case.fireblade", packed)})
                .raise_for_status()
                .json()
            )
            route = f"/api/cases/{copied['id']}"
            analyses = client.get(route).raise_for_status().json()["analyses"]
            alert = next(item["index"] for item in analyses if item["label"] == "alerts.csv")
            proof = (
                client.get(f"{route}/analyses/{alert}/rows/1/alert-evidence")
                .raise_for_status()
                .json()
            )
            assert "Original service event" in proof["source"]["values"]
            jump = client.get(route + "/tracking/source", params=proof["source"]["reference"])
            assert jump.status_code == 200, jump.text
            assert jump.json()["analysis"] == proof["source"]["analysis"]
            assert jump.json()["row_id"] == proof["source"]["row_id"]


def test_a_replaced_database_cannot_certify_an_original_alert_source(tmp_path):
    from pathlib import Path

    from fireblade.core.engine import Case

    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Changed alert source")["id"]
    route = f"/api/cases/{identifier}"
    evidence = tmp_path / "evidence"
    with TestClient(create_app(root)) as client:
        alert = load_records(client, route, evidence)
        case = client.get(route).raise_for_status().json()
        original = next(
            item
            for item in case["analyses"]
            if item["source"] == str(evidence / "logs/b/System.csv")
        )
        source = tmp_path / "substitute.csv"
        source.write_text(
            "TimeCreated,EventRecordId,Computer,Channel,EventId,MapDescription\n"
            "2026-11-02T10:00:00.1234000Z,47,LAB-01,System,7045,Unrelated substitute\n"
        )
        substitute = tmp_path / "substitute.timeline"
        parsed = Case(substitute)
        try:
            parsed.import_csv(source)
        finally:
            parsed.close()
        substitute.replace(Path(original["path"]))
        proof = (
            client.get(f"{route}/analyses/{alert}/rows/1/alert-evidence").raise_for_status().json()
        )
        assert proof["source"] is None and "has changed" in proof["message"]


def test_compare_alert_evidence_from_findings_and_open_exact_analysis_row(server):
    from _audit import command
    from _browser import browser_page
    from conftest import make_case

    base, _, evidence = server
    name = "Compare an alert"
    identifier = make_case(server, name)
    with httpx.Client(base_url=base, timeout=30) as client:
        load_records(client, f"/api/cases/{identifier}", evidence / identifier)
    with browser_page(base, name) as page:
        command(page, "show-hayabusa", menu="findings")
        page.get_by_role("button", name="Compare evidence").click(timeout=5000)
        modal = page.locator("#alert-evidence-modal")
        modal.get_by_text("Synthetic service install", exact=True).wait_for(timeout=5000)
        modal.get_by_text("Original service event", exact=True).wait_for(timeout=5000)
        assert modal.locator("[data-proof-key=record].verified").count() == 2
        modal.get_by_role("button", name="Open in Analyses").click()
        expected = page.locator("#body tr.sel[data-row]")
        expected.get_by_text("Original service event", exact=True).wait_for(timeout=5000)
        assert expected.locator("td.alert-evidence-match").count() >= 4
        assert modal.is_hidden()

        page.click("#workspace-back")
        page.locator('#hayabusa-rows [data-want="show"]').click()
        page.locator("#status").get_by_text("alert(s) of this rule", exact=False).wait_for()
        alert = page.locator('#body tr[data-row="1"] td[data-cell="0"]')
        alert.click(button="right")
        page.locator('#row-menu [data-act="alert-source"]').click()
        modal.get_by_text("Original service event", exact=True).wait_for(timeout=5000)
