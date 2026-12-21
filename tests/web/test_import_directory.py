from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient

from fireblade.web.server import create_app
from fireblade.web.service import Library


def test_directory_tree_uses_the_receipt_after_the_folder_is_gone(tmp_path):
    source = tmp_path / "Collection"
    (source / "A" / "Empty").mkdir(parents=True)
    (source / "B").mkdir()
    (source / "A" / "row.csv").write_text("Computer,Event\nPC,Login\n")
    (source / "B" / "link.csv").symlink_to(source / "A" / "row.csv")
    root = tmp_path / "cases"
    service = Library(root)
    try:
        identifier = service.create_case("Tree")["id"]
        result = service.import_source(identifier, source, organization="files")
    finally:
        service.close()
    source.rename(tmp_path / "Moved")

    with TestClient(create_app(root)) as client:
        response = client.post(
            f"/api/cases/{identifier}/import-directory-tree",
            json={"collections": [Path(result["collection"]).name]},
        )
        assert response.status_code == 200, response.text
        nodes = response.json()["trees"][0]["nodes"]
        assert [(node["name"], node["read"], node["review"]) for node in nodes] == [
            ("Collection", 1, 1),
            ("A", 1, 0),
            ("Empty", 0, 0),
            ("B", 0, 1),
        ]
        assert nodes[2]["parent"] == 1
        assert (
            client.post(
                f"/api/cases/{identifier}/import-directory-tree",
                json={"collections": ["../escape"]},
            ).status_code
            == 400
        )


def test_directory_tree_preserves_nested_archive_and_unread_members(tmp_path):
    source = tmp_path / "Capture.zip"
    inner = BytesIO()
    with ZipFile(inner, "w") as archive:
        archive.writestr("Logs/login.csv", "Computer,Event\nPC,Login\n")
    with ZipFile(source, "w") as archive:
        archive.writestr("Host/Empty/", "")
        archive.writestr("Host/Inner.zip", inner.getvalue())
        archive.writestr("../refused.csv", "Computer,Event\nPC,No\n")

    service = Library(tmp_path / "cases")
    try:
        identifier = service.create_case("Archive tree")["id"]
        result = service.import_source(identifier, source, organization="files")
        nodes = service.import_directory_tree(identifier, [Path(result["collection"]).name])[
            "trees"
        ][0]["nodes"]
    finally:
        service.close()
    branches = {node["name"]: node for node in nodes}
    capture = branches["Capture.zip"]
    assert (capture["kind"], capture["read"], capture["review"]) == ("archive", 1, 1)
    assert branches["Empty"]["parent"] == nodes.index(branches["Host"])
    assert branches["Logs"]["parent"] == nodes.index(branches["Inner.zip"])
    assert branches["Logs"]["read"] == 1
    assert "refused.csv" not in branches and "login.csv" not in branches
