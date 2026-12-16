"""Memory archive endpoints keep the original and selected member case-owned."""

import os
from io import BytesIO
from sys import executable
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from fireblade.web.server import create_app

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")


def test_memory_archive_listing_and_extraction_are_case_scoped(tmp_path):
    with TestClient(create_app(tmp_path / "cases", memory_worker=[executable])) as client:
        case = client.post("/api/cases", json={"name": "Archive"}).raise_for_status().json()["id"]
        other = (
            client.post("/api/cases", json={"name": "Other archive"})
            .raise_for_status()
            .json()["id"]
        )
        prefix = f"/api/cases/{case}/memory"
        archive = BytesIO()
        with ZipFile(archive, "w") as stream:
            stream.writestr("capture/HOST-01.raw", b"fixture-capture")
            stream.writestr("readme.txt", b"not a capture")
        source = (
            client.post(
                f"{prefix}/sources",
                params={"name": "captured.bundle", "os": "windows"},
                headers={"content-type": "application/octet-stream"},
                content=archive.getvalue(),
            )
            .raise_for_status()
            .json()
        )
        url = f"{prefix}/sources/{source['id']}/members"
        rejected = client.post(f"{prefix}/runs", json={"source_id": source["id"], "plugins": []})
        assert rejected.status_code == 400
        assert "extract a memory image" in rejected.json()["detail"]
        members = client.get(url).raise_for_status().json()
        assert members["format"] == "zip"
        [member] = members["members"]
        assert member["name"] == "capture/HOST-01.raw"
        assert (
            client.get(f"/api/cases/{other}/memory/sources/{source['id']}/members").status_code
            == 404
        )
        result = (
            client.post(url, json={"member_id": member["id"], "os": "linux"})
            .raise_for_status()
            .json()
        )
        assert result["os"] == "linux"
        assert result["archive"]["sha256"] == source["sha256"]
        assert {record["id"] for record in client.get(prefix).json()["sources"]} == {
            source["id"],
            result["id"],
        }
