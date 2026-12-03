"""Source-backed reviews across different layouts of a synthetic collection."""

import pytest
from fastapi.testclient import TestClient

from fireblade.core import case_workspace as ws
from fireblade.web.server import create_app
from fireblade.web.service import Library


def family_case(tmp_path, layout, names=("prefetch", "srum")):
    source = tmp_path / "synthetic"
    source.mkdir()
    for name in names:
        (source / f"{name}.csv").write_text(f"Machine,Description\nLAB,{name} record\n")
    root = tmp_path / "cases"
    library = Library(root)
    try:
        identifier = library.create_case("Synthetic family review", "", "windows")["id"]
        library.import_source(identifier, source, organization=layout)
    finally:
        library.close()
    return root, identifier


@pytest.mark.parametrize("layout", ["combined", "files"])
def test_source_family_review_and_action_survive_retries_and_package(tmp_path, layout):
    root, identifier = family_case(tmp_path, layout)
    with TestClient(create_app(root)) as http:
        url = f"/api/cases/{identifier}"

        def families():
            return {f["label"]: f for f in http.get(url + "/checklist").json()["families"]}

        assert families().keys() == {"Prefetch", "SRUM"}
        family = families()["Prefetch"]
        link = family["sources"][0]
        observation = {
            "analysis": link["analysis"],
            "row": link["first_row"],
            "tags": ["triage", "verify"],
        }
        http.post(url + "/tracking/events", json=observation).raise_for_status()
        assert families()["Prefetch"]["tagged_count"] == 1
        assert families()["SRUM"]["tagged_count"] == 0
        key = family["id"]
        page = http.get(url + f"/checklist/{key}/tagged").raise_for_status().json()
        assert [(r["record"], r["line"]) for r in page["rows"]] == [(link["record"], 1)]
        patch = {"status": "in_progress", "note": "Check the recorded run count."}
        for change in (patch, patch, {"status": "reviewed"}, patch):
            http.patch(url + "/checklist/" + key, json=change).raise_for_status()
        saved = families()["Prefetch"]
        assert saved["note"] == patch["note"]
        assert saved["source_records"] == [link["record"]]
        review = ws.load(root / identifier)["artifact_reviews"][key]
        assert review["family_label"] == family["label"]

        actions = http.get(url + "/workspace").json()["actions"]
        assert len(actions) == 1
        action = actions[0]
        assert action["id"] == saved["action_id"] and "Prefetch" in action["title"]
        assert action["status"] == "in_progress" and action["type"] == "analysis"
        assert action["detail"] == patch["note"] and action["reference"]
        archive = http.get(http.post(url + "/package").json()["url"]).content
        imported = http.post(
            "/api/cases/import-package", files={"file": ("test.fireblade", archive)}
        )
        url = "/api/cases/" + imported.raise_for_status().json()["id"]
        copied = families()["Prefetch"]
        assert copied["action_id"] == action["id"] and copied["note"] == patch["note"]
        assert copied["tagged_count"] == 1
        assert copied["source_records"] == [copied["sources"][0]["record"]]
        http.patch(
            url + "/actions/" + action["id"],
            json={"status": "done", "title": "Analyst title", "detail": "Analyst detail"},
        ).raise_for_status()
        http.patch(url + "/checklist/" + key, json={"status": "reviewed"}).raise_for_status()
        http.patch(url + "/checklist/" + key, json=patch).raise_for_status()
        updated = http.get(url + "/workspace").json()["actions"]
        assert len(updated) == 1 and updated[0]["status"] == "in_progress"
        assert updated[0]["title"] == "Analyst title" and updated[0]["detail"] == "Analyst detail"


def test_unreadable_collection_report_retains_original_families_and_review_guide(tmp_path):
    root, identifier = family_case(tmp_path, "combined")
    report = next((root / identifier / "collections").glob("*/collection.json"))
    report.write_text("invalid metadata")
    with TestClient(create_app(root)) as http:
        result = http.get(f"/api/cases/{identifier}/checklist").raise_for_status().json()
        assert {f["label"] for f in result["families"]} == {"Prefetch", "SRUM"}
        assert any("collection report" in note.lower() for note in result["notes"])
        assert any(guide["id"] == "scope" for guide in result["checklist"])
