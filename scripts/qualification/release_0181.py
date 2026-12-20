"""Run the remaining release checks and reject missing, skipped or duplicate cases."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
import tomllib
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "config/qualification-0.18.1.json"


def expected_nodes(scope, manifest=MANIFEST):
    data = json.loads(manifest.read_text(encoding="utf-8"))
    nodes = data[scope]
    required = {"windows": 19, "kernel": 1}[scope]
    if len(nodes) != required or len(set(nodes)) != required:
        raise ValueError(f"Expected {required} distinct {scope} qualification cases")
    return nodes


def verify_junit(path, expected):
    """The process exit code alone is insufficient: pytest returns zero on skips."""
    root = ET.parse(path).getroot()
    cases = list(root.iter("testcase"))
    results = []
    for case in cases:
        node = case.get("classname", "").replace(".", "/") + ".py::" + case.get("name", "")
        status = "passed"
        for tag in ("failure", "error", "skipped"):
            if case.find(tag) is not None:
                status = tag
                break
        results.append({"nodeid": node, "status": status, "seconds": case.get("time")})
    counts = Counter(row["nodeid"] for row in results)
    missing = sorted(set(expected) - set(counts))
    extra = sorted(set(counts) - set(expected))
    duplicates = sorted(node for node, count in counts.items() if count != 1)
    unsuccessful = [row for row in results if row["status"] != "passed"]
    suite_errors = [node for node in root.iter("error")]
    if missing or extra or duplicates or unsuccessful or suite_errors:
        raise ValueError(
            json.dumps(
                {
                    "missing": missing,
                    "extra": extra,
                    "duplicates": duplicates,
                    "unsuccessful": unsuccessful,
                    "suite_errors": len(suite_errors),
                }
            )
        )
    return results


def _git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def runtime_record(scope):
    commit = _git("rev-parse", "HEAD")
    expected_commit = os.environ.get("GITHUB_SHA")
    if expected_commit and commit != expected_commit:
        raise ValueError("Checked-out commit differs from the workflow commit")
    if _git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Tracked files differ from the checked-out qualification commit")
    if scope == "windows" and (os.name != "nt" or sys.platform != "win32"):
        raise ValueError("Windows qualification requires native Windows")
    if scope == "kernel" and sys.platform != "linux":
        raise ValueError("Kernel qualification requires native Linux")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    if version != "0.18.1":
        raise ValueError("This qualification manifest targets 0.18.1")
    return {
        "commit": commit,
        "version": version,
        "scope": scope,
        "platform": platform.platform(),
        "os_name": os.name,
        "sys_platform": sys.platform,
        "python": sys.version,
        "executable": sys.executable,
        "manifest_sha256": hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),
        "source_sha256": {
            str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted((ROOT / "src/fireblade").rglob("*.py"))
        },
        "test_sha256": {
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in sorted({node.split("::", 1)[0] for node in expected_nodes(scope)})
        },
        "qualification_sha256": {
            str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted((ROOT / "scripts/qualification").iterdir())
            if path.is_file() and path.suffix in (".py", ".ps1")
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("windows", "kernel"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--noconftest", action="store_true")
    args = parser.parse_args(argv)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = {"scope": args.scope, "passed": False}
    started = time.monotonic()
    code = 1
    try:
        expected = expected_nodes(args.scope)
        runtime = runtime_record(args.scope)
        (out / "runtime.json").write_text(json.dumps(runtime, indent=2) + "\n", encoding="utf-8")
        (out / "expected.json").write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")
        junit = out / "tests.xml"
        fixtures = out / "pytest"
        if junit.exists() or fixtures.exists():
            raise ValueError("Use a fresh output directory; earlier test evidence exists")
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-vv",
            "-ra",
            f"--junitxml={junit}",
            f"--basetemp={fixtures}",
        ]
        if args.noconftest:
            command.append("--noconftest")
        command.extend(expected)
        report["command"] = command
        report["pytest_returncode"] = subprocess.run(command, cwd=ROOT, timeout=1500).returncode
        report["results"] = verify_junit(junit, expected)
        if report["pytest_returncode"]:
            raise ValueError("pytest did not finish successfully")
        if _git("rev-parse", "HEAD") != runtime["commit"]:
            raise ValueError("Source revision changed during qualification")
        if _git("diff", "--name-only", "--", "src", "tests", "scripts", "config"):
            raise ValueError(
                "Tracked qualification or application files were modified during tests"
            )
        report.update(passed=True, commit=runtime["commit"], executed=len(expected))
        code = 0
    except (OSError, ValueError, KeyError, ET.ParseError, subprocess.SubprocessError) as error:
        report["error"] = str(error)
        print(f"Qualification failed: {error}", file=sys.stderr)
    finally:
        report["seconds"] = time.monotonic() - started
        (out / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
