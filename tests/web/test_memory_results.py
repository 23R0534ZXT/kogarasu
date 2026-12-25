import hashlib
from pathlib import Path
from zipfile import ZipFile

import pytest

from fireblade.web.service import Library

RUN = "run-01"
SOURCE = {
    "id": "capture-01",
    "name": "workstation.raw",
    "sha256": hashlib.sha256(b"a memory capture").hexdigest(),
    "size": len(b"a memory capture"),
    "os": "windows",
}


@pytest.fixture
def memory_case(tmp_path):
    library = Library(tmp_path / "cases")
    try:
        case_id = library.create_case("Workstation investigation")["id"]
        folder = library.library.folder(case_id)
        stage = folder / "evidence" / "memory" / "runs" / RUN / "1" / "output"
        stage.mkdir(parents=True)
        yield library, case_id, stage
    finally:
        library.close()


def manifest(stage, *, plugin_id="windows.pslist.PsList", text=None):
    body = text or "PID,Image,Kind\n10,Console,system\n3,Shell,user\n8,Utility,user\n"
    file = stage / "processes.csv"
    file.write_text(body, encoding="utf-8")
    return {
        "version": 1,
        "results": [
            {
                "plugin_id": plugin_id,
                "title": "Processes",
                "status": "complete",
                "file": file.name,
                "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
                "row_count": 3,
            }
        ],
        "files": [],
    }


def publish(memory_case, value):
    from fireblade.web.memory_results import publish_memory_results

    library, case_id, stage = memory_case
    return publish_memory_results(library, case_id, RUN, 1, SOURCE, stage, value)


def test_memory_results_use_native_filters_groups_sort_and_row_identity(memory_case):
    library, case_id, stage = memory_case
    [result] = publish(memory_case, manifest(stage))["results"]
    assert result["row_count"] == 3
    index = result["analysis_index"]
    rows = library.rows(case_id, index, recorded_path=result["recorded_path"])
    assert rows["rows"] == [
        [1, "10", "Console", "system"],
        [2, "3", "Shell", "user"],
        [3, "8", "Utility", "user"],
    ]
    filtered = library.rows(case_id, index, filters=[(1, "contains", "hell")])
    assert filtered["rows"] == [[2, "3", "Shell", "user"]]
    grouped = library.rows(case_id, index, groups=[2])
    assert grouped["grouped"]
    assert dict(grouped["rows"]) == {"system": 1, "user": 2}
    sorted_rows = library.rows(case_id, index, sort=0, sort_type="number")
    assert [row[0] for row in sorted_rows["rows"]] == [2, 3, 1]
    [analysis] = library.case(case_id)["analyses"]
    assert analysis["label"] == analysis["tree_label"] == "Processes"
    assert analysis["collection"]["name"] == "Memory · workstation.raw · Run 1"
    assert analysis["collection"]["key"] == f"memory-{RUN}-1"
    assert analysis["source_info"]["memory"] == {
        "run_id": RUN,
        "attempt": 1,
        "plugin_id": "windows.pslist.PsList",
        "source": SOURCE,
    }


def test_empty_result_gets_a_grid_and_failure_keeps_diagnostics(memory_case):
    library, case_id, stage = memory_case
    value = {
        "version": 1,
        "results": [
            {
                "plugin_id": "plugin.empty",
                "title": "Empty",
                "status": "empty",
                "row_count": 0,
                "fields": ["PID", "Name"],
            },
            {
                "plugin_id": "plugin.timeout",
                "title": "Timed out",
                "status": "timeout",
                "row_count": 0,
                "error": "Time limit reached",
            },
        ],
        "files": [],
    }
    empty, timed_out = publish(memory_case, value)["results"]
    assert empty["status"] == "empty" and empty["row_count"] == 0
    assert library.rows(case_id, empty["analysis_index"])["rows"] == []
    assert library.case(case_id)["analyses"][0]["source_info"]["headers"] == ["PID", "Name"]
    assert timed_out["analysis_index"] is None
    assert timed_out["error"] == "Time limit reached"


def test_replay_preserves_other_analyses_and_resolves_current_index(memory_case):
    from fireblade.web.memory_results import resolve_memory_results

    library, case_id, stage = memory_case
    ordinary = stage.parents[5] / "ordinary.csv"
    ordinary.write_text("Asset\nGateway\n", encoding="utf-8")
    library.import_source(case_id, ordinary, organization="files")
    value = manifest(stage)
    first = publish(memory_case, value)
    assert publish(memory_case, value) == first
    assert len(library.case(case_id)["analyses"]) == 2
    assert first["results"][0]["analysis_index"] == 1
    library.close_analysis(case_id, 0)
    [recalculated] = resolve_memory_results(library, case_id, RUN, 1, first["results"])
    assert recalculated["analysis_index"] == 0
    assert recalculated["recorded_path"] == first["results"][0]["recorded_path"]
    assert publish(memory_case, value)["results"] == [recalculated]
    assert len(library.case(case_id)["analyses"]) == 1


