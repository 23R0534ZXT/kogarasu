"""Downloads serve the verified inode if a case removes its published path."""

import sys

from fastapi.testclient import TestClient
from pytest import mark
from test_memory_jobs import create_case, wait_run, worker_command

from fireblade.web.server import create_app

pytestmark = mark.skipif(
    sys.platform != "linux", reason="Memory downloads use Linux /proc file descriptors"
)


@mark.parametrize(
    ("kind", "use_range", "replace"),
    [("extraction", True, False), ("result", False, True), ("yara", True, True)],
)
def test_memory_download_survives_unlink_after_verification(tmp_path, kind, use_range, replace):
    root = tmp_path / "cases"
    app = create_app(root, memory_worker=worker_command(tmp_path))
    race = {}

    class DeleteBeforeBody:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope.get("path") == race.get("route"):
                scope = {**scope, "extensions": {"http.response.pathsend": {}}}

            async def remove_path(message):
                assert message["type"] != "http.response.pathsend"
                if message["type"] == "http.response.start" and scope.get("path") == race.get(
                    "route"
                ):
                    race["path"].unlink()
                    if replace:
                        race["path"].write_bytes(b"X" * len(race["original"]))
                    race["removed"] = True
                await send(message)

            await self.app(scope, receive, remove_path)

    app.add_middleware(DeleteBeforeBody)
    with TestClient(app) as client:
        case_id = create_case(client, "Memory download race")
        url = f"/api/cases/{case_id}/memory"
        source = (
            client.post(
                f"{url}/sources",
                params={"name": "sample.raw", "os": "windows"},
                headers={"content-type": "application/octet-stream"},
                content=b"capture",
            )
            .raise_for_status()
            .json()
        )
        operation = {"extraction": "extract", "result": "plugins", "yara": "yara"}[kind]
        request = {"source_id": source["id"], "operation": operation}
        if kind == "yara":
            request["options"] = {"rules": ["rule example { condition: true }"]}
        else:
            request["plugins"] = [{"id": "windows.pslist.PsList", "parameters": {"pid": 8}}]
        run = client.post(f"{url}/runs", json=request).raise_for_status().json()
        finished = wait_run(client, url, run["id"], {"complete"})
        collection = root / case_id / "collections"
        if kind == "extraction":
            [entry] = finished["files"]
            route = f"{url}/runs/{run['id']}/files/{entry['id']}"
            [path] = collection.rglob("*.artifact")
        else:
            [entry] = finished["results"]
            route = (
                f"{url}/yara-scans/{run['id']}/download"
                if kind == "yara"
                else f"{url}/runs/{run['id']}/results/{entry['plugin_id']}/download"
            )
            [path] = collection.rglob("*.csv")
        original = path.read_bytes()
        race.update(route=route, path=path, original=original)
        response = client.get(route, headers={"Range": "bytes=2-6"} if use_range else {})
        assert race["removed"]
        assert response.status_code == (206 if use_range else 200)
        assert response.content == (original[2:7] if use_range else original)
        assert response.headers["accept-ranges"] == "bytes"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        if use_range:
            assert response.headers["content-range"] == f"bytes 2-6/{len(original)}"
