"""Memory runs use real case storage and the native analysis grid."""

import hashlib
import json
import sys
import time

from fastapi.testclient import TestClient

from fireblade.web.memory_sources import MemorySources
from fireblade.web.server import create_app

WORKER = r"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

if sys.argv[1] == "catalog":
    print(json.dumps([
        {"id": plugin, "title": plugin, "category": "Processes", "parameters": {}}
        for plugin in ("windows.pslist.PsList", "windows.pstree.PsTree")
    ]))
    raise SystemExit(0)

args = argparse.ArgumentParser()
args.add_argument("verb")
args.add_argument("--request", type=Path)
args.add_argument("--output", type=Path)
parsed = args.parse_args()
plan = json.loads(parsed.request.read_text())
assert plan["version"] == 1
assert Path(plan["source_path"]).read_bytes() == b"capture"
plugin_id = plan["plugins"][0]["id"]
print(json.dumps({"event": "plugin_started", "plugin_id": plugin_id}), flush=True)
if plan["options"].get("timeout") == 3:
    time.sleep(0.7)
result = parsed.output / "plugin.csv"
result.write_bytes(b"PID,PPID,Process,Offset\n4,0,System,0x10\n8,4,explorer.exe,0x20\n")
manifest = {"version": 1, "results": [{
    "plugin_id": plugin_id, "title": plugin_id, "status": "complete",
    "file": result.name, "sha256": hashlib.sha256(result.read_bytes()).hexdigest(),
    "row_count": 2,
}], "files": []}
(parsed.output / "manifest.json").write_text(json.dumps(manifest))
"""


def worker_command(tmp_path):
    script = tmp_path / "memory_oracle.py"
    script.write_text(WORKER, encoding="utf-8")
    return [sys.executable, str(script)]


def create_case(client, name):
    return client.post("/api/cases", json={"name": name}).raise_for_status().json()["id"]


def start_run(client, case_id, request_id="analysis-0", **options):
    url = f"/api/cases/{case_id}/memory"
    upload = (
        client.post(
            f"{url}/sources",
            params={"name": "sample.raw", "os": "windows"},
            headers={"content-type": "application/octet-stream"},
            content=b"capture",
        )
        .raise_for_status()
        .json()
    )
    assert upload["sha256"] == hashlib.sha256(b"capture").hexdigest()
    spec = {
        "source_id": upload["id"],
        "plugins": [
            {"id": name, "parameters": {}}
            for name in ("windows.pslist.PsList", "windows.pstree.PsTree")
        ],
        "request_id": request_id,
        "options": options,
    }
    run = client.post(f"{url}/runs", json=spec).raise_for_status().json()
    return url, spec, run


def wait_run(client, url, run_id, expected):
    end = time.monotonic() + 12
    while time.monotonic() < end:
        run = client.get(f"{url}/runs/{run_id}").raise_for_status().json()
        if run["status"] in expected:
            return run
        if run["status"] in {"complete", "failed", "cancelled", "interrupted"}:
            raise AssertionError(run)
        time.sleep(0.04)
    raise AssertionError(run)


def test_native_memory_result_survives_restart_and_request_replay(tmp_path):
    root = tmp_path / "cases"
    worker = worker_command(tmp_path)
    with TestClient(create_app(root, memory_worker=worker)) as client:
        case_id = create_case(client, "Memory case")
        another = create_case(client, "Other case")
        url, spec, run = start_run(client, case_id)
        finished = wait_run(client, url, run["id"], {"complete"})
        first = finished["results"][0]
        grid_url = f"/api/cases/{case_id}/analyses/{first['analysis_index']}/rows"
        rows = client.get(grid_url, params={"search": "explorer"}).raise_for_status().json()
        assert rows["total"] == 1
        assert "explorer.exe" in str(rows["rows"])
        graph = client.get(f"{url}/runs/{run['id']}/explore").raise_for_status().json()
        explorer = next(node for node in graph["nodes"] if node["pid"] == 8)
        assert any(
            row["row_id"] == 2 and row["recorded_path"] == first["recorded_path"]
            for row in explorer["rows"]
        )
        assert client.get(f"/api/cases/{another}/memory/runs/{run['id']}").status_code == 404

    # A portable dossier can retain the result and receipt without the raw capture.
    MemorySources(root / case_id).source_path(spec["source_id"]).unlink()
    with TestClient(create_app(root, memory_worker=[str(tmp_path / "missing")])) as client:
        replay = client.post(f"{url}/runs", json=spec).raise_for_status().json()
        assert replay["id"] == run["id"]
        assert replay["status"] == "complete"
        assert client.get(f"/api/cases/{case_id}").json()["analysis_count"] == 2


def test_pause_waits_for_current_plugin_and_resume_preserves_results(tmp_path):
    with TestClient(
        create_app(tmp_path / "cases", memory_worker=worker_command(tmp_path))
    ) as client:
        case_id = create_case(client, "Paused case")
        url, _, run = start_run(client, case_id, timeout=3)
        run_id = run["id"]
        wait_run(client, url, run_id, {"running"})
        client.post(f"{url}/runs/{run_id}/pause").raise_for_status()
        paused = wait_run(client, url, run_id, {"paused"})
        assert len(paused["results"]) <= 1
        client.post(f"{url}/runs/{run_id}/resume").raise_for_status()
        finished = wait_run(client, url, run_id, {"complete"})
        assert finished["attempt"] == run["attempt"]
        assert len(finished["results"]) == 2


def test_unavailable_runtime_keeps_host_and_case_library_available(tmp_path):
    with TestClient(create_app(tmp_path, memory_worker=[str(tmp_path / "missing")])) as client:
        case_id = create_case(client, "Existing case")
        url = f"/api/cases/{case_id}/memory"
        assert client.get("/health").is_success
        assert client.get(url).raise_for_status().json()["available"] is False
        assert client.get(f"{url}/catalog?os=windows").status_code == 503
        assert (
            client.post(
                f"{url}/sources",
                params={"name": "sample.raw", "os": "windows"},
                headers={
                    "content-type": "application/octet-stream",
                    "origin": "https://example.test",
                },
                content=b"capture",
            ).status_code
            == 403
        )


def test_same_request_id_in_two_cases_keeps_job_controls_case_scoped(tmp_path):
    with TestClient(
        create_app(tmp_path / "cases", memory_worker=worker_command(tmp_path))
    ) as client:
        case_a = create_case(client, "Memory case A")
        case_b = create_case(client, "Memory case B")
        url_a, _, run_a = start_run(client, case_a, request_id="same-key", timeout=3)
        url_b, _, run_b = start_run(client, case_b, request_id="same-key", timeout=3)
        client.post(f"{url_a}/runs/{run_a['id']}/cancel").raise_for_status()
        wait_run(client, url_a, run_a["id"], {"cancelled"})
        completed = wait_run(client, url_b, run_b["id"], {"complete"})
        assert len(completed["results"]) == 2


def test_pending_manifest_reconciles_after_publication_without_reopening_dump(tmp_path):
    root = tmp_path / "cases"
    worker = worker_command(tmp_path)
    with TestClient(create_app(root, memory_worker=worker)) as client:
        case_id = create_case(client, "Interrupted memory case")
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
        run = (
            client.post(
                f"{url}/runs",
                json={
                    "source_id": source["id"],
                    "plugins": [{"id": "windows.pslist.PsList"}],
                },
            )
            .raise_for_status()
            .json()
        )
        complete = wait_run(client, url, run["id"], {"complete"})
        assert complete["results"][0]["analysis_index"] == 0

    folder = root / case_id
    receipt = folder / "memory" / "runs" / run["id"] / "run.json"
    saved = json.loads(receipt.read_text())
    output = receipt.parent / "attempt-1" / "unit-0" / "worker-replay" / "output"
    output.mkdir(parents=True)
    (output / "plugin.csv").write_bytes((folder / saved["results"][0]["storage"]).read_bytes())
    original = {
        key: saved["results"][0][key]
        for key in ("plugin_id", "title", "status", "sha256", "row_count")
    }
    manifest = output / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "results": [original | {"file": "plugin.csv"}],
                "files": [],
            }
        )
    )
    saved.update(
        status="publishing",
        results=[],
        events=[],
        progress={"completed": 0, "total": 1, "plugin": original["plugin_id"]},
        pending={
            "unit": 0,
            "work": "worker-replay",
            "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        },
    )
    receipt.write_text(json.dumps(saved))
    (folder / "evidence" / "memory" / f"{source['id']}.data").unlink()

    with TestClient(create_app(root, memory_worker=worker)) as client:
        client.post(f"{url}/runs/{run['id']}/resume").raise_for_status()
        recovered = wait_run(client, url, run["id"], {"complete"})
        assert recovered["attempt"] == 1
        assert recovered["results"][0]["analysis_index"] == 0
        assert client.get(f"/api/cases/{case_id}").json()["analysis_count"] == 1
