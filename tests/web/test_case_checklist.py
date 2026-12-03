"""Artifact review progress belongs to its case, independently of assigned actions."""

from fastapi.testclient import TestClient

from fireblade.core import case_workspace as ws
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app


def test_catalogue_expands_existing_reviews_without_reclassifying_them(tmp_path):
    library = InvestigationLibrary(tmp_path)
    case = library.create("Previous review inventory")["id"]
    folder = library.folder(case)
    old = {"status": "reviewed", "note": "Recorded in previous release"}
    ws.mutate(folder, lambda data: data.update(artifact_reviews={"shimcache": old}))
    existing = ws.path_of(folder).read_bytes()
    with TestClient(create_app(tmp_path)) as client:
        data = client.get(f"/api/cases/{case}/workspace").raise_for_status().json()
        assert (
            client.get(f"/api/cases/{case}/checklist").raise_for_status().json()["checklist"]
            == data["checklist"]
        )
        checks = {check["id"]: check for check in data["checklist"]}
    assert (
        checks["shimcache"]["note"] == old["note"] and checks["shimcache"]["status"] == "reviewed"
    )
    assert checks["shimcache"]["label"] == "Shimcache and registry"
    required = {
        "bam-dam",
        "registry-autoruns",
        "srum",
        "shellbags",
        "browser-activity",
        "recycle-bin",
        "powershell",
        "linux-packages",
        "linux-audit",
        "linux-files",
        "linux-network",
        "integrity",
        "source-clocks",
        "windows-tasks-services",
        "windows-logons",
        "windows-devices",
        "windows-security",
        "network-activity",
        "impact-scope",
        "linux-processes",
        "linux-mounts",
    }
    assert required <= checks.keys()
    assert all(
        checks[key]["status"] == "pending" and not checks[key]["follow_up"] for key in required
    )
    assert all(checks[key]["platform"] == "Linux" for key in required if key.startswith("linux-"))
    assert ws.path_of(folder).read_bytes() == existing


def test_legacy_and_current_editors_keep_the_follow_up_and_source_area_links(tmp_path):
    library = InvestigationLibrary(tmp_path)
    case = library.create("Triage review")["id"]
    folder = library.folder(case)
    old_review = {"status": "in_progress", "note": "Original acquisition"}
    ws.mutate(folder, lambda data: data.update(artifact_reviews={"prefetch": old_review}))
    on_disk = ws.path_of(folder).read_bytes()
    url = f"/api/cases/{case}"
    with TestClient(create_app(tmp_path)) as client:
        checks = client.get(url + "/workspace").raise_for_status().json()["checklist"]
        first = next(item for item in checks if item["id"] == "prefetch")
        known = {area["id"] for area in client.get(url + "/checklist-evidence").json()["areas"]}
        assert first["areas"] == ["execution"] and first["follow_up"] is False
        assert all(set(item["areas"]) <= known for item in checks)
        assert on_disk == ws.path_of(folder).read_bytes()
        endpoint = url + "/checklist/prefetch"
        request = {"follow_up": True, "previous": {**old_review, "follow_up": False}}
        assert client.patch(endpoint, json=request).raise_for_status().json()["follow_up"]
        assert client.patch(endpoint, json={"follow_up": "false"}).status_code == 400
        stale = {"status": "reviewed", "previous": request["previous"]}
        assert client.patch(endpoint, json=stale).status_code == 409
        legacy = client.patch(endpoint, json={"note": "Compare row 15", "previous": old_review})
        assert legacy.raise_for_status().json()["follow_up"]
        archive = client.get(client.post(url + "/package").json()["url"]).content
        copied = client.post(
            "/api/cases/import-package", files={"file": ("case.fireblade", archive)}
        )
        copy_url = "/api/cases/" + copied.raise_for_status().json()["id"] + "/workspace"
        review = next(i for i in client.get(copy_url).json()["checklist"] if i["id"] == "prefetch")
        assert (review["status"], review["note"], review["follow_up"]) == (
            "in_progress",
            "Compare row 15",
            True,
        )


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
