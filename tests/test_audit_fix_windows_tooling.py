"""Portable regressions for Windows build/QA contracts using dummy local files.

No Windows registry, binaries, external parsers, downloads, or user data.
"""

import hashlib
import json
import os
import stat
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.windows import (
    build,
    build_forensic_tools,
    bundle,
    existing_dataset,
    qa_process,
    qualify,
    reader_matrix,
    source,
    verify,
    version_info,
)


def test_archive_extraction_never_merges_stale_cache(tmp_path):
    archive = tmp_path / "new.zip"
    destination = tmp_path / "old"
    destination.mkdir()
    (destination / "old.txt").write_text("older artifact", encoding="utf-8")
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("new.txt", "new artifact")
    with pytest.raises(ValueError):
        build_forensic_tools.unpack(archive, destination)
    assert list(destination.iterdir()) == [destination / "old.txt"]
    fresh = tmp_path / "fresh"
    build_forensic_tools.unpack(archive, fresh)
    assert list(fresh.iterdir()) == [fresh / "new.txt"]


def test_path_budget_fails_closed_on_referenced_nonrule_resources(tmp_path):
    notice = tmp_path / "legal" / ("nested" * 20) / "NOTICE.txt"
    notice.parent.mkdir(parents=True)
    notice.write_text("notice", encoding="utf-8")
    with pytest.raises(ValueError, match="long"):
        build_forensic_tools.shorten_paths(tmp_path)
    assert notice.read_text(encoding="utf-8") == "notice"


def test_rule_path_mapping_points_to_final_file_after_shortening(tmp_path):
    rule = (
        tmp_path
        / "forensic-tools"
        / "Hayabusa"
        / "rules"
        / "sample"
        / "nested"
        / ("description" * 18 + ".yml")
    )
    rule.parent.mkdir(parents=True)
    rule.write_text("title: Sample", encoding="utf-8")
    original = rule.relative_to(tmp_path).as_posix()
    result = build_forensic_tools.shorten_paths(tmp_path)
    assert set(result) == {original}
    assert (tmp_path / result[original]).read_text(encoding="utf-8") == "title: Sample"


def test_python_notice_inventory_includes_all_pinned_runtime_roots():
    root = Path(__file__).resolve().parents[1]
    requirements = [
        line.split("==")[0].strip().casefold()
        for line in (root / "requirements/runtime.txt").read_text().splitlines()
        if "==" in line and not line.startswith("#")
    ]
    assert set(requirements) <= {name.casefold() for name in bundle.DISTRIBUTIONS}


def test_source_runtime_probe_reads_every_version_pin(tmp_path):
    requirements = tmp_path / "runtime.txt"
    requirements.write_text("# Example\nfirst==1.0\nsecond==2.0\n", encoding="utf-8")
    # A change to any direct dependency must invalidate the source-launch
    # environment, not merely the DuckDB/Qt/openpyxl subset.
    assert hasattr(source, "runtime_pins")
    assert source.runtime_pins(requirements) == {"first": "1.0", "second": "2.0"}


