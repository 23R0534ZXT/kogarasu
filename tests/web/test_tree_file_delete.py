"""Tree deletion uses the existing receipt and the registered case-owned roots."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fireblade.web.server import create_app


@pytest.fixture()
def imported_case(tmp_path, monkeypatch):
    volumes = tmp_path / "volumes"
    (volumes / "Data").mkdir(parents=True)
    monkeypatch.setenv("FIREBLADE_IMPORT_STORAGE", str(volumes))
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        case = client.post("/api/cases", json={"name": "Tree removal"}).json()["id"]
        base = f"/api/cases/{case}"
        for name in ("chosen.csv", "sibling.csv"):
            client.post(
                base + "/upload?destination=Data&organization=files",
                files={"file": (name, b"Name,Value\nOriginal,007\n")},
            ).raise_for_status()
        inventory = client.get(base + "/collection-files").raise_for_status().json()["files"]
        yield client, app.state.library, case, base, inventory


def test_delete_owned_copy_on_registered_external_drive_preserves_other_files(imported_case):
    client, _library, _case, base, inventory = imported_case
    chosen = next(item for item in inventory if item["path"].endswith("chosen.csv"))
    sibling = next(item for item in inventory if item["path"].endswith("sibling.csv"))
    before = Path(sibling["path"]).read_bytes()
    rows = client.get(base + "/analyses/0/rows").raise_for_status().json()["rows"]
    result = client.post(base + "/collection-files/remove", json=chosen)
    assert result.status_code == 200, result.text
    assert result.json()["sha256"] == chosen["sha256"]
    assert not Path(chosen["path"]).exists()
    assert Path(sibling["path"]).read_bytes() == before
    entries = client.get(base + "/collection-files").json()["files"]
    assert next(item for item in entries if item["path"] == chosen["path"])["status"] == "deleted"
    assert client.get(base + "/analyses/0/rows").json()["rows"] == rows
    analyses = client.get(base).json()["analyses"]
    assert next(item for item in analyses if item["label"] == "chosen.csv")["source_deleted"]


def test_changed_external_copy_is_refused_without_rewriting_receipt(imported_case):
    client, _library, _case, base, inventory = imported_case
    chosen = next(item for item in inventory if item["path"].endswith("chosen.csv"))
    Path(chosen["path"]).write_text("changed after collection")
    result = client.post(base + "/collection-files/remove", json=chosen)
    assert result.status_code == 400
    assert Path(chosen["path"]).read_text() == "changed after collection"
    entries = client.get(base + "/collection-files").json()["files"]
    assert next(item for item in entries if item["path"] == chosen["path"])["status"] != "deleted"


def test_unregistered_original_remains_protected(imported_case, tmp_path):
    client, library, case, base, _inventory = imported_case
    original = tmp_path / "original.csv"
    original.write_bytes(b"Name,Value\nOutside,008\n")
    library.import_source(case, original, organization="files")
    chosen = next(
        item
        for item in client.get(base + "/collection-files").json()["files"]
        if item["path"] == str(original)
    )
    result = client.post(base + "/collection-files/remove", json=chosen)
    assert result.status_code == 400
    assert original.read_bytes() == b"Name,Value\nOutside,008\n"


@pytest.mark.parametrize("last_analysis", [False, True])
def test_tree_delete_retires_exclusive_views_and_keeps_parsed_results(imported_case, last_analysis):
    client, library, case, base, inventory = imported_case
    chosen = next(item for item in inventory if item["path"].endswith("chosen.csv"))
    sibling = next(item for item in inventory if item["path"].endswith("sibling.csv"))
    if last_analysis:
        library.close_analysis(case, 1)
    result = client.post(
        base + "/collection-files/remove", json={**chosen, "retire_analyses": True}
    )
    assert result.status_code == 200, result.text
    assert result.json()["closed_analyses"] == 1
    active = client.get(base).json()["analyses"]
    assert len(active) == (0 if last_analysis else 1)
    assert all(item["label"] != "chosen.csv" for item in active)
    closed = library.closed_analyses(case)["closed"]
    saved = next(item for item in closed if item["label"] == "chosen.csv")
    assert Path(saved["path"]).is_file()
    assert not Path(chosen["path"]).exists()
    assert Path(sibling["path"]).is_file()
