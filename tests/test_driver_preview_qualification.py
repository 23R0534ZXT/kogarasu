"""The Driver qualification distinguishes only a verified import-preview expiration."""

import copy
import hashlib
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.integration.test_release_0181_driver import _assert_no_api_failures


def test_import_preview_completion_race_keeps_the_committed_rows_and_raw_404(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app
    from fireblade.web.service import Library

    committed, release = threading.Event(), threading.Event()
    mark_published = Library._mark_import_published

    def pause_after_real_commit(output, result):
        mark_published(output, result)
        committed.set()
        assert release.wait(10), "The test did not release its committed import"

    monkeypatch.setattr(Library, "_mark_import_published", staticmethod(pause_after_real_commit))
    app = create_app(tmp_path / "cases")
    identifier = app.state.library.create_case("Deterministic preview completion")["id"]
    prefix = f"/case/{identifier}"
    content = b"Id,Message\n01,Verified first\n02,Verified second\n"
    digest = hashlib.sha256(content).hexdigest()
    with TestClient(app, root_path=prefix) as client:
        started = (
            client.post(
                f"{prefix}/api/cases/{identifier}/import-jobs",
                data={"organization": "files"},
                files={"file": ("driver-A.csv", content, "text/csv")},
            )
            .raise_for_status()
            .json()
        )
        job = started["job"]
        endpoint = f"{prefix}/api/import-jobs/{job}"
        try:
            assert committed.wait(10), "The real import never reached its commit"
            running = client.get(endpoint).raise_for_status().json()
            assert running["status"] == "running" and running["preview_available"]
            assert client.get(endpoint + "/preview").status_code == 200
        finally:
            release.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            terminal = client.get(endpoint).raise_for_status().json()
            if terminal["finished"]:
                break
            time.sleep(0.01)
        assert terminal["status"] == "complete" and not terminal["preview_available"]
        response = client.get(endpoint + "/preview")
        assert response.status_code == 404
        assert response.json() == {"detail": "The verified import preview is unavailable."}
        report = (
            client.get(f"{prefix}/api/cases/{identifier}/imports?reader_details=true")
            .raise_for_status()
            .json()
        )
        [collection] = report["collections"]
        [source] = collection["files"]
        assert source["sha256"] == digest
        assert Path(source["path"]).read_bytes() == content
        assert (Path(terminal["result"]["collection"]) / ".host-published.json").is_file()
        detail = client.get(f"{prefix}/api/cases/{identifier}").raise_for_status().json()
        assert len(detail["analyses"]) == 1
        rows = (
            client.get(f"{prefix}/api/cases/{identifier}/analyses/0/rows").raise_for_status().json()
        )
        columns = [rows["columns"].index(name) for name in ("Id", "Message")]
        assert [[row[column] for column in columns] for row in rows["rows"]] == [
            ["01", "Verified first"],
            ["02", "Verified second"],
        ]
        failure = {
            "status": response.status_code,
            "method": "GET",
            "url": str(response.url),
            "body": response.json(),
        }
        case = {
            "id": identifier,
            "sha256": digest,
            "import_verified": True,
            "import_job": terminal,
            "import_collection": collection,
        }
        recorded = {}
        live = SimpleNamespace(
            base=str(client.base_url).rstrip("/"),
            cases={"A": case},
            errors=[],
            failed=[failure],
            write=lambda name, value: recorded.setdefault(name, value),
        )
        _assert_no_api_failures(live)
        assert live.failed == [failure], "The raw 404 evidence must not be discarded"
        assert recorded["import-preview-lifecycle.json"]["expected_preview_expirations"] == [
            failure
        ]


@pytest.mark.parametrize("fault", ["job", "running", "endpoint", "hash", "commit", "body"])
def test_driver_rejects_unverified_preview_failures(fault):
    identifier, job = "a" * 32, "b" * 32
    digest = hashlib.sha256(b"verified source").hexdigest()
    collection = {
        "name": "import-" + job,
        "status": "complete",
        "analyses": 1,
        "publication_pending": False,
        "publication_error": "",
        "failed_files": 0,
        "files": [{"status": "complete", "sha256": digest}],
    }
    terminal = {
        "job": job,
        "status": "complete",
        "preview_available": False,
        "finished": "finished",
        "result": {
            "status": "complete",
            "analyses": 1,
            "read_files": 1,
            "failed_files": 0,
            "collection": "/case/collections/import-" + job,
        },
    }
    case = {
        "id": identifier,
        "sha256": digest,
        "import_verified": True,
        "import_job": terminal,
        "import_collection": collection,
    }
    failure = {
        "status": 404,
        "method": "GET",
        "url": f"http://driver/case/{identifier}/api/import-jobs/{job}/preview",
        "body": {"detail": "The verified import preview is unavailable."},
    }
    case, failure = copy.deepcopy(case), copy.deepcopy(failure)
    if fault == "job":
        failure["url"] = failure["url"].replace(job, "c" * 32)
    elif fault == "running":
        case["import_job"]["status"] = "running"
    elif fault == "endpoint":
        failure["url"] = failure["url"].removesuffix("/preview")
    elif fault == "hash":
        case["import_collection"]["files"][0]["sha256"] = "0" * 64
    elif fault == "commit":
        case["import_collection"]["publication_pending"] = True
    else:
        failure["body"] = {"detail": "This import job does not exist."}
    live = SimpleNamespace(
        base="http://driver",
        cases={"A": case},
        errors=[],
        failed=[failure],
        write=lambda name, value: None,
    )
    with pytest.raises(AssertionError):
        _assert_no_api_failures(live)
