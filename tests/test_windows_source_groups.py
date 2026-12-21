"""Run small real pytest suites to qualify complete Windows source partitioning."""

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/windows/source_suite.py"
GROUPS = {"core", "desktop", "browser-1", "browser-2", "browser-3", "browser-4", "other"}


@pytest.fixture
def suite(tmp_path):
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths=["tests"]\n')
    files = {
        "tests/core/test_core.py": "def test_core(): assert False\n",
        "tests/ui/test_desktop.py": "def test_desktop(): pass\n",
        **{
            f"tests/web/test_browser_{letter}.py": f"def test_browser_{letter}(): pass\n"
            for letter in "abcd"
        },
        "tests/web/test_api.py": "def test_api(): pass\n",
        "tests/new_category/test_new.py": "def test_new(): pass\n",
        "tests/alternate_test.py": "def test_alternate(): pass\n",
        "tests/test_empty.py": "VALUE = 1\n",
        "tests/test_skipped_module.py": (
            'import pytest\npytest.skip("Existing module capability guard", allow_module_level=True)\n'
        ),
    }
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    (root / "tests/helper.py").write_text("def test_not_discoverable(): assert False\n")
    return root, set(files)


def run_group(root, group, out):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), "--group", group, "--out", str(out)],
        capture_output=True,
        text=True,
        timeout=45,
    )
    manifest = out / f"windows-source-{group}-manifest.json"
    return result, json.loads(manifest.read_text()) if manifest.is_file() else None


def test_real_collection_is_partitioned_once_and_only_selected_files_are_run(suite, tmp_path):
    root, expected = suite
    result, manifest = run_group(root, "other", tmp_path / "reports")
    assert result.returncode == 0, result.stdout + result.stderr
    assert set(manifest["groups"]) == GROUPS
    flattened = [path for files in manifest["groups"].values() for path in files]
    assert Counter(flattened) == Counter({path: 1 for path in expected})
    assert manifest["files"] == manifest["groups"]["other"]
    assert manifest["status"] == "passed" and manifest["exit_code"] == 0
    assert manifest["python_executable"] == sys.executable
    assert manifest["command"][-len(manifest["files"]) :] == manifest["files"]
    cases = list(ET.parse(manifest["junit"]).iter("testcase"))
    assert {case.get("name") for case in cases if case.find("skipped") is None} == {
        "test_api",
        "test_new",
        "test_alternate",
    }
    assert sum(case.find("skipped") is not None for case in cases) == 1


def test_group_failure_is_reported_without_hiding_pytest_exit_code(suite, tmp_path):
    root, _ = suite
    result, manifest = run_group(root, "core", tmp_path / "reports")
    assert result.returncode == 1, result.stdout + result.stderr
    assert manifest["files"] == ["tests/core/test_core.py"]
    assert manifest["status"] == "failed" and manifest["exit_code"] == 1
    cases = list(ET.parse(manifest["junit"]).iter("testcase"))
    assert len(cases) == 1 and cases[0].find("failure") is not None


def test_browser_files_are_distributed_deterministically_without_other_tests(suite, tmp_path):
    root, _ = suite
    result, manifest = run_group(root, "browser-1", tmp_path / "reports")
    assert result.returncode == 0, result.stdout + result.stderr
    assert all(len(manifest["groups"][f"browser-{number}"]) == 1 for number in range(1, 5))
    assert manifest["files"] == ["tests/web/test_browser_a.py"]
    cases = list(ET.parse(manifest["junit"]).iter("testcase"))
    assert [case.get("name") for case in cases] == ["test_browser_a"]


def test_empty_group_cannot_fall_back_to_running_the_whole_suite(tmp_path):
    root = tmp_path / "checkout"
    (root / "tests").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths=["tests"]\n')
    marker = root / "was-run"
    (root / "tests/test_other.py").write_text(
        'from pathlib import Path\ndef test_other(): Path("was-run").touch()\n'
    )
    result, manifest = run_group(root, "core", tmp_path / "reports")
    assert result.returncode != 0
    assert manifest["files"] == [] and manifest["status"] == "empty"
    assert not marker.exists()
