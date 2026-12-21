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
    assert manifest["command"][1:4] == ["-m", "pytest", "tests"]
    assert set(manifest["selected_nodeids"]) == {
        "tests/web/test_api.py::test_api",
        "tests/new_category/test_new.py::test_new",
        "tests/alternate_test.py::test_alternate",
    }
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
    failures = [case for case in cases if case.find("failure") is not None]
    assert len(failures) == 1 and failures[0].get("name") == "test_core"
    assert manifest["selected_nodeids"] == ["tests/core/test_core.py::test_core"]


def test_browser_files_are_distributed_deterministically_without_other_tests(suite, tmp_path):
    root, _ = suite
    result, manifest = run_group(root, "browser-1", tmp_path / "reports")
    assert result.returncode == 0, result.stdout + result.stderr
    assert all(len(manifest["groups"][f"browser-{number}"]) == 1 for number in range(1, 5))
    assert manifest["files"] == ["tests/web/test_browser_a.py"]
    cases = list(ET.parse(manifest["junit"]).iter("testcase"))
    assert [case.get("name") for case in cases if case.find("skipped") is None] == [
        "test_browser_a"
    ]
    assert manifest["selected_nodeids"] == ["tests/web/test_browser_a.py::test_browser_a"]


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


def test_group_preserves_root_collection_with_homonymous_conftest_imports(suite, tmp_path):
    root, expected = suite
    (root / "tests/__init__.py").touch()
    (root / "tests/conftest.py").write_text('ROOT_SETTING = "root"\n')
    image = root / "tests/image"
    image.mkdir()
    (image / "conftest.py").write_text('SERVER_PACK = "/image-evidence"\n')
    (image / "test_reader.py").write_text(
        "from conftest import SERVER_PACK\n"
        'def test_image_reader(): assert SERVER_PACK == "/image-evidence"\n'
    )
    (root / "tests/web/conftest.py").write_text('WEB_SETTING = "web"\n')
    (root / "tests/web/test_api.py").write_text(
        'from conftest import WEB_SETTING\ndef test_api(): assert WEB_SETTING == "web"\n'
    )

    result, manifest = run_group(root, "other", tmp_path / "reports")

    assert manifest["collection_exit_code"] == 0
    assert result.returncode == 0, result.stdout + result.stderr
    flattened = [path for files in manifest["groups"].values() for path in files]
    assert Counter(flattened) == Counter(
        {path: 1 for path in expected | {"tests/image/test_reader.py"}}
    )
    cases = list(ET.parse(manifest["junit"]).iter("testcase"))
    assert {case.get("name") for case in cases if case.find("skipped") is None} == {
        "test_api",
        "test_new",
        "test_alternate",
        "test_image_reader",
    }


def test_root_collection_errors_are_not_hidden_by_group_selection(suite, tmp_path):
    root, _ = suite
    (root / "tests/test_invalid.py").write_text("def invalid(:\n")

    result, manifest = run_group(root, "browser-1", tmp_path / "reports")

    assert result.returncode == manifest["collection_exit_code"] == 2
    assert manifest["status"] == "collection_failed" and manifest["exit_code"] == 2
    assert "SyntaxError" in result.stdout
