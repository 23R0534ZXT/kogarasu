"""Explore joins active published results from the same verified capture."""

import hashlib
import os
from pathlib import Path
from sys import executable

import pytest
from fastapi.testclient import TestClient

from fireblade.web.memory_jobs import MemoryRuns, _save_record
from fireblade.web.memory_results import publish_memory_results
from fireblade.web.server import create_app

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Memory analysis uses POSIX storage")

PSLIST = "volatility3.plugins.windows.pslist.PsList"
NETSCAN = "volatility3.plugins.windows.netscan.NetScan"
PROCESS = (
    "PID,PPID,ImageFileName,Offset(V),CreateTime,__path\n"
    "4,0,System,0xffff1000,2024-01-01T00:00:00Z,0\n"
)


def connection(port):
    return (
        "Offset,Proto,LocalAddr,LocalPort,ForeignAddr,ForeignPort,PID,Owner,Created,__path\n"
        f"0x410,TCPv4,192.0.2.8,{port},198.51.100.8,443,4,System,2024-01-02T00:00:00Z,7\n"
    )


def publish(
    library,
    case_id,
    source,
    serial,
    plugin,
    body,
    *,
    created,
    recorded_at=None,
    attempt=1,
    status="complete",
    parameters=None,
    operation="plugins",
):
    run_id = f"{serial:032x}"
    run = library.library.folder(case_id) / "memory" / "runs" / run_id
    output = run / "output"
    output.mkdir(parents=True)
    entry = {"plugin_id": plugin, "title": plugin.rsplit(".", 1)[-1], "status": status}
    if body is not None:
        file = output / "observation.csv"
        file.write_bytes(body.encode())
        entry.update(
            file=file.name,
            sha256=hashlib.sha256(body.encode()).hexdigest(),
            row_count=len(body.splitlines()) - 1,
        )
    else:
        entry["row_count"] = 0
        if status == "empty":
            entry["fields"] = ["PID", "Owner"]
        else:
            entry["error"] = "Worker exhausted its time limit."
    report = publish_memory_results(
        library, case_id, run_id, attempt, source, output, {"version": 1, "results": [entry]}
    )
    [result] = report["results"]
    if recorded_at is not None:
        result["recorded_at"] = recorded_at
    plugins = [{"id": plugin, "parameters": parameters or {}}]
    _save_record(
        run / "run.json",
        {
            "version": 1,
            "id": run_id,
            "source_id": source["id"],
            "source": source,
            "created": created,
            "operation": operation,
            "request": {"operation": operation, "plugins": plugins},
            "plugins": plugins,
            "status": "complete",
            "attempt": attempt,
            "results": [result],
            "files": [],
        },
    )
    return run_id, result


def test_explore_previews_one_published_observation_per_plugin_and_keeps_cross_run_pivot(
    tmp_path, monkeypatch
):
    opened = []
    output_path = MemoryRuns.output_path

    def observe_reads(self, case_id, run_id, entry):
        opened.append((run_id, entry["plugin_id"]))
        return output_path(self, case_id, run_id, entry)

    monkeypatch.setattr(MemoryRuns, "output_path", observe_reads)
    app = create_app(tmp_path / "cases", memory_worker=[executable])
    with TestClient(app) as client:
        case_id = client.post("/api/cases", json={"name": "Separate plugin runs"}).json()["id"]
        other_case = client.post("/api/cases", json={"name": "Another investigation"}).json()["id"]
        api = f"/api/cases/{case_id}/memory"

        def acquire(label):
            return (
                client.post(
                    f"{api}/sources",
                    params={"name": f"{label}.raw", "os": "windows"},
                    headers={"content-type": "application/octet-stream"},
                    content=label.encode(),
                )
                .raise_for_status()
                .json()
            )

        library = app.state.library
        source = acquire("Capture")
        anchor, _ = publish(library, case_id, source, 10, PSLIST, PROCESS, created="2024-01-01")
        publish(library, case_id, source, 11, NETSCAN, connection(101), created="2024-01-03")
        owner, result = publish(
            library,
            case_id,
            source,
            12,
            NETSCAN,
            connection(202),
            created="2024-01-02",
            recorded_at="2024-01-04",
            attempt=2,
        )
        publish(library, case_id, source, 13, NETSCAN, None, created="2024-01-04", status="timeout")
        other = {**acquire("Other"), "sha256": source["sha256"]}
        publish(library, case_id, other, 14, NETSCAN, connection(303), created="2024-01-05")
        # Neither a matching ID nor a matching digest alone can bind a receipt to the evidence.
        mismatch = {**source, "sha256": "9" * 64}
        publish(library, case_id, mismatch, 15, NETSCAN, connection(404), created="2024-01-06")

        url = f"{api}/runs/{anchor}/explore"
        graph = client.get(url).raise_for_status().json()
        assert len(graph["nodes"]) == 1
        assert graph["entities"] == []
        assert graph == client.get(url, params={"scope": "run"}).raise_for_status().json()
        opened.clear()
        graph = client.get(url, params={"scope": "source"}).raise_for_status().json()
        [node] = graph["nodes"]
        [socket] = graph["entities"]
        assert opened == [(anchor, PSLIST), (owner, NETSCAN)]
        assert graph["result_policy"] == "latest_published_prefer_default_parameters"
        assert client.get(url, params={"scope": "case"}).status_code == 422
        assert (
            client.get(
                f"/api/cases/{other_case}/memory/runs/{anchor}/explore?scope=source"
            ).status_code
            == 404
        )
        assert socket["fields"]["LocalPort"] == "202"
        [edge] = graph["relationships"]
        assert edge["source"] == node["id"] and edge["target"] == socket["id"]
        [reference] = socket["rows"]
        assert reference == {
            "case_id": case_id,
            "source_id": source["id"],
            "run_id": owner,
            "plugin": NETSCAN,
            "attempt": 2,
            "recorded_path": result["recorded_path"],
            "analysis_index": result["analysis_index"],
            "row": 0,
            "row_id": 1,
            "path": "7",
        }
        native = library.rows(
            case_id, reference["analysis_index"], recorded_path=reference["recorded_path"]
        )
        assert native["rows"][0][0] == reference["row_id"]
        assert "202" in native["rows"][0]

        publish(library, case_id, source, 16, NETSCAN, None, created="2024-01-07", status="empty")
        graph = client.get(url, params={"scope": "source"}).raise_for_status().json()
        assert len(graph["nodes"]) == 1
        assert graph["entities"] == []


