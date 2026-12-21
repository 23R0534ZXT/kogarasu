"""Partition the complete pytest collection and run one Windows source group."""

import argparse
import json
import os
import platform
import subprocess
import sys
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path, PurePosixPath

GROUPS = ("core", "desktop", "browser-1", "browser-2", "browser-3", "browser-4", "other")


def collect_files(root, log):
    import pytest

    files = set()

    class Inventory:
        def pytest_collectstart(self, collector):
            if isinstance(collector, pytest.Module):
                files.add(collector.path.relative_to(root).as_posix())

    with chdir(root), log.open("w", encoding="utf-8") as output:
        with redirect_stdout(output), redirect_stderr(output):
            code = pytest.main(["tests", "--collect-only", "-q"], plugins=[Inventory()])
    return int(code), sorted(files)


def partition(root, files):
    groups = {name: [] for name in GROUPS}
    browsers = []
    for path in files:
        parts = PurePosixPath(path).parts
        if parts[:2] == ("tests", "core"):
            groups["core"].append(path)
        elif parts[:2] == ("tests", "ui"):
            groups["desktop"].append(path)
        elif parts[:2] == ("tests", "web") and parts[-1].startswith("test_browser"):
            browsers.append(path)
        else:
            groups["other"].append(path)
    # Spread the largest browser modules across runners, with stable tie-breaking.
    browsers.sort(key=lambda path: (-(root / path).stat().st_size, path))
    for index, path in enumerate(browsers):
        groups[f"browser-{index % 4 + 1}"].append(path)
    return {name: sorted(paths) for name, paths in groups.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", choices=GROUPS, required=True)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--out", type=Path, default=Path("artifacts/windows-source"))
    args = parser.parse_args(argv)
    root, out = args.root.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    log = out / f"windows-source-{args.group}-collection.log"
    code, files = collect_files(root, log)
    groups = partition(root, files)
    selected = groups[args.group]
    junit = out / f"windows-source-{args.group}.xml"
    command = [sys.executable, "-m", "pytest", "-q", f"--junitxml={junit}", *selected]
    manifest = dict(
        group=args.group,
        head=os.environ.get("GITHUB_SHA"),
        python_executable=sys.executable,
        python_version=platform.python_version(),
        collection_exit_code=code,
        collection_log=str(log),
        groups=groups,
        files=selected,
        command=command,
        junit=str(junit),
        status="collecting",
    )
    report = out / f"windows-source-{args.group}-manifest.json"

    def write_report(status, exit_code=None):
        manifest.update(status=status, exit_code=exit_code)
        report.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    if code:
        write_report("collection_failed", code)
        print(log.read_text(encoding="utf-8"), end="")
        return code
    if not selected:
        write_report("empty", 5)
        print(f"No collectable files in {args.group}; refusing an unbounded pytest invocation.")
        return 5
    write_report("running")
    print(
        json.dumps(dict(group=args.group, files=len(selected), total_files=len(files))), flush=True
    )
    code = subprocess.run(command, cwd=root).returncode
    write_report("passed" if code == 0 else "failed", code)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
