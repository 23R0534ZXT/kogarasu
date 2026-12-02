"""Artifact review progress belongs to its case, independently of assigned actions."""

from fastapi.testclient import TestClient

from fireblade.core import case_workspace as ws
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app


def test_new_and_legacy_cases_keep_independent_reviews_through_transfer(tmp_path):
    library = InvestigationLibrary(tmp_path)
    legacy = library.create("Earlier case")["id"]
    source = f"/api/cases/{legacy}"
    other = library.create("Separate case")["id"]
    action = ws.add_action(library.folder(legacy), "Review ticket from yesterday", owner="client")
    original = ws.path_of(library.folder(legacy)).read_bytes()

    with TestClient(create_app(tmp_path)) as http:
        record = http.get(source + "/workspace").raise_for_status().json()
        checks = record.get("checklist", [])
        assert {"Prefetch", "Amcache", "Journal and authentication logs"} <= {
            item["label"] for item in checks
        }
        assert all(item["status"] == "pending" for item in checks)
        assert [item["id"] for item in record["actions"]] == [action["id"]]
        assert ws.path_of(library.folder(legacy)).read_bytes() == original
        check = next(item for item in checks if item["label"] == "Prefetch")
        path = source + "/checklist/" + check["id"]
        patch = {"status": "reviewed", "note": "Evidence register, row 15."}
        assert http.patch(path, json=patch).raise_for_status().json()["note"] == patch["note"]
        assert http.patch(path, json={"status": "invalid"}).status_code == 400
        assert (
            http.patch(
                path, json={"status": "pending", "previous": {"status": "pending", "note": ""}}
            ).status_code
            == 409
        )
        assert http.patch(source + "/checklist/unknown", json=patch).status_code == 404

    with TestClient(create_app(tmp_path)) as http:
        for copy in range(3):
            current = http.get(source + "/workspace").raise_for_status().json()
            review = next(item for item in current["checklist"] if item["id"] == check["id"])
            assert (review["status"], review["note"]) == ("reviewed", patch["note"])
            assert [item["title"] for item in current["actions"]] == [action["title"]]
            separate = http.get(f"/api/cases/{other}/workspace").raise_for_status().json()
            assert all(item["status"] == "pending" for item in separate["checklist"])
            if copy < 2:
                package = http.post(source + "/package").raise_for_status().json()
                archive = http.get(package["url"]).raise_for_status().content
                imported = (
                    http.post(
                        "/api/cases/import-package", files={"file": ("case.fireblade", archive)}
                    )
                    .raise_for_status()
                    .json()
                )
                source = f"/api/cases/{imported['id']}"
