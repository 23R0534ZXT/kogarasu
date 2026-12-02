"""Case receipts are taken from the imported bytes and remain usable after handoff."""

import hashlib
import io
import zipfile

from fastapi.testclient import TestClient

from fireblade.web.server import create_app


def test_archive_receipt_annotations_survive_handoff_and_reject_stale_edits(tmp_path):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("records.csv", "Host,Event\ntraining,review\n")
    blob = payload.getvalue()
    with TestClient(create_app(tmp_path)) as http:
        created = http.post("/api/cases", json={"name": "Field review"}).json()
        base = f"/api/cases/{created['id']}"
        http.post(
            base + "/upload",
            params={"organization": "files"},
            files={"file": ("acquisition.zip", blob, "application/zip")},
        ).raise_for_status()
        info = http.get(base + "/information").raise_for_status().json()
        assert info["case_name"] == "Field review"
        (receipt,) = info["archives"]
        assert (receipt["name"], receipt["size"], receipt["sha256"]) == (
            "acquisition.zip",
            len(blob),
            hashlib.sha256(blob).hexdigest(),
        )
        choice = {
            "revision": info["revision"],
            "analyst": "Alex",
            "descriptions": {receipt["key"]: "Collected records, reviewed by duty analyst."},
        }
        info = http.put(base + "/information", json=choice).raise_for_status().json()
        assert info["analyst"] == "Alex" and info["archives"][0]["description"].startswith(
            "Collected"
        )
        assert http.put(base + "/information", json=choice).status_code == 409
        package = http.post(base + "/package").raise_for_status().json()
        package_bytes = http.get(package["url"]).raise_for_status().content
        copied = (
            http.post(
                "/api/cases/import-package", files={"file": ("handoff.fireblade", package_bytes)}
            )
            .raise_for_status()
            .json()
        )
        after = http.get(f"/api/cases/{copied['id']}/information").raise_for_status().json()
        assert after["analyst"] == "Alex" and after["archives"] == info["archives"]


def test_repeated_archive_names_keep_the_original_name_and_separate_receipts(tmp_path):
    with TestClient(create_app(tmp_path)) as http:
        created = http.post("/api/cases", json={"name": "Repeat acquisition"}).json()
        base = f"/api/cases/{created['id']}"
        digests = []
        for number in range(2):
            payload = io.BytesIO()
            with zipfile.ZipFile(payload, "w") as archive:
                archive.writestr("records.csv", f"Host,Event\ntraining,event {number}\n")
            content = payload.getvalue()
            digests.append(hashlib.sha256(content).hexdigest())
            http.post(
                base + "/upload", files={"file": ("acquisition.zip", content)}
            ).raise_for_status()
        receipts = http.get(base + "/information").raise_for_status().json()["archives"]
        assert [receipt["name"] for receipt in receipts] == ["acquisition.zip"] * 2
        assert {receipt["sha256"] for receipt in receipts} == set(digests)
        assert receipts[0]["key"] != receipts[1]["key"]


def test_archive_changed_during_extraction_publishes_neither_members_nor_a_verified_receipt(
    tmp_path, monkeypatch
):
    from pathlib import Path

    from fireblade.core import archives
    from fireblade.core.collection import Collection, ToolPack
    from fireblade.web.case_information import _archives

    incoming = tmp_path / "input"
    incoming.mkdir()
    (incoming / "retained.csv").write_text("Name,Result\nIndependent,Valid\n")
    source = incoming / "acquisition.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("first.csv", "Machine,Value\nOriginal,1\n")

    extract = archives.extract

    def replacement(path, *args, **kwargs):
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("replacement.csv", "Machine,Value\nReplacement,Another record\n")
        return extract(path, *args, **kwargs)

    monkeypatch.setattr(archives, "extract", replacement)
    folder = tmp_path / "case"
    output = folder / "collections" / "import-example"
    report = Collection(incoming, output, ToolPack(tmp_path / "tools")).parse()
    record = next(item for item in report["files"] if Path(item["path"]).name == source.name)
    assert record["status"] == "attention" and "changed" in record["reason"]
    assert not list(output.rglob("replacement.csv"))
    assert any(Path(item["source"]["path"]).name == "retained.csv" for item in report["documents"])
    (receipt,) = _archives(folder)
    assert receipt["name"] == source.name and not receipt["sha256"] and receipt["size"] is None
