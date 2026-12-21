"""Exercise the real receipt writer using only private synthetic temporary files."""

import argparse
import json
import os
import platform
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fireblade.core.collection import atomic_json

BATCHES = 200
WORKERS = 2
FORMATS = ("simple", "fireblade-collection")


def values_for(format_name, batch):
    values = [
        {"receipt": marker, "batch": batch, "text": "preuve synthétique uniquement"}
        for marker in ("a", "b")
    ]
    if format_name == "fireblade-collection":
        for value in values:
            value.update(
                format=format_name,
                files=[
                    {"source": f"synthetic-{value['receipt']}-{row}.csv", "rows": row}
                    for row in range(513)
                ],
            )
    return values


def probe():
    started = time.monotonic()
    report = dict(
        scope="Private synthetic fixtures; real atomic_json; final JSON checked after both writers finish each batch",
        platform=sys.platform,
        python=platform.python_version(),
        python_executable=sys.executable,
        writer_module=atomic_json.__module__,
        writer_module_path=sys.modules[atomic_json.__module__].__file__,
        batches_per_format=BATCHES,
        workers=WORKERS,
        expected_calls=BATCHES * WORKERS * len(FORMATS),
        completed_calls=0,
        exception_count=0,
        validation_error_count=0,
        errors=[],
        formats=[],
    )

    def failed(kind, format_name, batch, error):
        report[kind + "_count"] += 1
        if len(report["errors"]) < 20:
            report["errors"].append(
                dict(kind=kind, format=format_name, batch=batch, error=str(error)[:2048])
            )

    with tempfile.TemporaryDirectory(prefix="fwpub-", dir=os.environ.get("RUNNER_TEMP")) as tmp:
        root = Path(tmp).resolve()
        target = root / "collection.json"
        report["private_fixture_root"] = str(root)
        with ThreadPoolExecutor(max_workers=WORKERS) as executor:
            for format_name in FORMATS:
                results = dict(format=format_name, batches=0, valid_json=0, clean_batches=0)
                winners = Counter()
                for batch in range(BATCHES):
                    values = values_for(format_name, batch)
                    ready = threading.Barrier(WORKERS)

                    def write(value, ready=ready):
                        ready.wait(timeout=10)
                        atomic_json(target, value)

                    futures = [executor.submit(write, value) for value in values]
                    for future in futures:
                        try:
                            future.result()
                            report["completed_calls"] += 1
                        except Exception as error:
                            failed("exception", format_name, batch, error)
                    results["batches"] += 1
                    try:
                        actual = json.loads(target.read_bytes())
                        if actual not in values:
                            raise ValueError(
                                "Final JSON is not one complete expected batch payload"
                            )
                        winners[actual["receipt"]] += 1
                        results["valid_json"] += 1
                    except Exception as error:
                        failed("validation_error", format_name, batch, error)
                    entries = list(root.iterdir())
                    if entries == [target]:
                        results["clean_batches"] += 1
                    else:
                        failed(
                            "validation_error",
                            format_name,
                            batch,
                            "Unexpected private files: " + repr([path.name for path in entries]),
                        )
                results["winning_receipts"] = dict(winners)
                report["formats"].append(results)
    report["private_root_removed"] = not root.exists()
    report["seconds_observed_only"] = round(time.monotonic() - started, 4)
    passed = (
        report["completed_calls"] == report["expected_calls"]
        and report["exception_count"] == report["validation_error_count"] == 0
        and report["private_root_removed"]
        and all(
            item["batches"] == item["valid_json"] == item["clean_batches"] == BATCHES
            for item in report["formats"]
        )
    )
    report["status"] = "passed" if passed else "failed"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = probe()
    except Exception as error:
        report = dict(
            status="failed",
            exception=dict(type=type(error).__name__, message=str(error)[:2048]),
        )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