@pytest.mark.parametrize("misreported", [False, True])
def test_visual_matrix_requires_each_requested_scale_to_be_observed(
    tmp_path, monkeypatch, misreported
):
    # Baseline imports winreg on Windows; supply an inert stub on other hosts.
    # The stub is never backed by a user's registry.
    import importlib

    stub = SimpleNamespace(
        HKEY_CURRENT_USER=0,
        REG_DWORD=4,
        CreateKey=lambda *_: 1,
        QueryValueEx=lambda *_: (1, 4),
        SetValueEx=lambda *_: None,
        DeleteValue=lambda *_: None,
        CloseKey=lambda *_: None,
    )
    monkeypatch.setitem(sys.modules, "winreg", stub)
    matrix = importlib.import_module("scripts.windows.visual_matrix")
    folder = tmp_path / "bundle"
    folder.mkdir()
    exe = folder / "Fireblade.exe"
    exe.write_bytes(b"dummy")
    out = tmp_path / "reports"

    def run(command, **_kwargs):
        report = Path(command[-1])
        mode, scale = report.parent.name.split("-")
        factor = float(scale)
        if misreported and (mode, factor) == ("light", 1.25):
            factor = 1.0
        (report.parent / "capture.png").write_bytes(b"synthetic screenshot")
        report.write_text(
            json.dumps(
                dict(
                    status="passed",
                    scale_factor=factor,
                    frozen=True,
                    platform="win32",
                    qt_platform="windows",
                    observed_theme=mode,
                    palette_dark=mode == "dark",
                    checks=[
                        dict(name=name, status="passed")
                        for name in sorted(matrix.APPEARANCE_CHECKS)
                    ],
                    screenshots=["capture.png"],
                )
            ),
            encoding="utf-8",
        )
        return 0

    monkeypatch.setattr(matrix, "run_executable", run)
    monkeypatch.setattr(sys, "argv", ["visual_matrix", "--exe", str(exe), "--out", str(out)])
    if misreported:
        with pytest.raises(RuntimeError, match=r"Visual QA did not attest light x 1\.25"):
            matrix.main()
    else:
        matrix.main()


def test_dataset_reference_metadata_must_agree_before_reuse(tmp_path):
    content = b"ID,Text\n1,alpha\n2,beta\n"
    digest = hashlib.sha256(content).hexdigest()
    path = tmp_path / "Fireblade-test-3GiB.csv"
    path.write_bytes(content)
    reference = dict(bytes=len(content), sha256=digest, rows=3, headers=["ID", "Text"])
    manifest = dict(reference, rows=2, archive_sha256="a" * 64)
    with pytest.raises(ValueError):
        existing_dataset.prepare(tmp_path, manifest=manifest, reference=reference)
    assert path.read_bytes() == content


def test_fixed_dataset_cli_rejects_a_different_size(tmp_path, monkeypatch):
    monkeypatch.setattr(qualify.shutil, "disk_usage", lambda *_: SimpleNamespace(free=20 * 1024**3))
    monkeypatch.setattr(qualify, "prepare", lambda *a, **kw: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "qualify",
            "prepare",
            "--directory",
            str(tmp_path / "data"),
            "--out",
            str(tmp_path / "out"),
            "--gib",
            "4",
        ],
    )
    with pytest.raises(SystemExit):
        qualify.main()


def test_qualification_preserves_original_readonly_mode_on_failure(tmp_path):
    path = tmp_path / "sample.txt"
    path.write_text("ordinary sample", encoding="utf-8")
    path.chmod(stat.S_IMODE(path.stat().st_mode) & ~stat.S_IWUSR)
    # Windows chmod exposes a read-only attribute, not independent POSIX bits.
    original = stat.S_IMODE(path.stat().st_mode)
    assert not original & stat.S_IWUSR
    assert hasattr(qualify, "readonly_input")
    try:
        with pytest.raises(RuntimeError, match="simulated"):
            with qualify.readonly_input(path):
                raise RuntimeError("simulated qualification failure")
        assert stat.S_IMODE(path.stat().st_mode) == original
    finally:
        path.chmod(original | stat.S_IWUSR)


def test_bundle_manifest_covers_adjacent_files(tmp_path):
    directory = tmp_path / "bundle"
    directory.mkdir()
    (directory / "Fireblade.exe").write_bytes(b"program")
    (directory / "resource.txt").write_bytes(b"reference")
    assert hasattr(verify, "bundle_manifest")
    manifest = verify.bundle_manifest(directory)
    assert {item["path"]: item["sha256"] for item in manifest} == {
        "Fireblade.exe": hashlib.sha256(b"program").hexdigest(),
        "resource.txt": hashlib.sha256(b"reference").hexdigest(),
    }


