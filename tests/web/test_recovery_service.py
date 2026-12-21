"""Case recovery is persistent, bounded and never serves unverified outputs."""

import hashlib
import json
import time

import pytest
from _host_requirements import requires_posix_host_store
from fastapi.testclient import TestClient

from fireblade.web.server import create_app


@pytest.fixture
def recovery_case(tmp_path):
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        identifier = client.post("/api/cases", json={"name": "Recovery"}).json()["id"]
        yield client, app.state.library, identifier, tmp_path


def start(client, identifier, payload):
    response = client.post(
        f"/api/cases/{identifier}/tasks", json={"kind": "recovery", "params": payload}
    )
    response.raise_for_status()
    job = response.json()["job"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        task = client.get(f"/api/tasks/{job}").raise_for_status().json()
        if task["status"] not in ("running", "cancelling"):
            return task
        time.sleep(0.01)
    pytest.fail("recovery did not finish")


def fake_engine(source, output, **options):
    data = b"recovered <script>alert(1)</script> document\n"
    output.mkdir(parents=True, exist_ok=True)
    (output / "captured.bin").write_bytes(data)
    return {
        "files": [
            {
                "id": "a" * 32,
                "name": "captured.txt",
                "path": "captured.bin",
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "method": "signature",
                "status": "candidate",
                "offset": 4,
            }
        ],
        "status": "complete",
        "warnings": ["Candidate; original metadata unknown."],
        "engine": {"name": "Test engine", "version": "1"},
        "scope": {"kind": "whole-logical-image"},
        "limits": {},
    }


def make_run(recovery_case, monkeypatch):
    from fireblade.core import recovery

    monkeypatch.setattr(recovery, "run_recovery", fake_engine)
    client, library, identifier, folder = recovery_case
    source = folder / "disk.img"
    source.write_bytes(b"synthetic acquired image")
    task = start(client, identifier, {"source": str(source), "operation": "carve"})
    assert task["status"] == "done", task
    return task["result"]["id"], source


def test_catalogue_requires_a_real_case(recovery_case):
    client, _, identifier, _ = recovery_case
    response = client.get(f"/api/cases/{identifier}/recovery")
    assert response.status_code == 200
    assert response.json()["runs"] == []
    assert "capabilities" in response.json()
    assert client.get(f"/api/cases/{'b' * 32}/recovery").status_code == 404


@requires_posix_host_store
def test_run_retains_fingerprints_and_verified_preview_download(recovery_case, monkeypatch):
    run, source = make_run(recovery_case, monkeypatch)
    client, _, identifier, _ = recovery_case
    base = f"/api/cases/{identifier}/recovery/{run}"
    listing = client.get(base + "/files").raise_for_status().json()
    assert listing["total"] == 1
    entry = listing["files"][0]
    content = client.get(base + f"/files/{entry['id']}/download").raise_for_status()
    assert hashlib.sha256(content.content).hexdigest() == entry["sha256"]
    assert content.headers["content-type"] == "application/octet-stream"
    assert "attachment" in content.headers["content-disposition"]
    preview = client.get(base + f"/files/{entry['id']}/preview").raise_for_status().json()
    assert "<script>" in preview["text"]
    receipt = client.get(base + "/manifest").raise_for_status().json()
    assert (
        receipt["source"]["segments"][0]["sha256"]
        == hashlib.sha256(source.read_bytes()).hexdigest()
    )
    assert source.read_bytes() == b"synthetic acquired image"
    source.unlink()
    assert client.get(base + f"/files/{entry['id']}/download").status_code == 200


@requires_posix_host_store
def test_changed_output_is_never_previewed_or_downloaded(recovery_case, monkeypatch):
    run, _ = make_run(recovery_case, monkeypatch)
    client, library, identifier, _ = recovery_case
    (library.library.folder(identifier) / "recovery" / run / "captured.bin").write_bytes(
        b"tampered"
    )
    base = f"/api/cases/{identifier}/recovery/{run}/files/{'a' * 32}"
    assert client.get(base + "/download").status_code == 409
    assert client.get(base + "/preview").status_code == 409


@requires_posix_host_store
@pytest.mark.parametrize(
    "options",
    [
        {"max_files": 0},
        {"max_files": True},
        {"offset": -1},
        {"operation": "unknown"},
        {"formats": ["INVALID"]},
        {"max_file_bytes": 2**40},
        {"max_total_bytes": -1},
    ],
)
def test_task_rejects_bad_options_before_launch(recovery_case, options):
    client, _, identifier, folder = recovery_case
    source = folder / "disk.img"
    source.write_bytes(b"image")
    response = client.post(
        f"/api/cases/{identifier}/tasks",
        json={
            "kind": "recovery",
            "params": {"source": str(source), "operation": "carve", **options},
        },
    )
    assert response.status_code == 400


@requires_posix_host_store
def test_changed_source_refuses_output_publication(recovery_case, monkeypatch):
    from fireblade.core import recovery

    def mutate(source, output, **options):
        result = fake_engine(source, output, **options)
        source.write_bytes(b"modified image")
        return result

    monkeypatch.setattr(recovery, "run_recovery", mutate)
    client, _, identifier, folder = recovery_case
    source = folder / "disk.img"
    source.write_bytes(b"original image")
    task = start(client, identifier, {"source": str(source), "operation": "carve"})
    assert task["status"] == "failed"
    listing = client.get(f"/api/cases/{identifier}/recovery").json()
    assert listing["runs"][0]["status"] == "failed"
    assert listing["runs"][0]["total_files"] == 0


@requires_posix_host_store
def test_interrupted_receipt_and_symlink_paths(recovery_case):
    client, library, identifier, folder = recovery_case
    store = library.library.folder(identifier) / "recovery"
    run = store / ("c" * 32)
    run.mkdir(parents=True)
    (run / "manifest.json").write_text(
        json.dumps(
            {
                "version": 1,
                "id": run.name,
                "status": "running",
                "files": [],
                "source": {"path": "historical.img"},
                "operation": "carve",
                "created": "2026-01-01",
            }
        )
    )
    runs = client.get(f"/api/cases/{identifier}/recovery").raise_for_status().json()["runs"]
    assert runs[0]["status"] == "interrupted"
    (store / ("d" * 32)).symlink_to(folder, target_is_directory=True)
    assert client.get(f"/api/cases/{identifier}/recovery/{'d' * 32}/manifest").status_code == 400


@requires_posix_host_store
def test_output_symlink_and_receipt_traversal_are_refused(recovery_case, monkeypatch):
    run, _ = make_run(recovery_case, monkeypatch)
    client, library, identifier, directory = recovery_case
    folder = library.library.folder(identifier) / "recovery" / run
    target = directory / "external.txt"
    target.write_bytes(b"outside case")
    output = folder / "captured.bin"
    output.unlink()
    output.symlink_to(target)
    base = f"/api/cases/{identifier}/recovery/{run}/files/{'a' * 32}"
    assert client.get(base + "/download").status_code == 400
    receipt = json.loads((folder / "manifest.json").read_text())
    receipt["files"][0]["path"] = "../../external.txt"
    (folder / "manifest.json").write_text(json.dumps(receipt))
    assert client.get(base + "/preview").status_code == 400


@requires_posix_host_store
def test_cancellation_keeps_completed_verified_results(recovery_case, monkeypatch):
    from fireblade.core import recovery

    def stop(source, output, **options):
        result = fake_engine(source, output, **options)
        result["status"] = "cancelled"
        return result

    monkeypatch.setattr(recovery, "run_recovery", stop)
    client, _, identifier, directory = recovery_case
    source = directory / "disk.img"
    source.write_bytes(b"image")
    task = start(client, identifier, {"source": str(source), "operation": "carve"})
    assert task["status"] == "cancelled"
    assert task["progress"]["percent"] is None
    assert task["result"]["status"] == "cancelled"
    run = task["result"]["id"]
    response = client.get(f"/api/cases/{identifier}/recovery/{run}/files")
    assert response.json()["total"] == 1


def test_active_recovery_blocks_export_and_erasure(recovery_case):
    from fireblade.web.service import ServiceError

    _, library, identifier, _ = recovery_case
    library._jobs["recovery-reservation"] = {
        "identifier": identifier,
        "kind": "recovery",
        "finished": None,
    }
    try:
        with pytest.raises(ServiceError, match="running operation"):
            library._require_idle_case(identifier, imports_only=True)
        with pytest.raises(ServiceError, match="running operation"):
            library._require_idle_case(identifier)
    finally:
        library._jobs.pop("recovery-reservation")


@requires_posix_host_store
def test_native_carving_through_real_task_and_reopen(recovery_case):
    client, library, identifier, directory = recovery_case
    original = b"%PDF-1.7\nSynthetic test content\n%%EOF"
    source = directory / "disk.img"
    source.write_bytes(b"\0" * 123 + original + b"\0" * 123)
    task = start(
        client, identifier, {"source": str(source), "operation": "carve", "formats": ["pdf"]}
    )
    assert task["status"] == "done", task
    run = task["result"]["id"]
    base = f"/api/cases/{identifier}/recovery/{run}"
    entry = client.get(base + "/files").json()["files"][0]
    assert entry["status"] == "candidate"
    assert entry["offset"] == 123
    download = client.get(base + f"/files/{entry['id']}/download")
    assert download.content == original
    assert ".pdf" in download.headers["content-disposition"]
    with TestClient(create_app(library.root)) as reopened:
        assert reopened.get(base + "/files").json()["total"] == 1


@requires_posix_host_store
def test_missing_partition_engine_has_actionable_error(recovery_case, monkeypatch):
    from fireblade.core import recovery

    def missing(*args, **kwargs):
        raise RuntimeError("Install Sleuth Kit for partition detection.")

    monkeypatch.setattr(recovery, "partitions", missing)
    client, _, identifier, directory = recovery_case
    source = directory / "disk.img"
    source.write_bytes(b"image")
    response = client.get(
        f"/api/cases/{identifier}/recovery/partitions", params={"source": str(source)}
    )
    assert response.status_code == 503
    assert "Sleuth Kit" in response.json()["detail"]


@requires_posix_host_store
def test_another_active_run_does_not_hide_interrupted_receipt(recovery_case):
    client, library, identifier, _ = recovery_case
    folder = library.library.folder(identifier) / "recovery" / ("c" * 32)
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(
        json.dumps(
            {
                "version": 1,
                "id": folder.name,
                "status": "running",
                "files": [],
            }
        )
    )
    library._jobs["new-recovery"] = {
        "identifier": identifier,
        "kind": "recovery",
        "finished": None,
        "recovery_run": "e" * 32,
    }
    try:
        runs = client.get(f"/api/cases/{identifier}/recovery").json()["runs"]
        assert runs[0]["status"] == "interrupted"
    finally:
        library._jobs.pop("new-recovery")


@requires_posix_host_store
@pytest.mark.parametrize("entry", [None, "invalid", {"size": "wrong"}])
def test_malformed_receipt_is_unavailable_not_server_error(recovery_case, entry):
    client, library, identifier, _ = recovery_case
    folder = library.library.folder(identifier) / "recovery" / ("f" * 32)
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(
        json.dumps(
            {
                "version": 1,
                "id": folder.name,
                "status": "complete",
                "files": [entry],
            }
        )
    )
    response = client.get(f"/api/cases/{identifier}/recovery")
    assert response.status_code == 200
    assert response.json()["runs"][0]["status"] == "unavailable"
    assert client.get(f"/api/cases/{identifier}/recovery/{folder.name}/files").status_code == 400


@requires_posix_host_store
def test_source_fingerprint_uses_the_run_time_budget(recovery_case, monkeypatch):
    from fireblade.core import recovery

    monkeypatch.setattr(recovery, "MAX_RUN_SECONDS", 0)
    client, _, identifier, directory = recovery_case
    source = directory / "disk.img"
    source.write_bytes(b"not scanned after deadline")
    task = start(client, identifier, {"source": str(source), "operation": "carve"})
    assert task["status"] == "limited", task
    assert task["progress"]["percent"] is None
    assert task["result"]["total_files"] == 0


@requires_posix_host_store
def test_active_download_reserves_case_until_response_finishes(recovery_case, monkeypatch):
    import threading

    from fireblade.web.memory_downloads import _MemoryFileResponse
    from fireblade.web.service import ServiceError

    run, _ = make_run(recovery_case, monkeypatch)
    client, library, identifier, _ = recovery_case
    entered, release = threading.Event(), threading.Event()
    original_call = _MemoryFileResponse.__call__

    async def hold_response(self, scope, receive, send):
        entered.set()
        import anyio

        await anyio.to_thread.run_sync(lambda: release.wait(5))
        return await original_call(self, scope, receive, send)

    monkeypatch.setattr(_MemoryFileResponse, "__call__", hold_response)
    responses = []
    worker = threading.Thread(
        target=lambda: responses.append(
            client.get(f"/api/cases/{identifier}/recovery/{run}/files/{'a' * 32}/download")
        )
    )
    worker.start()
    try:
        assert entered.wait(5)
        with pytest.raises(ServiceError, match="running operation"):
            library._require_idle_case(identifier)
        assert library.driver_busy()
    finally:
        release.set()
        worker.join(timeout=10)
    assert responses[0].status_code == 200
    library._require_idle_case(identifier)


@requires_posix_host_store
def test_source_change_during_output_verification_retracts_publication(recovery_case, monkeypatch):
    from contextlib import contextmanager

    from fireblade.core import recovery as engine
    from fireblade.web import recovery

    monkeypatch.setattr(engine, "run_recovery", fake_engine)
    client, _, identifier, directory = recovery_case
    source = directory / "disk.img"
    source.write_bytes(b"original image")
    original_verify = recovery.verified_file

    @contextmanager
    def mutate_after_verification(folder, entry, **kwargs):
        with original_verify(folder, entry, **kwargs) as stream:
            yield stream
        source.write_bytes(b"changed during verification")

    monkeypatch.setattr(recovery, "verified_file", mutate_after_verification)
    task = start(client, identifier, {"source": str(source), "operation": "carve"})
    assert task["status"] == "failed"
    run = client.get(f"/api/cases/{identifier}/recovery").json()["runs"][0]
    assert run["total_files"] == 0


@requires_posix_host_store
def test_partition_spool_is_owned_by_the_case_and_removed(recovery_case, monkeypatch):
    from fireblade.core import recovery

    def inspect(source, *, sector_size, output):
        assert output.is_dir()
        assert output.parent == library.library.folder(identifier) / "recovery"
        assert output.name.startswith(".") and output.name.endswith(".tmp")
        (output / "decoded.raw").write_bytes(b"temporary logical image")
        return [{"offset": 2048, "description": "Synthetic partition"}]

    monkeypatch.setattr(recovery, "partitions", inspect)
    client, library, identifier, directory = recovery_case
    source = directory / "disk.img"
    source.write_bytes(b"image")
    response = client.get(
        f"/api/cases/{identifier}/recovery/partitions", params={"source": str(source)}
    )
    assert response.status_code == 200
    assert response.json()["partitions"][0]["offset"] == 2048
    assert list((library.library.folder(identifier) / "recovery").iterdir()) == []


@requires_posix_host_store
def test_cancel_after_extraction_is_observed_during_publication(recovery_case, monkeypatch):
    from fireblade.core import recovery

    client, library, identifier, directory = recovery_case

    def cancel_after_extract(source, output, **options):
        result = fake_engine(source, output, **options)
        with library._lock:
            job = next(item for item in library._jobs.values() if item.get("kind") == "recovery")
        library.cancel_task(job["id"])
        return result

    monkeypatch.setattr(recovery, "run_recovery", cancel_after_extract)
    source = directory / "disk.img"
    source.write_bytes(b"image")
    task = start(client, identifier, {"source": str(source), "operation": "carve"})
    assert task["status"] == "cancelled"
    assert task["result"]["total_files"] == 0
    assert task["progress"]["percent"] is None


@requires_posix_host_store
def test_stop_after_last_output_verification_never_reports_complete(recovery_case, monkeypatch):
    from contextlib import contextmanager

    from fireblade.core import recovery as engine
    from fireblade.web import recovery

    client, library, identifier, directory = recovery_case
    monkeypatch.setattr(engine, "run_recovery", fake_engine)
    original_verify = recovery.verified_file

    @contextmanager
    def stop_after_final_hash(folder, entry, **kwargs):
        with original_verify(folder, entry, **kwargs) as stream:
            yield stream
        if not folder.name.endswith(".tmp"):
            with library._lock:
                job = next(
                    item for item in library._jobs.values() if item.get("kind") == "recovery"
                )
            library.cancel_task(job["id"])

    monkeypatch.setattr(recovery, "verified_file", stop_after_final_hash)
    source = directory / "disk.img"
    source.write_bytes(b"image")
    task = start(client, identifier, {"source": str(source), "operation": "carve"})
    assert task["status"] == "cancelled"
    assert task["result"]["status"] == "cancelled"
    assert task["result"]["total_files"] == 1


@requires_posix_host_store
def test_all_carving_families_flow_through_jobs_counts_and_verified_downloads(recovery_case):
    from tests.core.test_carving_formats import fixture

    client, _, identifier, directory = recovery_case
    formats = [
        "png",
        "jpeg",
        "gif",
        "bmp",
        "pdf",
        "rtf",
        "zip",
        "rar",
        "sevenzip",
        "gzip",
        "pe",
        "elf",
        "sqlite",
        "evtx",
        "registry",
        "prefetch",
        "lnk",
    ]
    expected = {kind: fixture(kind) for kind in formats}
    image = b"".join(b"\xaa" * 37 + data + b"\xaa" * 31 for data in expected.values())
    source = directory / "mixed.raw"
    source.write_bytes(image)
    task = start(client, identifier, {"source": str(source), "operation": "carve"})
    assert task["status"] == "done", task
    assert task["result"]["status"] == "complete", task
    base = f"/api/cases/{identifier}/recovery/{task['result']['id']}"
    payload = client.get(base + "/files", params={"limit": 200}).raise_for_status().json()
    assert payload["total"] == 17
    assert {row["format"] for row in payload["files"]} == set(formats)
    assert payload["counts"] == {
        "all": 17,
        "images": 4,
        "documents": 2,
        "archives": 4,
        "executables": 2,
        "artifacts": 5,
        "other": 0,
        "partial": 0,
    }
    for row in payload["files"]:
        response = client.get(base + f"/files/{row['id']}/download").raise_for_status()
        assert response.content == expected[row["format"]]
        assert hashlib.sha256(response.content).hexdigest() == row["sha256"]
        assert image[row["offset"] : row["offset"] + row["size"]] == response.content
    for kind, count in (("executables", 2), ("artifacts", 5), ("archives", 4)):
        rows = client.get(base + "/files", params={"kind": kind}).raise_for_status().json()
        assert rows["total"] == count
        assert all(row["kind"] == kind for row in rows["files"])
    assert source.read_bytes() == image
