#!/usr/bin/env python3
"""Qualify the confined worker against the Volatility Foundation v0.0.1 fixtures."""

import argparse
import csv
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

FIXTURES = {
    "linux": (
        "linux-sample-1.bin",
        "8ce57b7c7b423173ce970fe8f51e7016c04ef1b4a5f73d5c5f1001d5c18780bc",
        133,
        "ab1b6834e6c57626ce7e0f05f1f2410c9cbc3204ab860f6d039623c42ac4e783",
    ),
    "windows": (
        "win-10_19041-2025_03.dmp",
        "ef92b50aa2ba2f830e3f816eb55ed8d15b0658fdfff0ab7af8adb68f2c8da460",
        120,
        "e695dd6bf0ffad5be5ed4878775837ccb51e166c50db7ec8feb30a696e1a02d8",
    ),
}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def qualify(family, fixtures, output, worker_python):
    capture_name, capture_sha, expected_rows, expected_pids = FIXTURES[family]
    capture = fixtures / capture_name
    symbols = fixtures / f"symbols-{family}"
    if not (symbols / family).is_dir():
        raise ValueError(f"Missing symbol directory: {symbols / family}")
    if sha256(capture) != capture_sha:
        raise ValueError(f"Unexpected capture SHA-256: {capture}")

    job = output / family
    job.mkdir()
    request_path = job / "request.json"
    result_dir = job / "output"
    plugin_id = f"volatility3.plugins.{family}.pslist.PsList"
    request_path.write_text(
        json.dumps(
            {
                "version": 1,
                "os": family,
                "source_path": str(capture),
                "symbol_paths": [str(symbols)],
                "operation": "plugins",
                "plugins": [{"id": plugin_id}],
                "options": {"timeout": 300, "max_rows": 5000},
            }
        ),
        encoding="utf-8",
    )
    log_path = job / "worker.log"
    with log_path.open("wb") as log:
        process = subprocess.run(
            [
                worker_python,
                "-m",
                "kogarasu_volweb_worker",
                "run",
                "--request",
                request_path,
                "--output",
                result_dir,
            ],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=330,
            check=False,
        )
    if process.returncode:
        raise ValueError(f"Worker exited with code {process.returncode}. See {log_path}")

    manifest = json.loads((result_dir / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("version") != 1 or len(manifest["results"]) != 1:
        raise ValueError(f"Unexpected result manifest in {result_dir}")
    result = manifest["results"][0]
    if result["plugin_id"] != plugin_id or result["status"] != "complete":
        raise ValueError(f"Incomplete result: {result}")
    csv_path = result_dir / result["file"]
    actual_csv_sha = sha256(csv_path)
    if actual_csv_sha != result["sha256"]:
        raise ValueError(f"Unexpected result SHA-256: {csv_path}")
    with csv_path.open(encoding="utf-8", newline="") as stream:
        pids = sorted(int(row["PID"]) for row in csv.DictReader(stream))
    pid_sha = hashlib.sha256(json.dumps(pids, separators=(",", ":")).encode()).hexdigest()
    if len(pids) != result["row_count"] or len(pids) != expected_rows or pid_sha != expected_pids:
        raise ValueError(f"Process list differs from the reference for {family}")
    return {
        "os": family,
        "plugin": plugin_id,
        "capture_sha256": capture_sha,
        "result_sha256": actual_csv_sha,
        "pids_sha256": pid_sha,
        "row_count": len(pids),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New directory for the results")
    parser.add_argument("--family", choices=tuple(FIXTURES), action="append")
    parser.add_argument(
        "--python", default=sys.executable, help="Python from the worker environment"
    )
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.exit(1, "Run the recipe with the same unprivileged user as the worker.\n")
    try:
        output = args.output.resolve()
        output.mkdir(mode=0o700)
        for family in dict.fromkeys(args.family or FIXTURES):
            result = qualify(family, args.fixtures.resolve(strict=True), output, args.python)
            print(json.dumps(result, sort_keys=True), flush=True)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