def test_explore_records_cover_late_rows_unknown_plugins_and_the_capture_scope(published_process):
    library, client, case_id, source, anchor = published_process
    plugin = "volatility3.plugins.windows.custom.Custom"
    body = "PID,Name,Detail\n" + "".join(
        f"{4 if row == 625 else 40},Observation {row},unique-marker-{row:04}\n"
        for row in range(1, 626)
    )
    owner, result = publish(library, case_id, source, 31, plugin, body, created="2024-01-03")
    publish(
        library,
        case_id,
        source,
        32,
        plugin,
        "PID,Name\n42,Earlier observation\n",
        created="2024-01-02",
    )
    publish(
        library,
        case_id,
        {**source, "sha256": "a" * 64},
        33,
        plugin,
        "PID,Name\n4,Wrong capture\n",
        created="2024-01-04",
    )
    route = f"/api/cases/{case_id}/memory/runs/{anchor}/explore/records"

    def page(**params):
        return client.get(route, params={"scope": "source", **params}).raise_for_status().json()

    first = page(catalog=True)
    [first_result] = [item for item in first["results"] if item["run_id"] == owner]
    assert len(first["results"]) == 3
    assert [row["row_id"] for row in first["rows"]] == list(range(1, 41))
    assert page(**first["next"])["rows"][0]["row_id"] == 41
    [hit] = page(query="unique-marker-0625", result=first_result["key"])["rows"]
    assert hit["matches"] == [["Detail", "unique-marker-0625"]]
    assert hit["reference"]["row_id"] == 625
    assert hit["reference"]["recorded_path"] == result["recorded_path"]
    assert [row["reference"]["run_id"] for row in page(query="pid:4")["rows"]] == [owner, anchor]
    assert page(scope="run", query="unique-marker-0625")["rows"] == []


@pytest.fixture
def published_process(tmp_path):
    app = create_app(tmp_path / "cases", memory_worker=[executable])
    with TestClient(app) as client:
        case_id = client.post("/api/cases", json={"name": "Memory processes"}).json()["id"]
        source = (
            client.post(
                f"/api/cases/{case_id}/memory/sources",
                params={"name": "capture.raw", "os": "windows"},
                headers={"content-type": "application/octet-stream"},
                content=b"capture",
            )
            .raise_for_status()
            .json()
        )
        library = app.state.library
        run, _ = publish(library, case_id, source, 20, PSLIST, PROCESS, created="2024-01-01")
        yield library, client, case_id, source, run


