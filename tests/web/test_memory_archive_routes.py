"""Memory archive endpoints keep the original and selected member case-owned."""

import asyncio
import gzip
import os
import threading
from io import BytesIO
from sys import executable
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from fireblade.web import memory_archives
from fireblade.web.server import create_app

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")


@pytest.mark.parametrize("offline", [False, True])
def test_memory_archive_listing_and_extraction_are_case_scoped(tmp_path, monkeypatch, offline):
    monkeypatch.setenv("FIREBLADE_OFFLINE", "1" if offline else "0")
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
        other_url = f"/api/cases/{other}/memory/sources/{source['id']}/members"
        selection = {"member_id": member["id"], "os": "linux"}
        assert client.get(other_url).status_code == 404
        assert client.post(other_url, json=selection).status_code == 404
        assert (
            client.post(
                url, json=selection, headers={"Origin": "https://unrelated.invalid"}
            ).status_code
            == 403
        )
        result = client.post(url, json=selection).raise_for_status().json()
        assert result["os"] == "linux"
        assert result["archive"]["sha256"] == source["sha256"]
        assert {record["id"] for record in client.get(prefix).json()["sources"]} == {
            source["id"],
            result["id"],
        }


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_disconnected_archive_request_stops_without_publishing(tmp_path, monkeypatch, method):
    entered = threading.Event()
    disconnected = threading.Event()
    watched_path = ""

    class DisconnectAfterArchiveReadStarts:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope.get("path") != watched_path or scope.get("method") != method:
                return await self.app(scope, receive, send)
            body_complete = False

            async def monitored_receive():
                nonlocal body_complete
                if not body_complete:
                    message = await receive()
                    body_complete = not message.get("more_body")
                    return message
                assert await asyncio.to_thread(entered.wait, 4)
                asyncio.get_running_loop().call_soon(disconnected.set)
                return {"type": "http.disconnect"}

            return await self.app(scope, monitored_receive, send)

    root = tmp_path / "cases"
    app = create_app(root)
    app.add_middleware(DisconnectAfterArchiveReadStarts)
    with TestClient(app) as client:
        case = (
            client.post("/api/cases", json={"name": "Disconnected archive"})
            .raise_for_status()
            .json()["id"]
        )
        prefix = f"/api/cases/{case}/memory"
        source = (
            client.post(
                f"{prefix}/sources",
                params={"name": "capture.raw.gz", "os": "linux"},
                headers={"content-type": "application/octet-stream"},
                content=gzip.compress(b"small memory fixture"),
            )
            .raise_for_status()
            .json()
        )
        url = f"{prefix}/sources/{source['id']}/members"
        payload = {}
        if method == "POST":
            [member] = client.get(url).raise_for_status().json()["members"]
            payload["json"] = {"member_id": member["id"], "os": "linux"}
        watched_path = url
        blocks = memory_archives._blocks

        def allow_disconnect_while_reading(stream):
            chunks = blocks(stream)
            first = next(chunks)
            entered.set()
            disconnected.wait(1)
            yield first
            yield from chunks

        monkeypatch.setattr(memory_archives, "_blocks", allow_disconnect_while_reading)
        response = client.request(method, url, **payload)
        assert response.status_code == 400
        assert disconnected.is_set()
        assert client.get(prefix).raise_for_status().json()["sources"] == [source]
        assert not list((root / case).rglob("*.partial"))
