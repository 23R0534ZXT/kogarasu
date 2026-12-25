"""Evidence statistics use only the active, most recent result receipts."""

import json
import os

import pytest
from fastapi.testclient import TestClient
from test_memory_jobs import create_case, start_run, wait_run, worker_command

from fireblade.web.memory_sources import MemorySources
from fireblade.web.server import create_app

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")


def result(plugin_id, status, row_count, *, attempt=1, recorded_at=None, removed_at=None):
    entry = {
        "plugin_id": plugin_id,
        "title": plugin_id,
        "status": status,
        "row_count": row_count,
        "attempt": attempt,
    }
    if recorded_at:
        entry["recorded_at"] = recorded_at
    if removed_at:
        entry["removed_at"] = removed_at
    return entry


def receipt(
    folder,
    digit,
    source,
    created,
    results,
    *,
    categories=None,
    removed_at=None,
    operation="plugins",
):
    run_id = digit * 32
    target = folder / "memory" / "runs" / run_id / "run.json"
    target.parent.mkdir(parents=True)
    record = {
        "id": run_id,
        "version": 1,
        "source_id": source["id"],
        "source": source,
        "created": created,
        "operation": operation,
        "status": "complete",
        "results": results,
        "files": [],
        "events": [],
    }
    if categories is not None:
        record["plugin_categories"] = categories
    if removed_at:
        record["removed_at"] = removed_at
    target.write_text(json.dumps(record), encoding="utf-8")
    return run_id


def day(value):
    return f"2026-01-{value:02}T12:00:00+00:00"


def test_source_statistics_use_latest_active_plugin_results_from_its_case(tmp_path, monkeypatch):
    app = create_app(tmp_path, memory_worker=[str(tmp_path / "missing-worker")])
    with TestClient(app) as client:
        case_id = create_case(client, "Memory with multiple runs")
        other_id = create_case(client, "Unrelated case")
        folder = tmp_path / case_id
        storage = MemorySources(folder)
        source = storage.add_source("capture.raw", "windows", [b"capture"])
        other_source = storage.add_source("other.raw", "windows", [b"another capture"])
        categories = {"pslist": "Processes", "psscan": "Processes", "modules": "Kernel"}
        resumed = receipt(
            folder,
            "a",
            source,
            day(1),
            [
                result("pslist", "complete", 80, recorded_at=day(1)),
                result("modules", "empty", 0),
                result("pslist", "complete", 4, attempt=2, recorded_at=day(5)),
                result("psscan", "error", 0),
            ],
            categories=categories,
        )
        receipt(
            folder,
            "b",
            source,
            day(3),
            [
                result("pslist", "error", 0, recorded_at=day(4)),
                result("modules", "complete", 22, removed_at=day(6)),
                result("custom.fixture", "timeout", 0),
            ],
            categories=categories | {"custom.fixture": " "},
        )
        receipt(folder, "c", source, day(6), [result("yara", "complete", 25)], removed_at=day(7))
        receipt(folder, "d", other_source, day(7), [result("pslist", "complete", 100)])
        storage.source_path(source["id"]).unlink()

        def refuse_raw_capture(*args, **kwargs):
            pytest.fail("Statistics tried to open the raw capture")

        monkeypatch.setattr(MemorySources, "open_source", refuse_raw_capture)
        monkeypatch.setattr(MemorySources, "source_path", refuse_raw_capture)
        endpoint = f"/api/cases/{case_id}/memory/sources/{source['id']}/statistics"
        statistics = client.get(endpoint).raise_for_status().json()
        assert statistics["source_id"] == source["id"]
        assert statistics["plugin_count"] == 4 and statistics["row_count"] == 4
        assert statistics["statuses"] == {
            "complete": 1,
            "empty": 1,
            "partial": 0,
            "error": 1,
            "timeout": 1,
        }
        assert statistics["categories"] == [
            {
                "name": "Kernel",
                "plugin_count": 1,
                "row_count": 0,
                "statuses": {"complete": 0, "empty": 1, "partial": 0, "error": 0, "timeout": 0},
            },
            {
                "name": "Other",
                "plugin_count": 1,
                "row_count": 0,
                "statuses": {"complete": 0, "empty": 0, "partial": 0, "error": 0, "timeout": 1},
            },
            {
                "name": "Processes",
                "plugin_count": 2,
                "row_count": 4,
                "statuses": {"complete": 1, "empty": 0, "partial": 0, "error": 1, "timeout": 0},
            },
        ]
        plugins = {item["plugin_id"]: item for item in statistics["plugins"]}
        assert set(plugins) == {"pslist", "psscan", "modules", "custom.fixture"}
        assert plugins["pslist"] == {
            "plugin_id": "pslist",
            "title": "pslist",
            "category": "Processes",
            "status": "complete",
            "row_count": 4,
            "run_id": resumed,
            "attempt": 2,
        }
        assert client.get(endpoint.replace(case_id, other_id)).status_code == 404
        copied = MemorySources(tmp_path / other_id).add_source(
            "capture.raw", "windows", [b"capture"]
        )
        assert copied["id"] == source["id"]
        empty = client.get(endpoint.replace(case_id, other_id)).raise_for_status().json()
        assert empty == {
            "source_id": source["id"],
            "plugin_count": 0,
            "row_count": 0,
            "statuses": {"complete": 0, "empty": 0, "partial": 0, "error": 0, "timeout": 0},
            "categories": [],
            "plugins": [],
        }


def test_source_statistics_keep_the_catalog_category_after_worker_is_unavailable(tmp_path):
    root = tmp_path / "cases"
    worker = worker_command(tmp_path)
    with TestClient(create_app(root, memory_worker=worker)) as client:
        case_id = create_case(client, "Memory categories")
        url, spec, run = start_run(client, case_id)
        wait_run(client, url, run["id"], {"complete"})

    with TestClient(create_app(root, memory_worker=[str(tmp_path / "missing-worker")])) as client:
        statistics = (
            client.get(f"{url}/sources/{spec['source_id']}/statistics").raise_for_status().json()
        )
        assert statistics["plugin_count"] == 2 and statistics["row_count"] == 4
        assert [category["name"] for category in statistics["categories"]] == ["Processes"]
        assert all(item["category"] == "Processes" for item in statistics["plugins"])


@pytest.mark.parametrize(
    ("run_operation", "result_operation", "category"),
    [("yara", None, "YARA"), ("timeline", None, "Timeline"), ("plugins", "timeline", "Timeline")],
)
def test_source_statistics_category_for_worker_operations_outside_the_catalog(
    tmp_path, run_operation, result_operation, category
):
    with TestClient(create_app(tmp_path)) as client:
        case_id = create_case(client, "Specialized memory results")
        folder = tmp_path / case_id
        source = MemorySources(folder).add_source("capture.raw", "windows", [b"capture"])
        published = result("specialized.fixture", "complete", 3)
        if result_operation is not None:
            published["operation"] = result_operation
        receipt(folder, "a", source, day(1), [published], operation=run_operation)
        endpoint = f"/api/cases/{case_id}/memory/sources/{source['id']}/statistics"
        stats = client.get(endpoint).raise_for_status().json()
        [plugin] = stats["plugins"]
        assert plugin["category"] == category
