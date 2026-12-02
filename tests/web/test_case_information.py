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
