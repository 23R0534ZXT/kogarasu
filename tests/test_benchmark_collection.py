"""Folder benchmark uses real collection and Host queries, not fabricated timings."""

import csv
import hashlib
import json

import pytest

from scripts.benchmarks import benchmark_collection as benchmark
from scripts.benchmarks import compare_collection_imports as comparison
from scripts.benchmarks import generate_collection as generator


def test_folder_benchmark_checks_layouts_and_retains_evidence(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    contents = {
        "evtx-one.csv": 'Timestamp,EventId,Marker\n2026-12-01,001,"é,vidence"\n',
        "evtx-two.csv": "Timestamp,EventId,Computer\n2026-12-02,002,North\n2026-12-03,003,South\n",
        "amcache.csv": "Application,SHA1\nExample,abc\n",
    }
    for name, content in contents.items():
        (source / name).write_bytes(content.encode("utf-8"))
    snapshot = benchmark.inventory(source)
    directory = tmp_path / "run"
    result = benchmark.main(
        [
            "--source",
            str(source),
            "--directory",
            str(directory),
            "--cycles",
            "1",
            "--sample-grids",
            "0",
            "--page-size",
            "1",
            "--threads",
            "1",
            "--verify-source-hashes",
            "--deep-pages",
        ]
    )
    assert result == json.loads((directory / benchmark.REPORT_NAME).read_text())
    assert result["status"] == "complete"
    assert result["source_files"] == 3 and result["source_bytes"] == sum(
        len(content.encode("utf-8")) for content in contents.values()
    )
    assert result["rows"] == 4 and result["raw_grids"] == 3
    assert [(item["layout"], item["grids"]) for item in result["layouts"]] == [
        ("files", 3),
        ("artifacts", 2),
        ("combined", 1),
        ("files", 3),
    ]
    assert all(item["rows"] == 4 for item in result["layouts"])
    assert all(item["verified_records"] == 4 for item in result["layouts"][:3])
    assert result["source_unchanged"] and benchmark.inventory(source) == snapshot
    assert result["source_sha256_verified"]
    assert len(result["source_corpus_sha256"]) == 64
    assert result["peak_process_tree_rss_bytes"] > 0
    assert result["minimum_free_bytes"] <= result["initial_free_bytes"]
    assert all(step["ok"] and step["seconds"] >= 0 for step in result["operations"])
    assert result["summary"]["layout_switch / combined"]["count"] == 1
    assert result["summary"]["group_expansion / combined / first"]["count"] == 1
    assert result["summary"]["grid_last_page / files"]["count"] >= 1


def test_folder_benchmark_refuses_writing_inside_source_or_existing_run(tmp_path):
    source = tmp_path / "evidence"
    source.mkdir()
    with pytest.raises(ValueError, match="separate"):
        benchmark.main(["--source", str(source), "--directory", str(source / "run")])
    assert not (source / "run").exists()
    run = tmp_path / "run"
    run.mkdir()
    sentinel = run / "keep.txt"
    sentinel.write_text("Retain me")
    with pytest.raises(FileExistsError):
        benchmark.main(["--source", str(source), "--directory", str(run)])
    assert sentinel.read_text() == "Retain me"


def test_import_only_and_minimum_source_bytes_guard(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    contents = b"Name,Value\nlab,001\n"
    (source / "data.csv").write_bytes(contents)
    with pytest.raises(AssertionError, match="requires at least 50000 regular files"):
        benchmark.main(
            [
                "--source",
                str(source),
                "--directory",
                str(tmp_path / "file-count"),
                "--minimum-source-files",
                "50000",
            ]
        )
    guarded = tmp_path / "guarded"
    with pytest.raises(AssertionError, match="requires at least"):
        benchmark.main(
            [
                "--source",
                str(source),
                "--directory",
                str(guarded),
                "--minimum-source-bytes",
                "100000000000",
            ]
        )
    failed = json.loads((guarded / benchmark.REPORT_NAME).read_text())
    assert failed["status"] == "failed" and failed["source_bytes"] == len(contents)
    assert not (guarded / "cases").exists()

    manifest = tmp_path / "source-manifest.json"
    manifest.write_text(
        json.dumps(
            [
                {
                    "path": "data.csv",
                    "bytes": len(contents),
                    "sha256": hashlib.sha256(contents).hexdigest(),
                }
            ]
        )
    )
    result = benchmark.main(
        [
            "--source",
            str(source),
            "--directory",
            str(tmp_path / "initial"),
            "--import-only",
            "--minimum-source-bytes",
            str(len(contents)),
            "--threads",
            "1",
            "--expected-manifest",
            str(manifest),
        ]
    )
    assert result["status"] == "complete" and result["cycles"] == 0
    assert result["rows"] == 1 and len(result["layouts"]) == 1
    assert "source_allocated_bytes" in result
    assert result["source_manifest_verified"] and result["source_sha256_verified"]
    assert not any(step["operation"] == "layout_switch" for step in result["operations"])


def test_large_synthetic_generator_has_exact_sizes_records_and_hashes(tmp_path):
    source = tmp_path / "synthetic"
    manifest = tmp_path / "manifest.json"
    result = generator.main(
        [
            "--directory",
            str(source),
            "--manifest",
            str(manifest),
            "--files-per-family",
            "3",
            "--rows-per-file",
            "5",
            "--block-rows",
            "2",
        ]
    )
    assert json.loads(manifest.read_text()) == result
    assert result["source_kind"] == "synthetic"
    assert result["files"] == 18 and result["rows"] == 90
    assert result["source_bytes"] == sum(item["bytes"] for item in result["file_manifest"])
    for item in result["file_manifest"]:
        path = source / item["path"]
        assert path.stat().st_size == item["bytes"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
        with path.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.reader(stream))
        assert len(rows) == 6 and len(rows[0]) == 19
    snapshot = benchmark.inventory(source)
    hashes = benchmark.fingerprints(snapshot)
    assert result["corpus_sha256"] == benchmark.corpus_digest(source, hashes)
    assert (
        benchmark.verify_manifest(manifest, source, snapshot, hashes)
        == hashlib.sha256(manifest.read_bytes()).hexdigest()
    )
    tampered = tmp_path / "tampered.json"
    result["file_manifest"][0]["sha256"] = "0" * 64
    tampered.write_text(json.dumps(result))
    with pytest.raises(AssertionError, match="does not match"):
        benchmark.verify_manifest(tampered, source, snapshot, hashes)
    with pytest.raises(FileExistsError):
        generator.generate(source, files_per_family=1, rows_per_file=1, block_rows=1)
    assert benchmark.inventory(source) == snapshot


def test_exact_import_comparison_reports_value_and_schema_differences(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    evidence = source / "data.csv"
    evidence.write_text("Name,Value\nlab,001\n", encoding="utf-8")

    def run(name):
        target = tmp_path / name
        benchmark.main(
            ["--source", str(source), "--directory", str(target), "--import-only", "--threads", "1"]
        )
        return target

    first, repeat = run("first"), run("repeat")
    equal = comparison.compare(first, repeat)
    assert equal["status"] == "equivalent"
    assert equal["exact_matching_rows"] == 1
    assert equal["raw_grid_corpus_sha256_before"] == equal["raw_grid_corpus_sha256_after"]
    evidence.write_text("Name,Value\nlab,002\n", encoding="utf-8")
    changed = comparison.compare(first, run("changed"))
    assert changed["status"] == "different" and changed[
        "changed_source_dispositions_or_sha256"
    ] == ["data.csv"]
    assert changed["mismatches"][0]["differing_columns"] == [
        {"column": "Value", "index": 1, "differences": 1}
    ]
    evidence.write_text("Name,Other\nlab,002\n", encoding="utf-8")
    schema = comparison.compare(first, run("schema"))
    assert schema["status"] == "different" and len(schema["mismatches"]) == 2
    assert {item["before_grids"] for item in schema["mismatches"]} == {0, 1}
