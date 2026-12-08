"""Synthetic indicator-count and source-integrity benchmark."""

import csv
import hashlib
import json
import tempfile
import time
from pathlib import Path

from fireblade.core.engine import Case
from fireblade.core.ioc_hunt import parse_indicators
from fireblade.core.ioc_results import hunt
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.workspace_reader import WorkspaceReader


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def benchmark(root, iocs=50000):
    if not __debug__:
        raise RuntimeError("Qualification requires assertions enabled (do not use Python -O).")
    if not 1 <= iocs <= 50000:
        raise ValueError("Choose 1 to 50000 synthetic indicators")
    rows = iocs * 2
    source = root / "evidence.csv"
    with source.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp", "IP", "Message"])
        for n in range(rows):
            writer.writerow(
                [
                    "2026-11-02T12:00:00Z",
                    f"10.1.{(n % iocs) // 256}.{n % 256}",
                    f"Observed host{n % iocs}.example.org",
                ]
            )
    original = digest(source)
    case = Case(root / "analysis.timeline")
    try:
        case.import_csv(source)
        document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    finally:
        case.close()
    expected = {f"host{n}.example.org" for n in range(iocs)}
    started = time.monotonic()
    batch = parse_indicators("\n".join(f"host{n}.example.org" for n in range(iocs)))
    parse_seconds = time.monotonic() - started
    started = time.monotonic()
    store = hunt(WorkspaceReader([document]), batch, root / "hunts", hit_limit=1000)
    try:
        seconds = time.monotonic() - started
        assert store.metadata["status"] == "complete", "Hunt did not complete"
        assert (
            store.metadata["matching_fields"] == rows and store.metadata["matched_iocs"] == iocs
        ), "Hunt counts differ"
        assert store.metadata["stored_hits"] == min(1000, rows), "Stored hit count differs"
        indicators = store.indicators()
        assert len(indicators) == iocs, "Indicator receipt count differs"
        assert {row[2] for row in indicators} == expected, (
            "A synthetic indicator is missing or duplicated"
        )
        assert all(row[5:7] == (2, 2) for row in indicators), "Expected each indicator twice"
        assert digest(source) == original, "Source bytes changed"
        return dict(
            status="passed",
            rows=rows,
            iocs=iocs,
            parse_seconds=round(parse_seconds, 2),
            scan_seconds=round(seconds, 2),
            matches=store.metadata["matching_fields"],
            stored=store.metadata["stored_hits"],
            source_sha256=original,
            verified_indicators=len(indicators),
        )
    finally:
        store.close()


def main():
    if not __debug__:
        raise SystemExit("Qualification requires assertions enabled (do not use Python -O).")
    try:
        with tempfile.TemporaryDirectory() as folder:
            print(json.dumps(benchmark(Path(folder))))
    except Exception as error:
        print(json.dumps(dict(status="failed", error=str(error))))
        raise


if __name__ == "__main__":
    main()