def test_image_scope_prefers_general_observations_and_leaves_extractions_in_their_run(
    published_process,
):
    library, client, case_id, source, run = published_process
    url = f"/api/cases/{case_id}/memory/runs"
    targeted, _ = publish(
        library,
        case_id,
        source,
        21,
        PSLIST,
        None,
        created="2024-01-02",
        status="empty",
        parameters={"pid": [999]},
    )
    graph = client.get(f"{url}/{targeted}/explore?scope=source").raise_for_status().json()
    [process] = graph["nodes"]
    assert process["name"] == "System"
    assert process["rows"][0]["run_id"] == run

    extraction, _ = publish(
        library,
        case_id,
        source,
        22,
        PSLIST,
        PROCESS.replace("System", "Extracted"),
        created="2024-01-03",
        operation="extract",
        parameters={"pid": [4]},
    )
    graph = client.get(f"{url}/{extraction}/explore?scope=source").raise_for_status().json()
    assert [item["name"] for item in graph["nodes"]] == ["System"]
    graph = client.get(f"{url}/{extraction}/explore?scope=run").raise_for_status().json()
    assert [item["name"] for item in graph["nodes"]] == ["Extracted"]

    older, _ = publish(
        library,
        case_id,
        source,
        23,
        NETSCAN,
        connection(111),
        created="2024-01-03",
        parameters={"pid": [4]},
    )
    newer, _ = publish(
        library,
        case_id,
        source,
        24,
        NETSCAN,
        connection(222),
        created="2024-01-04",
        parameters={"pid": [4]},
    )
    graph = client.get(f"{url}/{older}/explore?scope=source").raise_for_status().json()
    [socket] = graph["entities"]
    assert socket["rows"][0]["run_id"] == newer

    only_extracted_source = (
        client.post(
            f"/api/cases/{case_id}/memory/sources",
            params={"name": "extraction-fixture.raw", "os": "windows"},
            headers={"content-type": "application/octet-stream"},
            content=b"capture for extraction only",
        )
        .raise_for_status()
        .json()
    )
    only_extraction, _ = publish(
        library,
        case_id,
        only_extracted_source,
        25,
        PSLIST,
        PROCESS,
        created="2024-01-01",
        operation="extract",
        parameters={"pid": [4]},
    )
    graph = client.get(f"{url}/{only_extraction}/explore?scope=source").raise_for_status().json()
    assert graph["nodes"] == []


def test_source_explore_marks_an_unreadable_receipt_without_failing_the_graph(
    published_process, monkeypatch
):
    library, client, case_id, _, run = published_process
    path = library.library.folder(case_id) / "memory" / "runs" / ("9" * 32) / "run.json"
    path.parent.mkdir()
    path.write_text('{"version":', encoding="utf-8")
    calls = []
    record_path = MemoryRuns._record_path

    def observe_case_loading(self, identifier, run_id):
        calls.append(run_id)
        return record_path(self, identifier, run_id)

    monkeypatch.setattr(MemoryRuns, "_record_path", observe_case_loading)

    url = f"/api/cases/{case_id}/memory/runs/{run}/explore"
    graph = client.get(url, params={"scope": "source"}).raise_for_status().json()
    assert [item["name"] for item in graph["nodes"]] == ["System"]
    assert graph["truncated"] is True
    assert calls == [run]
    assert client.get(url).raise_for_status().json()["truncated"] is False


def test_source_explore_rebinds_cross_run_pivots_after_package_without_dump(published_process):
    library, client, case_id, source, run = published_process
    owner, published = publish(
        library, case_id, source, 30, NETSCAN, connection(443), created="2024-01-04", attempt=2
    )
    library.export_package(case_id, include_sources=False)
    restored = library.import_package(library.package_file(case_id))["id"]

    url = f"/api/cases/{restored}/memory/runs/{run}/explore?scope=source"
    graph = client.get(url).raise_for_status().json()
    [node] = graph["nodes"]
    [socket] = graph["entities"]
    [edge] = graph["relationships"]
    assert (edge["source"], edge["target"]) == (node["id"], socket["id"])
    [row] = socket["rows"]
    assert (row["case_id"], row["source_id"], row["run_id"], row["attempt"], row["row_id"]) == (
        restored,
        source["id"],
        owner,
        2,
        1,
    )
    assert row["recorded_path"] != published["recorded_path"]
    folder = library.library.folder(restored)
    assert Path(row["recorded_path"]).is_relative_to(folder / "analyses")
    service = MemoryRuns(library)
    [receipt] = service.get(restored, owner, resolve=False)["results"]
    assert receipt["sha256"] == published["sha256"]
    assert service.output_path(restored, owner, receipt).is_relative_to(folder / "collections")
    with pytest.raises(FileNotFoundError):
        service.sources(restored).source_path(source["id"])
    native = library.rows(restored, row["analysis_index"], recorded_path=row["recorded_path"])
    assert native["rows"][0][0] == row["row_id"]
    assert "443" in native["rows"][0]
