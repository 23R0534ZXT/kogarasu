"""Driver lifecycle correctness using only synthetic volumes and a fake daemon."""

import sys
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from fireblade.web import agency

FAKE = Path(__file__).with_name("_fake_docker.py")


@pytest.fixture
def driver(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(tmp_path / "docker.json"))
    monkeypatch.setattr(agency.CaseContainer, "wait_healthy", lambda self, timeout=25: None)
    # External case-service health cannot answer through the test Docker shim.
    monkeypatch.setattr(agency.CaseContainer, "busy", lambda self: False, raising=False)
    return agency.Agency(
        tmp_path / "volumes",
        tmp_path / "certificates",
        docker=agency.Docker([sys.executable, str(FAKE)]),
        max_open=2,
    )


def test_restart_accounts_for_actual_running_case_containers(driver):
    """Restarted bookkeeping must still enforce the real container cap (WF-16)."""
    ids = [driver.create(name)["id"] for name in ("Office A", "Office B")]
    for identifier in ids:
        driver.open(identifier)
    restarted = agency.Agency(driver.volumes, driver.certificates, docker=driver.docker, max_open=1)
    restarted.reconcile()
    running = [identifier for identifier in ids if restarted.container(identifier).running()]
    assert len(running) == 1
    assert list(restarted.opened) == running


def test_async_case_work_is_not_an_idle_eviction_candidate(driver, monkeypatch):
    driver.max_open = 1
    first, second = [driver.create(name)["id"] for name in ("Office A", "Office B")]
    driver.open(first)
    monkeypatch.setattr(agency.CaseContainer, "busy", lambda self: self.identifier == first)
    with pytest.raises(agency.DockerError, match="idle|busy"):
        driver.open(second)
    assert driver.container(first).running()
    assert not driver.container(second).running()
    assert list(driver.opened) == [first]


def test_failed_stop_is_not_forgotten_or_counted_as_a_free_slot(driver, monkeypatch):
    driver.max_open = 1
    first, second = [driver.create(name)["id"] for name in ("Office A", "Office B")]
    driver.open(first)
    real_stop = agency.CaseContainer.stop
    with monkeypatch.context() as failure:

        def refused(self):
            raise agency.DockerError("Synthetic daemon stop refusal")

        failure.setattr(agency.CaseContainer, "stop", refused)
        with pytest.raises(agency.DockerError):
            driver.open(second)
        assert driver.container(first).running()
        assert not driver.container(second).running()
        assert list(driver.opened) == [first]
    assert agency.CaseContainer.stop is real_stop
    driver.open(second)
    assert not driver.container(first).running()
    assert driver.container(second).running()


def test_streaming_proxy_response_reserves_case_until_stream_closes(driver, monkeypatch):
    """An ordinary long download must not have its service stopped in mid-response."""
    import asyncio

    driver.max_open = 1
    first, second = [driver.create(name)["id"] for name in ("Office A", "Office B")]
    entered = threading.Event()
    close = threading.Event()
    actual_client = httpx.AsyncClient

    class ResponseBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            entered.set()
            yield b"ordinary "
            await asyncio.to_thread(close.wait, 15)
            yield b"document"

    def client_for_test(*args, **kwargs):
        return actual_client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, stream=ResponseBody(), request=request)
            )
        )

    monkeypatch.setattr(agency.httpx, "AsyncClient", client_for_test)
    app = agency.create_app(driver.volumes.root, driver.certificates, agency=driver)
    result = []
    with TestClient(app) as client:
        worker = threading.Thread(
            target=lambda: result.append(client.get(f"/case/{first}/report.txt"))
        )
        worker.start()
        try:
            assert entered.wait(10)
            with pytest.raises(agency.DockerError, match="idle|busy"):
                driver.open(second)
            assert driver.container(first).running()
        finally:
            close.set()
            worker.join(15)
        assert result and result[0].content == b"ordinary document"
        driver.open(second)
        assert not driver.container(first).running()
        assert driver.container(second).running()


def test_volume_cleanup_refuses_remaining_files(driver, monkeypatch):
    """Final empty-directory cleanup must never erase unrecorded residual files (WF-04)."""
    identifier = driver.create("Recorded case")["id"]
    volume = driver.volumes.folder(identifier)
    note = volume / "ordinary-residue.txt"
    note.write_text("Retained file")
    # Never execute the old broad recursive deletion, even on the fixture.
    monkeypatch.setattr(agency.shutil, "rmtree", lambda *args, **kwargs: None)
    with pytest.raises((ValueError, OSError)):
        driver.volumes.remove(identifier)
    assert note.read_text() == "Retained file"


@pytest.mark.parametrize("original_status", ("partial", "complete"))
def test_erasure_final_status_includes_failed_or_skipped_volume_cleanup(
    driver, monkeypatch, original_status
):
    """No destructive operation runs; simulate an already-recorded file outcome (WF-04)."""
    identifier = driver.create("Retained review")["id"]
    cleanup_attempts = []

    def unavailable_cleanup(case_id):
        cleanup_attempts.append(case_id)
        raise OSError("Volume directory could not be removed")

    def recorded_outcome(folder, method, **kwargs):
        record = {
            "id": "ordinary-receipt",
            "method": method,
            "label": "Recorded review",
            "status": original_status,
            "folder_removed": True,
            "files": [],
            "outside": int(original_status == "partial"),
            "bytes": 0,
        }
        # The real core calls this before certificate rendering. Keep the
        # destructive file operation stubbed; observe the driver's final result.
        if kwargs.get("finalize_record"):
            kwargs["finalize_record"](record)
        kwargs["certificate_path"].write_text(
            "<html><body><p>"
            + record["status"]
            + "</p><pre>"
            + str(record.get("volume_error") or "")
            + "</pre></body></html>"
        )
        return record

    monkeypatch.setattr(driver.volumes, "remove", unavailable_cleanup)
    monkeypatch.setattr(agency, "destroy_case", recorded_outcome)
    result = driver.destroy(identifier, {"confirmation": "Retained review", "method": "quick"})
    assert result["status"] == "partial"
    assert result["folder_removed"] is True
    assert result["volume_removed"] is False
    assert driver.volumes.folder(identifier).is_dir()
    assert result["residue"]
    assert cleanup_attempts == ([] if original_status == "partial" else [identifier])
    assert "partial" in Path(result["certificate"]).read_text()
