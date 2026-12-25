"""Memory runs use real case storage and the native analysis grid."""

import errno
import hashlib
import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fireblade.web import memory_jobs
from fireblade.web.memory_sources import MemorySources
from fireblade.web.server import create_app

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="The Host worker targets Linux")

WORKER = r"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

PARTIAL_TIMELINE = False

if sys.argv[1] == "catalog":
    print(json.dumps([
        {"id": plugin, "title": plugin, "category": "Processes", "parameters": {},
         "extraction": {"required": ["pid"], "parameters": {"pid": {"type": "integer"}}}}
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
source = Path(plan["source_path"])
assert source.read_bytes() == b"capture"
observed = source.stat()
assert plan["source_identity"] == [
    observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns, observed.st_ctime_ns,
]
if plan["operation"] == "yara":
    plugin_id = "volatility3.plugins.yarascan.YaraScan"
elif plan["operation"] == "timeline":
    assert not plan["plugins"]
    plugin_id = "volatility3.plugins.timeliner.Timeliner"
else:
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
if plan["operation"] == "timeline" and PARTIAL_TIMELINE:
    manifest["results"][0].update(status="partial", error="Timeline source PsScan failed")
if plan["operation"] == "extract":
    contents = b"test artifact"
    (parsed.output / "sample.bin").write_bytes(contents)
    manifest["files"].append({"plugin_id": plugin_id, "file": "sample.bin", "title": "sample.bin",
        "sha256": hashlib.sha256(contents).hexdigest(), "size": len(contents)})
(parsed.output / "manifest.json").write_text(json.dumps(manifest))
"""


def worker_command(tmp_path, *, partial_timeline=False):
    script = tmp_path / "memory_oracle.py"
    script.write_text(
        WORKER.replace("PARTIAL_TIMELINE = False", f"PARTIAL_TIMELINE = {partial_timeline!r}"),
        encoding="utf-8",
    )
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
        assert replay["timeout"] == 180
        assert client.get(f"/api/cases/{case_id}").json()["analysis_count"] == 2


def test_memory_listing_scans_the_current_grid_index_once(tmp_path, monkeypatch):
    app = create_app(tmp_path / "cases", memory_worker=worker_command(tmp_path))
    library = app.state.library
    with TestClient(app) as client:
        case_id = create_case(client, "Memory history")
        url, _, first = start_run(client, case_id, "memory-first")
        first = wait_run(client, url, first["id"], {"complete"})
        _, _, second = start_run(client, case_id, "memory-second")
        second = wait_run(client, url, second["id"], {"complete"})
        assert [item["analysis_index"] for item in first["results"]] == [0, 1]
        assert [item["analysis_index"] for item in second["results"]] == [2, 3]
        library.reorder_analyses(case_id, [3, 2, 1, 0])

        scans = 0
        analyses = library._analyses

        def observe_session_scan(*args, **kwargs):
            nonlocal scans
            scans += 1
            return analyses(*args, **kwargs)

        monkeypatch.setattr(library, "_analyses", observe_session_scan)
        listing = client.get(url).raise_for_status().json()
        runs = {run["id"]: run for run in listing["runs"]}
        for recorded, indices in ((first, [3, 2]), (second, [1, 0])):
            run = runs[recorded["id"]]
            assert run["status"] == "complete"
            results = run["results"]
            assert [item["analysis_index"] for item in results] == indices
            assert [item["recorded_path"] for item in results] == [
                item["recorded_path"] for item in recorded["results"]
            ]
        assert scans == 1

        library.reorder_analyses(case_id, [3, 2, 1, 0])
        scans = 0
        listing = client.get(url).raise_for_status().json()
        runs = {run["id"]: run for run in listing["runs"]}
        for recorded in (first, second):
            assert [
                (item["analysis_index"], item["recorded_path"])
                for item in runs[recorded["id"]]["results"]
            ] == [(item["analysis_index"], item["recorded_path"]) for item in recorded["results"]]
        assert scans == 1


def test_plugin_sequence_hashes_the_capture_once(tmp_path, monkeypatch):
    verify_file = MemorySources._verify_open_file
    hashed = []

    def track_digest(stream, record, verify=True, **options):
        if verify and record["sha256"] == hashlib.sha256(b"capture").hexdigest():
            hashed.append(record["id"])
        return verify_file(stream, record, verify, **options)

    monkeypatch.setattr(MemorySources, "_verify_open_file", staticmethod(track_digest))
    with TestClient(
        create_app(tmp_path / "cases", memory_worker=worker_command(tmp_path))
    ) as client:
        case_id = create_case(client, "Multi-plugin memory case")
        url, spec, run = start_run(client, case_id, timeout=600)
        complete = wait_run(client, url, run["id"], {"complete"})
        assert complete["timeout"] == 600
        assert client.get(url).raise_for_status().json()["runs"][0]["timeout"] == 600
        assert len(complete["results"]) == 2
        assert hashed == [spec["source_id"]]


def test_can_cancel_during_capture_verification_before_starting_worker(tmp_path, monkeypatch):
    from threading import Event

    from fireblade.web import memory_jobs

    verify_file = MemorySources._verify_open_file
    started, release = Event(), Event()
    worker = memory_jobs.MemoryRuns._worker
    launches = []

    def delay_digest(stream, record, verify=True, **options):
        if verify and record["sha256"] == hashlib.sha256(b"capture").hexdigest():
            started.set()
            assert release.wait(5), "The digest did not receive its release signal."
        return verify_file(stream, record, verify, **options)

    def track_worker(self, *args, **kwargs):
        launches.append(True)
        return worker(self, *args, **kwargs)

    monkeypatch.setattr(MemorySources, "_verify_open_file", staticmethod(delay_digest))
    monkeypatch.setattr(memory_jobs.MemoryRuns, "_worker", track_worker)
    with TestClient(
        create_app(tmp_path / "cases", memory_worker=worker_command(tmp_path))
    ) as client:
        case_id = create_case(client, "Cancel capture verification")
        url, _, run = start_run(client, case_id)
        try:
            assert started.wait(4), "The Host did not begin checking the capture."
            client.post(f"{url}/runs/{run['id']}/cancel").raise_for_status()
        finally:
            release.set()
        cancelled = wait_run(client, url, run["id"], {"cancelled"})
        assert launches == []
        assert cancelled["progress"]["completed"] == 0 and not cancelled["results"]


@pytest.mark.parametrize("partial_timeline", [False, True])
def test_memory_run_can_include_a_timeline_with_its_artifacts(tmp_path, partial_timeline):
    with TestClient(
        create_app(
            tmp_path / "cases",
            memory_worker=worker_command(tmp_path, partial_timeline=partial_timeline),
        )
    ) as client:
        case_id = create_case(client, "Memory analysis and timeline")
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
        request = {
            "source_id": source["id"],
            "plugins": [{"id": "windows.pslist.PsList"}],
            "include_timeline": True,
            "request_id": "timeline-with-artifacts",
        }
        run = client.post(f"{url}/runs", json=request).raise_for_status().json()
        assert run["include_timeline"] is True
        assert run["progress"]["total"] == 2
        complete = wait_run(client, url, run["id"], {"complete"})
        assert complete["progress"]["completed"] == 2
        assert [result["operation"] for result in complete["results"]] == ["plugins", "timeline"]
        assert all(result["analysis_index"] is not None for result in complete["results"])
        timeline = complete["results"][1]
        assert timeline["status"] == ("partial" if partial_timeline else "complete")
        assert timeline["row_count"] == 2
        if partial_timeline:
            assert timeline["error"] == "Timeline source PsScan failed"
        statistics = (
            client.get(f"{url}/sources/{source['id']}/statistics").raise_for_status().json()
        )
        assert statistics["statuses"]["partial"] == int(partial_timeline)
        replay = client.post(f"{url}/runs", json=request).raise_for_status().json()
        assert replay["id"] == run["id"]
        assert client.get(f"/api/cases/{case_id}").json()["analysis_count"] == 2
        assert (
            client.post(
                f"{url}/runs",
                json=request
                | {
                    "operation": "timeline",
                    "request_id": "invalid-combination",
                },
            ).status_code
            == 400
        )


def test_capture_changed_during_a_worker_is_never_published(tmp_path):
    root = tmp_path / "cases"
    with TestClient(create_app(root, memory_worker=worker_command(tmp_path))) as client:
        case_id = create_case(client, "Memory capture changed during analysis")
        folder = root / case_id
        url, spec, run = start_run(client, case_id, timeout=3)
        receipt_root = folder / "memory" / "runs" / run["id"]
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            logs = list(receipt_root.glob("attempt-1/unit-0/worker-*/worker.log"))
            if logs and "plugin_started" in logs[0].read_text():
                break
            time.sleep(0.01)
        else:
            pytest.fail("The first memory worker did not start.")
        capture = folder / "evidence" / "memory" / f"{spec['source_id']}.data"
        capture.chmod(0o600)
        capture.write_bytes(b"changed")
        failed = wait_run(client, url, run["id"], {"failed"})
        assert all(result["status"] == "error" for result in failed["results"])
        assert "changed after it was acquired" in failed["error"]
        assert client.get(f"/api/cases/{case_id}").json()["analysis_count"] == 0


def test_remove_one_extraction_preserves_its_receipt_grid_and_capture(tmp_path, monkeypatch):
    from fireblade.web import memory_jobs

    root = tmp_path / "cases"
    worker = worker_command(tmp_path)
    app = create_app(root, memory_worker=worker)
    with TestClient(app) as client:
        case_id = create_case(client, "Extracted file")
        other = create_case(client, "Another case")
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
                    "operation": "extract",
                    "plugins": [{"id": "windows.pslist.PsList", "parameters": {"pid": 8}}],
                },
            )
            .raise_for_status()
            .json()
        )
        finished = wait_run(client, url, run["id"], {"complete"})
        [file] = finished["files"]
        artifact = f"runs/{run['id']}/files/{file['id']}"
        assert client.get(f"{url}/{artifact}").content == b"test artifact"
        stored = next((root / case_id / "collections").rglob("*.artifact"))
        assert client.delete(f"/api/cases/{other}/memory/{artifact}").status_code == 404
        stored.write_bytes(b"changed bytes")
        assert client.delete(f"{url}/{artifact}").status_code == 400
        assert stored.read_bytes() == b"changed bytes"
        stored.write_bytes(b"test artifact")
        with monkeypatch.context() as fault:

            def unavailable_report(*_):
                raise OSError("temporary report write failure")

            fault.setattr(memory_jobs, "atomic_json", unavailable_report)
            assert client.delete(f"{url}/{artifact}").status_code == 400
        assert not stored.exists()
        library = app.state.library
        library.export_package(case_id, include_sources=False)
        restored_id = library.import_package(library.package_file(case_id))["id"]
        restored = (
            client.get(f"/api/cases/{restored_id}/memory/runs/{run['id']}")
            .raise_for_status()
            .json()
        )
        assert restored["files"][0]["removed_at"]
        assert client.delete(f"{url}/{artifact}").status_code == 204
        assert client.delete(f"{url}/{artifact}").status_code == 204
        assert client.get(f"{url}/{artifact}").status_code == 404
        assert not stored.exists()
        assert client.get(f"/api/cases/{case_id}").json()["analysis_count"] == 1
        assert MemorySources(root / case_id).source_path(source["id"]).read_bytes() == b"capture"

    with TestClient(create_app(root, memory_worker=worker)) as client:
        [removed] = client.get(f"{url}/runs/{run['id']}").raise_for_status().json()["files"]
        assert removed["removed_at"] and removed["sha256"] == file["sha256"]


def test_clear_yara_removes_only_the_scan_grid_and_csv(tmp_path):
    root = tmp_path / "cases"
    worker = worker_command(tmp_path)
    app = create_app(root, memory_worker=worker)
    with TestClient(app) as client:
        case_id = create_case(client, "Case with a memory scan")
        url, spec, ordinary = start_run(client, case_id)
        wait_run(client, url, ordinary["id"], {"complete"})
        run = (
            client.post(
                f"{url}/runs",
                json={
                    "source_id": spec["source_id"],
                    "operation": "yara",
                    "options": {"rules": ["rule example { condition: true }"]},
                },
            )
            .raise_for_status()
            .json()
        )
        request = f"{url}/runs/{run['id']}"
        [result] = wait_run(client, url, run["id"], {"complete"})["results"]
        collection = Path(result["recorded_path"]).parents[1]
        [csv_path] = (collection / "results").glob("*.csv")
        download = f"{request}/results/{result['plugin_id']}/download"
        assert client.get(download, params={"attempt": 1}).is_success
        assert client.get(download, params={"attempt": 2}).status_code == 404
        assert client.delete(f"{url}/runs/{ordinary['id']}").status_code == 409
        library = app.state.library
        library.export_package(case_id, include_sources=False)
        restored_id = library.import_package(library.package_file(case_id))["id"]
        restored_url = f"/api/cases/{restored_id}/memory/runs/{run['id']}"
        restored = client.get(restored_url).raise_for_status().json()
        restored_grid = Path(restored["results"][0]["recorded_path"])
        assert restored_grid.is_file()
        assert client.delete(restored_url).status_code == 204
        assert not restored_grid.exists()
        assert client.get(f"/api/cases/{restored_id}").json()["analysis_count"] == 2
        assert client.delete(request).status_code == 204
        assert client.delete(request).status_code == 204
        assert client.get(download).status_code == 404
        assert not csv_path.exists() and not Path(result["recorded_path"]).exists()
        assert client.get(f"/api/cases/{case_id}").json()["analysis_count"] == 2
        assert (
            MemorySources(root / case_id).source_path(spec["source_id"]).read_bytes() == b"capture"
        )

    with TestClient(create_app(root, memory_worker=worker)) as client:
        record = client.get(request).raise_for_status().json()
        assert record["removed_at"]
        assert record["results"][0]["sha256"] == result["sha256"]
        assert record["results"][0]["analysis_index"] is None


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


def test_transported_paused_run_resumes_into_a_distinct_collection(tmp_path, monkeypatch):
    from threading import Event

    from fireblade.web.memory_jobs import MemoryRuns

    started, release = Event(), Event()
    prepare = MemoryRuns._prepare_unit

    def hold_first_plugin(self, *args, **kwargs):
        if not started.is_set():
            started.set()
            assert release.wait(5), "The first plug-in was not released."
        return prepare(self, *args, **kwargs)

    monkeypatch.setattr(MemoryRuns, "_prepare_unit", hold_first_plugin)
    app = create_app(tmp_path / "cases", memory_worker=worker_command(tmp_path))
    library = app.state.library

    def transport(case_id):
        deadline = time.monotonic() + 5
        while client.get("/health").json()["busy"] and time.monotonic() < deadline:
            time.sleep(0.02)
        library.export_package(case_id, include_sources=True)
        return library.import_package(library.package_file(case_id))["id"]

    with TestClient(app) as client:
        case_id = create_case(client, "Portable paused memory")
        url, _, run = start_run(client, case_id)
        run_id = run["id"]
        try:
            assert started.wait(5), "The Host did not prepare the first plug-in."
            client.post(f"{url}/runs/{run_id}/pause").raise_for_status()
        finally:
            release.set()
        paused = wait_run(client, url, run_id, {"paused"})
        [first] = paused["results"]

        transported = transport(case_id)
        next_url = f"/api/cases/{transported}/memory"
        restored = wait_run(client, next_url, run_id, {"paused"})
        assert restored["attempt"] == first["attempt"]
        client.post(f"{next_url}/runs/{run_id}/resume").raise_for_status()
        wait_run(client, next_url, run_id, {"complete"})

        transported_again = transport(transported)
        final_url = f"/api/cases/{transported_again}/memory"
        completed = wait_run(client, final_url, run_id, {"complete"})
        [listed] = client.get(final_url).raise_for_status().json()["runs"]
        assert listed == completed
        [old, new] = completed["results"]
        assert old["sha256"] == first["sha256"]
        assert (old["attempt"], new["attempt"]) == (first["attempt"], first["attempt"] + 1)
        assert len(library.library.read(transported_again)["collections"]) == 2
        for index, result in enumerate((old, new)):
            assert result["analysis_index"] == index
            assert library.rows(transported_again, index)["total"] == 2


def test_symbol_removal_respects_a_paused_runs_symbol_snapshot(tmp_path):
    with TestClient(
        create_app(tmp_path / "cases", memory_worker=worker_command(tmp_path))
    ) as client:
        case_id = create_case(client, "Case with a pinned symbol")
        prefix = f"/api/cases/{case_id}/memory"
        symbol = (
            client.post(
                f"{prefix}/symbols",
                params={"name": "kernel.json", "os": "windows"},
                headers={"content-type": "application/octet-stream"},
                content=b"{}",
            )
            .raise_for_status()
            .json()
        )
        url, _, run = start_run(client, case_id, timeout=3)
        run_id = run["id"]
        wait_run(client, url, run_id, {"running"})
        client.post(f"{url}/runs/{run_id}/pause").raise_for_status()
        wait_run(client, url, run_id, {"paused"})
        removal = f"{prefix}/symbols/{symbol['id']}"
        blocked = client.delete(removal)
        assert blocked.status_code == 409 and "resum" in blocked.json()["detail"]
        client.post(f"{url}/runs/{run_id}/cancel").raise_for_status()
        assert client.delete(removal).status_code == 204
        assert client.delete(removal).status_code == 204
        assert client.get(prefix).raise_for_status().json()["symbols"] == []


def test_source_removal_keeps_sources_linked_to_a_run(tmp_path):
    root = tmp_path / "cases"
    with TestClient(create_app(root, memory_worker=worker_command(tmp_path))) as client:
        case_id = create_case(client, "Case with a memory proof")
        url, spec, run = start_run(client, case_id)
        wait_run(client, url, run["id"], {"complete"})
        unused = (
            client.post(
                f"{url}/sources",
                params={"name": "unused.raw", "os": "windows"},
                headers={"content-type": "application/octet-stream"},
                content=b"unused fixture",
            )
            .raise_for_status()
            .json()
        )
        assert client.delete(f"{url}/sources/{spec['source_id']}").status_code == 409
        indicator = (
            client.post(
                f"{url}/indicators",
                json={
                    "source_id": unused["id"],
                    "value": "198.51.100.14",
                    "kind": "ip",
                },
            )
            .raise_for_status()
            .json()
        )
        assert client.delete(f"{url}/sources/{unused['id']}").status_code == 409
        assert (
            client.delete(f"{url}/indicators/{indicator['id']}/sources/{unused['id']}").status_code
            == 204
        )
        assert client.delete(f"{url}/sources/{unused['id']}").status_code == 204
        assert client.delete(f"{url}/sources/{unused['id']}").status_code == 204
        assert [item["id"] for item in client.get(url).json()["sources"]] == [spec["source_id"]]
        assert (
            MemorySources(root / case_id).source_path(spec["source_id"]).read_bytes() == b"capture"
        )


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


@pytest.fixture
def default_catalog_pack(tmp_path, monkeypatch):
    catalog = tmp_path / "worker-pack" / "catalog"
    catalog.mkdir(parents=True)
    started = tmp_path / "catalog-worker-started"
    command = worker_command(tmp_path)
    script = Path(command[1])
    script.write_text(f"from pathlib import Path\nPath({str(started)!r}).touch()\n" + WORKER)
    monkeypatch.setattr(memory_jobs, "WORKER", tuple(command))
    monkeypatch.setattr(memory_jobs, "WORKER_CATALOG", catalog)
    return catalog, started


def test_bundled_catalog_is_shared_by_cases_without_starting_the_worker(
    tmp_path, default_catalog_pack
):
    catalog, started = default_catalog_pack
    windows = [{"id": "windows.pslist.PsList", "parameters": {"pid": {"type": "array"}}}]
    linux = [{"id": "linux.pslist.PsList", "available": True}]
    (catalog / "windows.json").write_text(json.dumps(windows))
    (catalog / "linux.json").write_text(json.dumps(linux))

    with TestClient(create_app(tmp_path / "cases")) as client:
        assert client.get("/health").is_success
        assert not started.exists()
        case_a = create_case(client, "Memory case A")
        case_b = create_case(client, "Memory case B")
        url = f"/api/cases/{case_a}/memory/catalog"
        assert client.get(url, params={"os": "windows"}).raise_for_status().json() == {
            "plugins": windows
        }
        assert client.get(url, params={"os": "linux"}).raise_for_status().json() == {
            "plugins": linux
        }
        assert client.get(url, params={"os": "../windows"}).status_code == 422
        (catalog / "windows.json").unlink()
        other = f"/api/cases/{case_b}/memory/catalog"
        assert client.get(other, params={"os": "windows"}).raise_for_status().json() == {
            "plugins": windows
        }
        assert not started.exists()


@pytest.mark.parametrize("custom", [False, True], ids=["legacy-image", "custom-worker"])
def test_catalog_fallback_for_legacy_image_and_custom_worker(
    tmp_path, default_catalog_pack, custom
):
    catalog, started = default_catalog_pack
    command = None
    if custom:
        (catalog / "windows.json").write_text('[{"id":"windows.hidden.BundledOnly"}]')
        command = list(memory_jobs.WORKER)
    else:
        catalog.rmdir()
    with TestClient(create_app(tmp_path / "cases", memory_worker=command)) as client:
        case_id = create_case(client, "Worker fallback")
        url = f"/api/cases/{case_id}/memory/catalog"
        assert not started.exists()
        response = client.get(url, params={"os": "windows"}).raise_for_status().json()
        assert [entry["id"] for entry in response["plugins"]] == [
            "windows.pslist.PsList",
            "windows.pstree.PsTree",
        ]
        assert started.exists()


@pytest.mark.parametrize("invalid", ["malformed", "wrong-shape", "wrong-id", "oversize", "symlink"])
def test_bad_bundled_catalog_fails_closed(tmp_path, default_catalog_pack, invalid):
    catalog, started = default_catalog_pack
    path = catalog / "windows.json"
    if invalid == "oversize":
        with path.open("wb") as stream:
            stream.write(b"[]")
            stream.write(b" " * memory_jobs.MAX_RECORD)
    elif invalid == "symlink":
        outside = tmp_path / "unbundled.json"
        outside.write_text('[{"id":"windows.pslist.PsList"}]')
        path.symlink_to(outside)
    else:
        path.write_text(
            {"malformed": "{", "wrong-shape": "{}", "wrong-id": '[{"id":"../wrong"}]'}[invalid]
        )
    with TestClient(create_app(tmp_path / "cases")) as client:
        assert client.get("/health").is_success
        case_id = create_case(client, "Invalid catalogue")
        url = f"/api/cases/{case_id}/memory/catalog"
        assert client.get(url, params={"os": "windows"}).status_code == 503
        assert not started.exists()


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


@pytest.mark.parametrize("phase", ["copy", "session"])
def test_disk_full_during_memory_publication_preserves_the_attempt_for_resume(
    tmp_path, monkeypatch, phase
):
    root = tmp_path / "cases"
    worker = worker_command(tmp_path)
    app = create_app(root, memory_worker=worker)

    def disk_full(collection, report):
        assert report["kind"] == "memory"
        assert (collection / "collection.json").is_file()
        raise OSError(errno.ENOSPC, "Controlled disk-full during publication")

    open_path = Path.open

    def full_on_copy(path, mode="r", *args, **kwargs):
        if mode == "xb" and path.suffix == ".csv" and path.parents[1].name.startswith(".memory-"):
            raise OSError(errno.ENOSPC, "Controlled disk-full during result copy")
        return open_path(path, mode, *args, **kwargs)

    with TestClient(app) as client:
        case_id = create_case(client, "Disk full during memory publication")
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
        with monkeypatch.context() as fault:
            if phase == "session":
                fault.setattr(app.state.library, "_restore_committed_collection_session", disk_full)
            else:
                fault.setattr(Path, "open", full_on_copy)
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
            run_id = run["id"]
            interrupted = wait_run(client, url, run_id, {"interrupted"})
        assert interrupted["results"] == []
        assert interrupted["progress"]["completed"] == 0
        assert "space" in interrupted["error"].lower()

    folder = root / case_id
    run_folder = folder / "memory" / "runs" / run_id
    [manifest] = run_folder.rglob("manifest.json")
    saved = json.loads((run_folder / "run.json").read_bytes())
    assert saved["pending"]["sha256"] == hashlib.sha256(manifest.read_bytes()).hexdigest()
    MemorySources(folder).source_path(source["id"]).unlink()

    with TestClient(create_app(root, memory_worker=worker)) as client:
        client.post(f"{url}/runs/{run_id}/resume").raise_for_status()
        recovered = wait_run(client, url, run_id, {"complete"})
        assert recovered["attempt"] == run["attempt"]
        [result] = recovered["results"]
        assert result["status"] == "complete" and result["row_count"] == 2
        assert result["analysis_index"] == 0
        assert client.get(f"/api/cases/{case_id}").raise_for_status().json()["analysis_count"] == 1


@pytest.mark.parametrize(
    ("committed", "replacement"),
    [(False, None), (True, None), (False, "symlink"), (False, "different manifest")],
)
def test_cancelling_interrupted_publication_releases_only_worker_staging(
    tmp_path, monkeypatch, committed, replacement
):
    from fireblade.web import memory_results

    root = tmp_path / "cases"
    app = create_app(root, memory_worker=worker_command(tmp_path))
    library = app.state.library

    def disk_full(*args):
        raise OSError(errno.ENOSPC, "Controlled disk full during publication")

    publish_import = library._publish_import

    def disk_full_after_publish(*args, **kwargs):
        publish_import(*args, **kwargs)
        disk_full()

    with TestClient(app) as client:
        case_id = create_case(client, "Cancelled memory publication")
        with monkeypatch.context() as fault:
            if committed:
                fault.setattr(library, "_publish_import", disk_full_after_publish)
            else:
                fault.setattr(memory_results, "_copy_verified", disk_full)
            url, spec, run = start_run(client, case_id)
            wait_run(client, url, run["id"], {"interrupted"})

        deadline = time.monotonic() + 5
        while client.get("/health").json()["busy"] and time.monotonic() < deadline:
            time.sleep(0.02)
        folder = root / case_id
        receipt = folder / "memory" / "runs" / run["id"] / "run.json"
        before = json.loads(receipt.read_bytes())
        pending = before["pending"]
        unit = receipt.parent / f"attempt-{before['attempt']}" / f"unit-{pending['unit']}"
        work = unit / pending["work"]
        assert (work / "output" / "manifest.json").is_file()
        other = unit / "worker-other" / "marker"
        other.parent.mkdir()
        other.write_bytes(b"unrelated")
        if replacement == "symlink":
            moved = tmp_path / "outside-unit"
            unit.rename(moved)
            unit.symlink_to(moved, target_is_directory=True)
        elif replacement == "different manifest":
            (work / "output" / "manifest.json").write_bytes(b"different bytes")
        published = {path: path.read_bytes() for path in (folder / "collections").rglob("*.csv")}
        assert bool(published) is committed

        run_url = f"{url}/runs/{run['id']}"
        assert client.post(f"{run_url}/cancel").raise_for_status().json()["status"] == "cancelled"
        assert client.post(f"{run_url}/resume").status_code == 409
        assert json.loads(receipt.read_bytes())["pending"] == pending
        assert work.exists() is (replacement is not None)
        assert other.read_bytes() == b"unrelated"
        assert all(path.read_bytes() == original for path, original in published.items())
        assert MemorySources(folder).source_path(spec["source_id"]).read_bytes() == b"capture"

        library.export_package(case_id, include_sources=False)
        restored = library.import_package(library.package_file(case_id))["id"]
        imported = (
            client.get(f"/api/cases/{restored}/memory/runs/{run['id']}").raise_for_status().json()
        )
        assert imported["status"] == "cancelled"
        assert len(imported["results"]) == int(committed)
        if committed:
            assert imported["results"][0]["operation"] == "plugins"


@pytest.mark.parametrize("registered,tampered", [(False, False), (False, True), (True, False)])
def test_package_recovers_committed_memory_before_the_case_register_is_written(
    tmp_path, monkeypatch, registered, tampered
):
    root = tmp_path / "cases"
    app = create_app(root, memory_worker=worker_command(tmp_path))
    library = app.state.library
    restore_session = library._restore_committed_collection_session

    def disk_full(collection, report):
        assert (collection / "collection.json").is_file()
        assert report["kind"] == "memory"
        if registered and len(report["memory_results"]) == 1:
            return restore_session(collection, report)
        raise OSError(errno.ENOSPC, "Controlled disk full before the case register")

    with TestClient(app) as client:
        case_id = create_case(client, "Memory with an unregistered committed grid")
        with monkeypatch.context() as fault:
            fault.setattr(library, "_restore_committed_collection_session", disk_full)
            url, spec, run = start_run(client, case_id)
            wait_run(client, url, run["id"], {"interrupted"})

        deadline = time.monotonic() + 5
        while client.get("/health").json()["busy"] and time.monotonic() < deadline:
            time.sleep(0.02)
        assert (
            client.post(f"{url}/runs/{run['id']}/cancel").raise_for_status().json()["status"]
            == "cancelled"
        )
        folder = root / case_id
        assert len(library.library.read(case_id)["collections"]) == int(registered)
        assert not list((folder / "memory" / "runs" / run["id"]).rglob("manifest.json"))
        grids = list((folder / "collections").rglob("*.timeline"))
        assert len(grids) == 1 + int(registered)
        original_register = (folder / "case.json").read_bytes()

        def fingerprint(grid):
            with grid.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()

        original_grids = {grid: fingerprint(grid) for grid in grids}

        if tampered:
            [csv] = (folder / "collections").rglob("*.csv")
            csv.write_bytes(b"different bytes")
            with pytest.raises(ValueError, match="memory output has changed"):
                library.export_package(case_id, include_sources=False)
            assert (folder / "case.json").read_bytes() == original_register
            return

        library.export_package(case_id, include_sources=False)
        restored_id = library.import_package(library.package_file(case_id))["id"]
        recovered = (
            client.get(f"/api/cases/{restored_id}/memory/runs/{run['id']}")
            .raise_for_status()
            .json()
        )
        assert recovered["status"] == "cancelled"
        assert len(library.library.read(restored_id)["collections"]) == 1
        assert len(recovered["results"]) == 1 + int(registered)
        for index, result in enumerate(recovered["results"]):
            assert result["operation"] == "plugins" and result["analysis_index"] == index
            assert (
                library.rows(restored_id, index, filters=[(2, "contains", "explorer")])["total"]
                == 1
            )
        assert (folder / "case.json").read_bytes() == original_register
        assert {grid: fingerprint(grid) for grid in grids} == original_grids
        assert MemorySources(folder).source_path(spec["source_id"]).read_bytes() == b"capture"
