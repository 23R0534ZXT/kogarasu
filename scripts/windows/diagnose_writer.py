"""Observe real PDF/ODT conversion using only private synthetic temporary files."""

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Condition
from urllib.parse import urlsplit
from urllib.request import url2pathname
from zipfile import ZipFile

from fireblade.web import client_documents

CAPTURE_BYTES = 8192
MARKUP = "<h1>Private Writer diagnostic</h1><p>Synthetic evidence only: alpha 0001.</p>"
SOURCE_TESTS = (
    "tests/web/test_browser_scenario.py::test_both_reports_are_built_from_the_dialog_and_offered_as_links",
    "tests/web/test_browser_evidence_workflow.py::test_report_exports_the_exact_masked_preview",
    "tests/web/test_browser_report_studio.py::test_writer_handoff_creates_a_separate_reviewed_copy",
)


def captured(value):
    raw = value.encode("utf-8", errors="replace") if isinstance(value, str) else value or b""
    return dict(
        text=raw[:CAPTURE_BYTES].decode("utf-8", errors="replace"),
        bytes=len(raw),
        truncated=len(raw) > CAPTURE_BYTES,
    )


def exception_info(error):
    return dict(type=type(error).__name__, message=captured(str(error))["text"])


def path_info(path):
    value = str(path)
    return dict(path=value, characters=len(value), utf16_units=len(value.encode("utf-16-le")) // 2)


def conversion_info(command, root):
    if not isinstance(command, (list, tuple)) or "--convert-to" not in command:
        return None
    try:
        source = Path(command[-1]).resolve()
        folder = Path(command[command.index("--outdir") + 1]).resolve()
        uri = next(
            arg.partition("=")[2] for arg in command if arg.startswith("-env:UserInstallation=")
        )
        profile = Path(url2pathname(urlsplit(uri).path)).resolve()
        if not all(path.is_relative_to(root) for path in (source, folder, profile)):
            return None
    except (ValueError, StopIteration, TypeError, OSError):
        return None
    return dict(
        argv=list(map(str, command)),
        argv_lengths=[len(str(arg)) for arg in command],
        source=path_info(source),
        output_directory=path_info(folder),
        profile={**path_info(profile), "uri": uri, "uri_characters": len(uri)},
    )


def output_files(folder):
    """Record only names/sizes in the private conversion directory, never file contents."""
    try:
        return [
            dict(name=path.name, directory=path.is_dir(), bytes=path.stat().st_size)
            for path in sorted(folder.iterdir())[:64]
            if not path.is_symlink()
        ]
    except OSError as error:
        return [dict(exception=exception_info(error))]


@contextmanager
def private_temp_root(root):
    """Keep default temporary allocations observable inside this diagnostic's private root."""
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("The private temporary root must already exist")
    original = tempfile.tempdir
    tempfile.tempdir = str(root)
    try:
        yield dict(
            root=str(root),
            standard_system_temp=False,
            scope="Diagnostic temporary-file defaults confined to a private root; standard OS defaults are not qualified",
        )
    finally:
        tempfile.tempdir = original


@contextmanager
def redirect_profile(root, profile):
    """Diagnostic control only: copy argv and redirect its one private profile argument."""
    root, profile = root.resolve(), profile.resolve()
    if not profile.is_relative_to(root):
        raise ValueError("The controlled profile must remain inside the private fixture root")
    original = subprocess.run
    rewrites = []

    def controlled(*args, **kwargs):
        command = args[0] if args else kwargs.get("args")
        if not isinstance(command, (list, tuple)) or "--convert-to" not in command:
            return original(*args, **kwargs)
        if conversion_info(command, root) is None:
            raise ValueError("Profile controls require private source, output and profile paths")
        indexes = [i for i, arg in enumerate(command) if arg.startswith("-env:UserInstallation=")]
        if len(indexes) != 1:
            raise ValueError("A profile control requires exactly one UserInstallation argument")
        actual = list(command)
        actual[indexes[0]] = "-env:UserInstallation=" + profile.as_uri()
        rewrites.append(
            dict(original_argv=list(command), actual_argv=actual, argument_index=indexes[0])
        )
        if args:
            return original(actual, *args[1:], **kwargs)
        options = dict(kwargs, args=actual)
        return original(**options)

    subprocess.run = controlled
    try:
        yield rewrites
    finally:
        subprocess.run = original


@contextmanager
def observe_subprocess(root):
    """Delegate every call unchanged; observe only conversion paths within this fixture root."""
    original = subprocess.run
    records = []
    active = set()
    condition = Condition()

    def observed(*args, **kwargs):
        command = args[0] if args else kwargs.get("args")
        record = conversion_info(command, root.resolve())
        if record is None:
            return original(*args, **kwargs)
        with condition:
            records.append(record)
            active.add(id(record))
        started = time.monotonic()
        try:
            result = original(*args, **kwargs)
            record.update(
                returncode=result.returncode,
                stdout=captured(result.stdout),
                stderr=captured(result.stderr),
            )
            return result
        except Exception as error:
            record.update(
                exception=exception_info(error),
                stdout=captured(getattr(error, "stdout", None)),
                stderr=captured(getattr(error, "stderr", None)),
            )
            raise
        finally:
            try:
                record["seconds"] = round(time.monotonic() - started, 4)
                record["files_after"] = output_files(Path(record["output_directory"]["path"]))
            finally:
                with condition:
                    active.remove(id(record))
                    condition.notify_all()

    subprocess.run = observed
    try:
        yield records
    finally:
        try:
            # A browser assertion can finish before its renderer. Preserve the
            # original subprocess timeout and collect its result before cleanup.
            with condition:
                condition.wait_for(lambda: not active)
        finally:
            subprocess.run = original


def writer_version(writer, root):
    if writer is None:
        return dict(status="unavailable")
    command = [writer, "-env:UserInstallation=" + (root / "version-profile").as_uri(), "--version"]
    record = dict(argv=command)
    started = time.monotonic()
    try:
        result = subprocess.run(command, capture_output=True, timeout=15, check=False)
        record.update(
            returncode=result.returncode,
            stdout=captured(result.stdout),
            stderr=captured(result.stderr),
        )
    except Exception as error:
        record["exception"] = exception_info(error)
    record["seconds"] = round(time.monotonic() - started, 4)
    return record


def verify_output(target, output):
    if output == "pdf":
        with target.open("rb") as stream:
            if not stream.read(5).startswith(b"%PDF-"):
                raise ValueError("Diagnostic conversion did not produce a PDF signature")
    else:
        with ZipFile(target) as archive:
            if archive.read("mimetype") != b"application/vnd.oasis.opendocument.text":
                raise ValueError("Diagnostic conversion did not produce an ODT document")


def profile_control(root, folder, output_format):
    target = folder / ("report." + output_format)
    profile = root / ("control-" + output_format)
    case = dict(
        location="api-depth",
        format=output_format,
        target=path_info(target),
        scope="diagnostic control only; baseline results are unchanged",
    )
    started = time.monotonic()
    # The outer observer must receive the actual argv after the one-argument control.
    with observe_subprocess(root) as commands:
        with redirect_profile(root, profile) as rewrites:
            try:
                getattr(client_documents, output_format)(
                    MARKUP, "Private Writer diagnostic", target
                )
                verify_output(target, output_format)
                case.update(status="passed", bytes=target.stat().st_size)
            except Exception as error:
                case.update(status="failed", exception=exception_info(error))
    case.update(seconds=round(time.monotonic() - started, 4), rewrites=rewrites, commands=commands)
    return case


def diagnose(output):
    candidates = {
        name: shutil.which(name)
        for name in ("soffice", "soffice.com", "soffice.exe", "libreoffice")
    }
    report = dict(
        scope="private synthetic temporary fixtures only; no environment or document contents recorded",
        platform=sys.platform,
        python=platform.python_version(),
        python_executable=sys.executable,
        writer_candidates=candidates,
        writer_selected=candidates["soffice"] or candidates["libreoffice"],
        status="running",
        cases=[],
        profile_controls=[],
    )
    output.parent.mkdir(parents=True, exist_ok=True)

    def save():
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    with (
        tempfile.TemporaryDirectory(prefix="fw-", dir=os.environ.get("RUNNER_TEMP")) as temporary,
        private_temp_root(Path(temporary)) as temporary_scope,
    ):
        root = Path(temporary).resolve()
        report["private_fixture_root"] = str(root)
        report["temporary_root_scope"] = temporary_scope
        save()
        report["version"] = writer_version(report["writer_selected"], root)
        save()
        locations = {
            "short": root / "short",
            "api-depth": root
            / "AppData/Local/Temp/pytest-of-runneradmin/pytest-0/audit-cases14"
            / ("0" * 32)
            / "reports",
        }
        for location, folder in locations.items():
            folder.mkdir(parents=True)
            for output_format in ("pdf", "odt"):
                target = folder / ("report." + output_format)
                case = dict(location=location, format=output_format, target=path_info(target))
                started = time.monotonic()
                with observe_subprocess(root) as commands:
                    try:
                        getattr(client_documents, output_format)(
                            MARKUP, "Private Writer diagnostic", target
                        )
                        verify_output(target, output_format)
                        case.update(status="passed", bytes=target.stat().st_size)
                    except Exception as error:
                        case.update(status="failed", exception=exception_info(error))
                case.update(seconds=round(time.monotonic() - started, 4), commands=commands)
                report["cases"].append(case)
                save()
        baseline = {(case["location"], case["format"]): case["status"] for case in report["cases"]}
        if all(
            baseline["short", fmt] == "passed" and baseline["api-depth", fmt] == "failed"
            for fmt in ("pdf", "odt")
        ):
            for output_format in ("pdf", "odt"):
                report["profile_controls"].append(
                    profile_control(root, locations["api-depth"], output_format)
                )
                save()
    report["status"] = (
        "passed" if all(case["status"] == "passed" for case in report["cases"]) else "failed"
    )
    save()
    return report


def source_failures(output):
    """Run only the three actual failures, observing their private renderer calls."""
    import pytest

    from scripts.qualification.release_0181 import verify_junit

    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    log, junit = output.with_name("source-tests.log"), output.with_name("source-tests.xml")
    report = dict(
        status="running", expected_nodeids=list(SOURCE_TESTS), log=str(log), junit=str(junit)
    )
    with (
        tempfile.TemporaryDirectory(prefix="fwt-", dir=os.environ.get("RUNNER_TEMP")) as temporary,
        private_temp_root(Path(temporary)) as temporary_scope,
    ):
        root = Path(temporary).resolve()
        basetemp = root / "AppData/Local/Temp/pytest-of-runneradmin/pytest-0"
        basetemp.parent.mkdir(parents=True)
        arguments = ["-q", *SOURCE_TESTS, f"--basetemp={basetemp}", f"--junitxml={junit}"]
        report.update(
            private_fixture_root=str(root),
            temporary_root_scope=temporary_scope,
            pytest_arguments=arguments,
        )
        with observe_subprocess(root) as commands:
            report["commands"] = commands
            output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            with log.open("w", encoding="utf-8") as stream:
                with redirect_stdout(stream), redirect_stderr(stream):
                    report["pytest_exit_code"] = int(pytest.main(arguments))
        try:
            report["results"] = verify_junit(junit, SOURCE_TESTS)
            report["status"] = "passed" if report["pytest_exit_code"] == 0 else "failed"
        except Exception as error:
            report.update(status="failed", verification_error=exception_info(error))
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--include-source-failures", action="store_true")
    args = parser.parse_args(argv)
    output = args.out.resolve()
    report = diagnose(output)
    if args.include_source_failures:
        if report["status"] == "passed":
            report["source_tests"] = source_failures(output.with_name("source-report.json"))
            if report["source_tests"]["status"] != "passed":
                report["status"] = "failed"
        else:
            report["source_tests"] = dict(status="not-run", reason="Minimal conversions failed")
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
