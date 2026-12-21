"""Private-process checks for the native Writer diagnostic's observation contract."""

import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from scripts.windows import diagnose_writer


def conversion_arguments(root, executable, *prefix):
    source = root / "report.docx"
    source.write_bytes(b"public synthetic source")
    return [
        str(executable),
        *prefix,
        "-env:UserInstallation=" + (root / "profile").as_uri(),
        "--headless",
        "--convert-to",
        "pdf",
        "--outdir",
        str(root),
        str(source),
    ]


def test_observer_delegates_real_process_and_bounds_only_the_recorded_output(tmp_path, monkeypatch):
    real_run = subprocess.run
    delegated = []

    def run(*args, **kwargs):
        result = real_run(*args, **kwargs)
        delegated.append((args, kwargs, result))
        return result

    monkeypatch.setattr(subprocess, "run", run)
    created = tmp_path / "produced.pdf"
    code = (
        "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(b'public fixture'); "
        "sys.stdout.buffer.write(sys.stdin.buffer.read()); "
        "sys.stderr.buffer.write(b'e'*12500); sys.exit(7)"
    )
    arguments = conversion_arguments(tmp_path, sys.executable, "-c", code, str(created))
    environment = dict(os.environ, WRITER_DIAGNOSTIC_ENV_MARKER="opaque-env-marker-1234")
    with diagnose_writer.observe_subprocess(tmp_path) as records:
        result = subprocess.run(
            arguments, input=b"p" * 12000, capture_output=True, timeout=5, env=environment
        )

    assert subprocess.run is run
    assert delegated[0][0][0] is arguments and delegated[0][1]["env"] is environment
    assert result is delegated[0][2] and result.returncode == 7
    assert result.stdout == b"p" * 12000 and result.stderr == b"e" * 12500
    assert len(records) == 1 and records[0]["argv"] == arguments
    assert records[0]["returncode"] == 7
    assert records[0]["stdout"]["bytes"] == 12000
    assert records[0]["stdout"]["truncated"]
    assert len(records[0]["stderr"]["text"]) == diagnose_writer.CAPTURE_BYTES
    assert records[0]["profile"]["uri"] == (tmp_path / "profile").as_uri()
    assert any(item["name"] == created.name for item in records[0]["files_after"])
    assert "opaque-env-marker-1234" not in json.dumps(records)


def test_observer_restores_run_and_preserves_a_real_spawn_error(tmp_path):
    original = subprocess.run
    arguments = conversion_arguments(tmp_path, tmp_path / "absent-writer.exe")
    with diagnose_writer.observe_subprocess(tmp_path) as records:
        with pytest.raises(FileNotFoundError):
            subprocess.run(arguments, capture_output=True, timeout=5)

    assert subprocess.run is original
    assert len(records) == 1 and records[0]["exception"]["type"] == "FileNotFoundError"