def test_bundle_promotion_failure_keeps_previous_complete_build(tmp_path, monkeypatch):
    installed = tmp_path / "Fireblade"
    installed.mkdir()
    (installed / "old.txt").write_bytes(b"previous verified build")
    candidate = tmp_path / "new"
    candidate.mkdir()
    (candidate / "new.txt").write_bytes(b"new build")
    assert hasattr(build, "promote_artifacts")
    real_replace = os.replace

    def replace(first, second):
        if Path(first) == candidate and Path(second) == installed:
            raise OSError("simulated locked destination")
        return real_replace(first, second)

    monkeypatch.setattr(build.os, "replace", replace)
    with pytest.raises(OSError):
        build.promote_artifacts([(candidate, installed)])
    assert (installed / "old.txt").read_bytes() == b"previous verified build"
    assert (candidate / "new.txt").read_bytes() == b"new build"


@pytest.mark.parametrize("machine,expected", [(0x8664, True), (0xAA64, False), (0x14C, False)])
def test_pe_architecture_is_not_just_pointer_width(tmp_path, machine, expected):
    path = tmp_path / "sample.exe"
    # Just a synthetic PE metadata header, never an executable program.
    header = bytearray(128)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 0x3C, 64)
    header[64:68] = b"PE\0\0"
    struct.pack_into("<H", header, 68, machine)
    path.write_bytes(header)
    assert hasattr(version_info, "pe_is_x64")
    assert version_info.pe_is_x64(path) is expected


def test_qa_timeout_observes_process_termination(monkeypatch, tmp_path):
    waits = []

    def wait(*, timeout):
        waits.append(timeout)
        if len(waits) <= 2:
            raise subprocess.TimeoutExpired("dummy", timeout)
        return 9

    taskkills = []
    process = SimpleNamespace(pid=123, wait=wait, kill=lambda: None, poll=lambda: None)
    monkeypatch.setattr(qa_process.subprocess, "Popen", lambda *a, **kw: process)
    monkeypatch.setattr(qa_process.subprocess, "run", lambda *a, **kw: taskkills.append(kw))
    assert qa_process.run_executable(["dummy"], cwd=tmp_path, env={}, timeout=2) == -1
    assert len(waits) == 3
    assert taskkills[0].get("timeout") is not None


def test_reader_matrix_refuses_reuse_of_an_old_result_set(tmp_path, monkeypatch):
    output = tmp_path / "results"
    output.mkdir()
    previous = output / "upstream-tests"
    previous.mkdir()
    (previous / "old.trx").write_text("old report", encoding="utf-8")
    monkeypatch.setattr(
        reader_matrix.urllib.request,
        "urlopen",
        lambda *a, **kw: pytest.fail("No network operation with an existing result directory"),
    )
    with pytest.raises(ValueError):
        reader_matrix.verify(tmp_path / "dummy.exe", output)


def test_nuget_inventory_uses_resolved_assets_not_all_cached_versions(tmp_path):
    from scripts.windows import build_plugin_host

    assets = tmp_path / "project.assets.json"
    assets.write_text(
        json.dumps(
            {
                "libraries": {
                    "Example.Library/1.2.3": {"type": "package"},
                    "Local.Project/1.0.0": {"type": "project"},
                },
                "project": {
                    "frameworks": {
                        "net10.0": {
                            "downloadDependencies": [
                                {"name": "Example.Runtime", "version": "[2.0.0, 2.0.0]"},
                            ]
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    assert hasattr(build_plugin_host, "resolved_nuget_packages")
    assert build_plugin_host.resolved_nuget_packages([assets]) == {
        ("example.library", "1.2.3"),
        ("example.runtime", "2.0.0"),
    }


def test_zip_readback_requires_every_verified_bundle_member(tmp_path):
    archive = tmp_path / "partial.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("Fireblade/Fireblade.exe", b"program")
    expected = [
        {"path": "Fireblade.exe", "bytes": 7, "sha256": hashlib.sha256(b"program").hexdigest()},
        {"path": "resource.txt", "bytes": 9, "sha256": hashlib.sha256(b"reference").hexdigest()},
    ]
    assert hasattr(verify, "verify_bundle_archive")
    with pytest.raises(ValueError):
        verify.verify_bundle_archive(archive, expected)
