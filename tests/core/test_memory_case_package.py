import hashlib
import json
import os
from pathlib import Path

import pytest

from fireblade.core.case_package import export_package, import_package, verify_package
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.memory_sources import MemorySources

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")

DUMP = b"known memory dump"
RUN_ID = "a" * 32


def test_package_preserves_memory_inventory_runs_and_verified_outputs(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Memory case")
    folder = library.folder(data["id"])
    store = MemorySources(folder)
    source = store.add_source("capture.raw", "linux", [DUMP])
    symbols = store.add_symbols("qualification.json", "linux", [b'{"metadata": {}}'])
    collection = folder / "collections" / f"memory-{RUN_ID}-1"
    csv_path = collection / "results" / "pslist.csv"
    csv_path.parent.mkdir(parents=True)
    csv_path.write_bytes(b"PID,Name\n1,init\n")
    artifact_path = collection / "files" / "mapped.artifact"
    artifact_path.parent.mkdir()
    artifact_path.write_bytes(b"observed bytes")

    def reference(path):
        return {
            "storage": path.relative_to(folder).as_posix(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    (collection / "collection.json").write_text(
        json.dumps(
            {
                "kind": "memory",
                "memory_results": [reference(csv_path)],
                "memory_files": [reference(artifact_path)],
                "files": [],
            }
        ),
        encoding="utf-8",
    )
    run = folder / "memory" / "runs" / RUN_ID / "run.json"
    run.parent.mkdir(parents=True)
    run.write_text(
        json.dumps(
            {
                "version": 1,
                "id": RUN_ID,
                "source_id": source["id"],
                "results": [reference(csv_path)],
                "files": [reference(artifact_path)],
            }
        ),
        encoding="utf-8",
    )
    incomplete = run.parent / "attempt-1" / "unit-0" / "worker-stage" / "request.json"
    incomplete.parent.mkdir(parents=True)
    incomplete.write_text("unpublished worker request", encoding="utf-8")
    data = library.save(
        data["id"],
        [],
        -1,
        [{"name": collection.name, "path": str(collection)}],
        str(collection),
        data["revision"],
    )

    archive = tmp_path / "memory.fireblade-case"
    export_package(library, data, [], -1, archive, include_case_files=True, include_sources=True)
    members = {entry["path"] for entry in verify_package(archive)["files"]}
    assert f"case-extra/evidence/memory/{source['id']}.data" in members
    assert not any("attempt-1/" in path for path in members)

    target = InvestigationLibrary(tmp_path / "restored")
    restored = import_package(target, archive)["case"]
    restored_folder = target.folder(restored["id"])
    reopened = MemorySources(restored_folder)
    assert reopened.list_sources() == [source]
    assert reopened.source_path(source["id"]).read_bytes() == DUMP
    assert reopened.symbol_path(symbols["id"]).read_bytes() == b'{"metadata": {}}'
    reopened_run = json.loads((restored_folder / run.relative_to(folder)).read_bytes())
    assert reopened_run["id"] == RUN_ID
    restored_csv = restored_folder / reopened_run["results"][0]["storage"]
    restored_artifact = restored_folder / reopened_run["files"][0]["storage"]
    assert restored_csv.read_bytes() == csv_path.read_bytes()
    assert restored_artifact.read_bytes() == artifact_path.read_bytes()
    restored_collection = json.loads(
        (Path(restored["collections"][0]["path"]) / "collection.json").read_bytes()
    )
    assert restored_collection["memory_results"] == reopened_run["results"]
    assert restored_collection["memory_files"] == reopened_run["files"]


def test_package_can_keep_memory_receipt_without_dump(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Metadata only")
    store = MemorySources(library.folder(data["id"]))
    source = store.add_source("capture.raw", "windows", [DUMP])
    archive = tmp_path / "without-dump.fireblade-case"
    export_package(
        library,
        data,
        [],
        -1,
        archive,
        include_case_files=True,
        include_sources=False,
        include_unregistered_evidence=True,
    )
    target = InvestigationLibrary(tmp_path / "restored")
    restored = import_package(target, archive)["case"]
    reopened = MemorySources(target.folder(restored["id"]))
    assert reopened.list_sources() == [source]
    with pytest.raises(FileNotFoundError):
        reopened.source_path(source["id"])


def test_package_restores_external_memory_source_as_case_owned_copy(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("External memory")
    external = tmp_path / "mount" / data["id"]
    external.mkdir(parents=True)
    store = MemorySources(library.folder(data["id"]), destinations={"SSD": external})
    source = store.add_source("capture.raw", "windows", [DUMP], destination="SSD")
    archive = tmp_path / "with-dump.fireblade-case"
    export_package(
        library,
        data,
        [],
        -1,
        archive,
        include_case_files=True,
        include_sources=True,
        external_folders=(("SSD", external),),
    )
    target = InvestigationLibrary(tmp_path / "restored")
    restored = import_package(target, archive)["case"]
    restored_folder = target.folder(restored["id"])
    reopened = MemorySources(restored_folder)
    assert reopened.list_sources() == [source]
    copy = reopened.source_path(source["id"])
    assert copy.is_relative_to(restored_folder / "evidence")
    assert copy.read_bytes() == DUMP


@pytest.mark.parametrize("published", [False, True])
def test_package_recovers_pending_run_without_worker_scratch(tmp_path, published):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Interrupted memory run")
    folder = library.folder(data["id"])
    source = MemorySources(folder).add_source("capture.raw", "linux", [DUMP])
    plugin = "volatility3.plugins.linux.pslist.PsList"
    run = folder / "memory" / "runs" / RUN_ID / "run.json"
    worker = run.parent / "attempt-2" / "unit-0" / "worker-stage"
    worker.mkdir(parents=True)
    manifest = b"sealed worker manifest"
    (worker / "manifest.json").write_bytes(manifest)
    run.write_text(
        json.dumps(
            {
                "version": 1,
                "id": RUN_ID,
                "attempt": 2,
                "status": "publishing",
                "operation": "plugins",
                "source": source,
                "source_id": source["id"],
                "request": {"operation": "plugins", "plugins": [{"id": plugin}]},
                "results": [],
                "files": [],
                "events": [],
                "progress": {"completed": 0, "total": 1, "plugin": plugin},
                "pending": {
                    "unit": 0,
                    "work": worker.name,
                    "sha256": hashlib.sha256(manifest).hexdigest(),
                },
            }
        ),
        encoding="utf-8",
    )
    if published:
        collection = folder / "collections" / f"memory-{RUN_ID}-2"
        csv = collection / "results" / "result.csv"
        csv.parent.mkdir(parents=True)
        csv.write_bytes(b"PID\n1\n")
        (collection / "collection.json").write_text(
            json.dumps(
                {
                    "kind": "memory",
                    "memory": {"run_id": RUN_ID, "attempt": 2, "source": source},
                    "memory_results": [
                        {
                            "attempt": 2,
                            "status": "complete",
                            "plugin_id": plugin,
                            "storage": csv.relative_to(folder).as_posix(),
                            "sha256": hashlib.sha256(csv.read_bytes()).hexdigest(),
                        }
                    ],
                    "memory_files": [],
                    "files": [],
                }
            ),
            encoding="utf-8",
        )
        data = library.save(
            data["id"],
            [],
            -1,
            [{"name": collection.name, "path": str(collection)}],
            str(collection),
            data["revision"],
        )

    archive = tmp_path / "interrupted.fireblade-case"
    export_package(library, data, [], -1, archive, include_case_files=True, include_sources=False)
    target = InvestigationLibrary(tmp_path / "restored")
    restored = import_package(target, archive)["case"]
    restored_folder = target.folder(restored["id"])
    resumed = json.loads((restored_folder / run.relative_to(folder)).read_bytes())
    assert "pending" not in resumed
    assert resumed["attempt"] == 2
    assert not (restored_folder / worker.relative_to(folder)).exists()
    if published:
        assert resumed["status"] == "complete"
        assert resumed["progress"]["completed"] == 1
        assert not resumed.get("retry_pending")
        (result,) = resumed["results"]
        assert result["plugin_id"] == plugin
        assert (restored_folder / result["storage"]).read_bytes() == b"PID\n1\n"
    else:
        assert resumed["status"] == "interrupted"
        assert resumed["progress"]["completed"] == 0
        assert resumed["retry_pending"] is True
        assert resumed["results"] == []