def test_observer_records_inflight_private_renderer_before_restoring_run(tmp_path, monkeypatch):
    original = subprocess.run
    started = Event()

    def run(*args, **kwargs):
        started.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    arguments = conversion_arguments(
        tmp_path,
        sys.executable,
        "-c",
        "import sys,time; time.sleep(0.1); sys.stdout.buffer.write(b'done\\n')",
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with diagnose_writer.observe_subprocess(tmp_path) as records:
            future = pool.submit(subprocess.run, arguments, capture_output=True, timeout=5)
            assert started.wait(timeout=5)
        assert records[0]["returncode"] == 0 and records[0]["stdout"]["text"] == "done\n"
        assert future.result(timeout=5).returncode == 0
    assert subprocess.run is run


def test_missing_writer_is_a_failed_json_diagnostic_and_fixtures_are_removed(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(diagnose_writer.shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        diagnose_writer,
        "source_failures",
        lambda _output: pytest.fail("No source tests after minimal failure"),
    )
    output = tmp_path / "report.json"

    code = diagnose_writer.main(["--out", str(output), "--include-source-failures"])

    report = json.loads(output.read_text(encoding="utf-8"))
    assert code == 1 and report["status"] == "failed"
    assert json.loads(capsys.readouterr().out) == report
    assert [(case["location"], case["format"]) for case in report["cases"]] == [
        ("short", "pdf"),
        ("short", "odt"),
        ("api-depth", "pdf"),
        ("api-depth", "odt"),
    ]
    assert all(case["status"] == "failed" and case["exception"] for case in report["cases"])
    assert report["source_tests"]["status"] == "not-run"
    assert not Path(report["private_fixture_root"]).exists()


@pytest.mark.parametrize("outcome", ["passed", "skipped", "missing"])
def test_source_harness_requires_exactly_three_real_successes(tmp_path, outcome):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths=["."]\n')
    source = project / "test_writer_diagnostic_source.py"
    source.write_text(
        "import pytest\ndef test_first(): pass\ndef test_second(): pass\n"
        + (
            'def test_third(): pytest.skip("private capability guard")\n'
            if outcome == "skipped"
            else "def test_third(): pass\n"
        )
    )
    nodes = [f"{source.name}::test_{name}" for name in ("first", "second", "third")]
    if outcome == "missing":
        nodes[-1] = f"{source.name}::test_absent"
    output = tmp_path / "reports/source-report.json"
    code = (
        "import json,sys; from pathlib import Path; "
        "from scripts.windows import diagnose_writer as d; "
        "d.SOURCE_TESTS=json.loads(sys.argv[1]); "
        "r=d.source_failures(Path(sys.argv[2])); print(json.dumps(r)); "
        "sys.exit(0 if r['status']=='passed' else 1)"
    )
    root = Path(__file__).resolve().parents[1]
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join((str(root), str(root / "src"))))
    result = subprocess.run(
        [sys.executable, "-c", code, json.dumps(nodes), str(output)],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        timeout=45,
    )

    assert output.is_file(), result.stdout + result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert result.returncode == (0 if outcome == "passed" else 1)
    assert report["status"] == ("passed" if outcome == "passed" else "failed")
    assert report["expected_nodeids"] == nodes
    assert Path(report["log"]).is_file() and Path(report["junit"]).is_file()
    assert not Path(report["private_fixture_root"]).exists()


@pytest.mark.parametrize("keyword_args", [False, True])
def test_profile_control_copies_only_profile_argument_and_outer_observer_sees_it(
    tmp_path, monkeypatch, keyword_args
):
    folder = tmp_path / "deep" / "reports"
    folder.mkdir(parents=True)
    arguments = conversion_arguments(
        folder,
        sys.executable,
        "-c",
        "import json,sys; print(json.dumps(sys.argv[1:])); sys.exit(6)",
    )
    before = list(arguments)
    profile = tmp_path / "control-profile"
    real_run = subprocess.run
    forwarded = []

    def run(*args, **kwargs):
        result = real_run(*args, **kwargs)
        forwarded.append((args[0] if args else kwargs["args"], kwargs, result))
        return result

    monkeypatch.setattr(subprocess, "run", run)
    environment = dict(os.environ)
    options = dict(capture_output=True, timeout=5, env=environment)
    with diagnose_writer.observe_subprocess(tmp_path) as records:
        with diagnose_writer.redirect_profile(tmp_path, profile) as rewrites:
            result = (
                subprocess.run(args=arguments, **options)
                if keyword_args
                else subprocess.run(arguments, **options)
            )

    actual, passed_options, returned = forwarded[0]
    index = next(i for i, arg in enumerate(before) if arg.startswith("-env:UserInstallation="))
    assert arguments == before and actual is not arguments
    assert [i for i, (old, new) in enumerate(zip(before, actual, strict=True)) if old != new] == [
        index
    ]
    assert actual[index] == "-env:UserInstallation=" + profile.as_uri()
    assert passed_options["env"] is environment and passed_options["timeout"] == 5
    assert result is returned and result.returncode == 6
    assert json.loads(result.stdout) == actual[3:]
    assert records[0]["argv"] == actual == rewrites[0]["actual_argv"]
    assert rewrites[0]["original_argv"] == before
    assert records[0]["source"]["path"] == str(folder / "report.docx")
    assert records[0]["output_directory"]["path"] == str(folder)
    assert subprocess.run is run


def test_profile_control_refuses_a_nonprivate_profile_before_changing_run(tmp_path):
    original = subprocess.run
    outside = tmp_path.parent / (tmp_path.name + "-outside")

    with pytest.raises(ValueError, match="private"):
        with diagnose_writer.redirect_profile(tmp_path, outside):
            pytest.fail("A control must not use a profile outside the private fixture root")

    assert subprocess.run is original and not outside.exists()


@pytest.mark.parametrize("fail_inside", [False, True])
def test_private_temp_root_confines_defaults_and_restores_none_on_every_exit(
    tmp_path, monkeypatch, fail_inside
):
    monkeypatch.setattr(tempfile, "tempdir", None)
    caught = False
    try:
        with diagnose_writer.private_temp_root(tmp_path) as scope:
            with tempfile.TemporaryDirectory(prefix="allocated-") as temporary:
                allocated = Path(temporary)
                assert allocated.parent == tmp_path
            if fail_inside:
                raise RuntimeError("Private scope probe")
    except RuntimeError as error:
        assert str(error) == "Private scope probe"
        caught = True

    assert caught == fail_inside and tempfile.tempdir is None
    assert not allocated.exists() and scope["standard_system_temp"] is False


def test_observer_sees_default_allocated_profile_outside_the_deep_case_unchanged(tmp_path):
    folder = tmp_path / "case" / ("0" * 32) / "reports"
    folder.mkdir(parents=True)
    source = folder / "report.docx"
    source.write_bytes(b"public fixture")
    with diagnose_writer.private_temp_root(tmp_path):
        with tempfile.TemporaryDirectory(prefix="profile-") as temporary:
            profile = Path(temporary)
            arguments = [
                sys.executable,
                "-c",
                "pass",
                "-env:UserInstallation=" + profile.as_uri(),
                "--convert-to",
                "pdf",
                "--outdir",
                str(folder),
                str(source),
            ]
            with diagnose_writer.observe_subprocess(tmp_path) as records:
                result = subprocess.run(arguments, capture_output=True, timeout=5)
            assert result.returncode == 0 and records[0]["argv"] == arguments
            assert records[0]["profile"]["path"] == str(profile)
            assert profile.parent == tmp_path and not profile.is_relative_to(folder)
    assert not profile.exists()