def test_singleton_plugins_can_reuse_a_basename_and_keep_their_own_files(memory_case):
    from fireblade.web.memory_results import publish_memory_results

    library, case_id, stage = memory_case
    case_folder = library.library.folder(case_id)
    other_stage = case_folder / "memory" / "runs" / RUN / "attempt-1" / "unit-2"
    other_stage.mkdir(parents=True)
    first_manifest = manifest(stage)
    first = publish(memory_case, first_manifest)
    next_manifest = manifest(
        other_stage,
        plugin_id="windows.pstree.PsTree",
        text="PID,Image,Kind\n17,Explorer,system\n4,Init,system\n8,Utility,user\n",
    )
    extraction = other_stage / "dump.exe"
    extraction.write_bytes(b"extracted bytes")
    next_manifest["files"].append(
        {
            "file": extraction.name,
            "sha256": hashlib.sha256(b"extracted bytes").hexdigest(),
            "size": 15,
            "title": "dump.exe",
            "plugin_id": "windows.pstree.PsTree",
        }
    )
    second = publish_memory_results(library, case_id, RUN, 1, SOURCE, other_stage, next_manifest)
    [stored] = second["files"]
    assert (case_folder / stored["storage"]).read_bytes() == b"extracted bytes"
    assert stored["file"] == "dump.exe"
    original, subsequent = library.case(case_id)["analyses"]
    assert library.rows(case_id, original["index"])["rows"][0][2] == "Console"
    assert library.rows(case_id, subsequent["index"])["rows"][0][2] == "Explorer"
    (stage / first["results"][0]["file"]).unlink()
    assert publish(memory_case, first_manifest) == first
    library.export_package(case_id, include_sources=False)
    with ZipFile(library.package_file(case_id)) as package:
        [member] = [name for name in package.namelist() if name.endswith(".artifact")]
        assert package.read(member) == b"extracted bytes"


def test_worker_output_cannot_come_from_another_memory_run(memory_case):
    from fireblade.web.memory_results import publish_memory_results

    library, case_id, stage = memory_case
    unrelated = stage.parents[2] / "different-run" / "output"
    unrelated.mkdir(parents=True)
    with pytest.raises(ValueError):
        publish_memory_results(library, case_id, RUN, 1, SOURCE, unrelated, manifest(unrelated))
    assert library.case(case_id)["analyses"] == []


@pytest.mark.parametrize(
    "corruption", ["escape", "symlink", "digest", "row_count", "extraction_size"]
)
def test_invalid_manifest_is_rejected_before_any_result_is_published(memory_case, corruption):
    library, case_id, stage = memory_case
    value = manifest(stage)
    content = b"PID,Image\n3,Shell\n"
    second = stage / "second.csv"
    second.write_bytes(content)
    entry = {
        "plugin_id": "plugin.second",
        "title": "Second",
        "status": "complete",
        "file": second.name,
        "sha256": hashlib.sha256(content).hexdigest(),
        "row_count": 1,
    }
    value["results"].append(entry)
    if corruption == "escape":
        entry["file"] = "../second.csv"
    elif corruption == "symlink":
        second.unlink()
        outside = stage.parent / "outside.csv"
        outside.write_bytes(content)
        try:
            second.symlink_to(outside)
        except OSError:
            pytest.skip("Symlinks unavailable")
    elif corruption == "digest":
        entry["sha256"] = "0" * 64
    elif corruption == "row_count":
        entry["row_count"] = 2
    else:
        extraction = stage / "data.bin"
        extraction.write_bytes(b"data")
        value["files"].append(
            {
                "file": extraction.name,
                "sha256": hashlib.sha256(b"data").hexdigest(),
                "size": 5,
                "title": "Chunk",
                "plugin_id": entry["plugin_id"],
            }
        )
    case_folder = library.library.folder(case_id)
    original = (case_folder / "case.json").read_bytes()
    collections = case_folder / "collections"
    artifacts = sorted(collections.rglob("*"))
    with pytest.raises(ValueError):
        publish(memory_case, value)
    assert library.case(case_id)["analyses"] == []
    assert sorted(collections.rglob("*")) == artifacts
    assert (case_folder / "case.json").read_bytes() == original


def test_published_plugin_cannot_be_replaced_by_a_different_manifest(memory_case):
    library, case_id, stage = memory_case
    original = publish(memory_case, manifest(stage))
    replacement = manifest(
        stage, text="PID,Image,Kind\n11,Changed,system\n12,Shell,user\n8,Utility,user\n"
    )
    with pytest.raises(ValueError):
        publish(memory_case, replacement)
    [result] = original["results"]
    assert library.rows(case_id, result["analysis_index"])["rows"][0][2] == "Console"


def test_portable_package_without_capture_keeps_grids_and_provenance(memory_case):
    from fireblade.web.memory_results import resolve_memory_results

    library, case_id, stage = memory_case
    folder = library.library.folder(case_id)
    capture = folder / "evidence" / "memory" / SOURCE["name"]
    capture.write_bytes(b"a memory capture")
    result = publish(memory_case, manifest(stage))
    library.export_package(case_id, include_sources=False)
    package = library.package_file(case_id)
    with ZipFile(package) as archive:
        assert not any(Path(name).name == SOURCE["name"] for name in archive.namelist())
    restored_id = library.import_package(package)["id"]
    [restored] = resolve_memory_results(library, restored_id, RUN, 1, result["results"])
    assert restored["recorded_path"] != result["results"][0]["recorded_path"]
    assert library.rows(restored_id, restored["analysis_index"])["total"] == 3
    assert library.case(restored_id)["analyses"][0]["source_info"]["memory"]["source"] == SOURCE
