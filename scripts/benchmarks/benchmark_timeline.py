"""Independent synthetic oracle for timeline indexing, deep pages and entities."""

import argparse
import csv
import hashlib
import json
import threading
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psutil

from fireblade.core.collection import atomic_json
from fireblade.core.engine import Case
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.timeline import TimelineStore
from fireblade.core.workspace_reader import WorkspaceReader

EXPORT_HEADERS = [
    "Date_UTC",
    "Analyse",
    "Source",
    "Ligne_source",
    "Date_source",
    "Résumé_d’événement",
    "Note",
    "Signet",
    "Fuseau_UTC_supposé",
    "SHA256_source_à_l_import",
    "Champ_de_date",
    "Clock_status",
    "Clock_zone",
    "UTC_offset_seconds",
]


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    if not __debug__:
        raise SystemExit("Qualification requires assertions enabled (do not use Python -O).")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--rows", type=int, default=250000)
    args = parser.parse_args()
    if not 250 <= args.rows <= 10000000:
        parser.error("Choose between 250 and 10000000 records")
    args.directory.mkdir(parents=True, exist_ok=False)
    source = args.directory / "events.csv"
    origin = datetime(2026, 1, 1, tzinfo=UTC)
    report = dict(status="running", rows=args.rows)
    timings = {}
    monitor = None
    monitor_started = False
    stop = threading.Event()

    def measure(name, fn):
        start = time.perf_counter()
        result = fn()
        timings[name] = round(time.perf_counter() - start, 3)
        return result

    def timestamp(n):
        return (origin + timedelta(seconds=n)).strftime("%Y-%m-%dT%H:%M:%S") + f".{n % 1000:09d}Z"

    try:
        with source.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(
                ["Timestamp", "User", "SourceIP", "Path", "SHA256", "Description", "ID"]
            )
            for n in range(args.rows):
                writer.writerow(
                    [
                        timestamp(n),
                        f"user{n % 101:04}",
                        f"10.0.0.{n % 51}",
                        f"C:/Evidence/file-{n % 31}",
                        f"{n % 7:064x}",
                        "Événement synthétique — valeur exacte",
                        f"0009007199254740993{n}",
                    ]
                )
        before = digest(source)
        process = psutil.Process()
        peak = [process.memory_info().rss]

        def watch():
            while not stop.wait(0.025):
                peak[0] = max(peak[0], process.memory_info().rss)

        monitor = threading.Thread(target=watch)
        monitor.start()
        monitor_started = True
        # Register each resource immediately after successful construction. If the
        # next constructor or close fails, all the others still get cleaned up.
        with ExitStack() as resources:
            case = Case(args.directory / "events.timeline", memory_mb=64)
            resources.callback(case.close)
            store = TimelineStore(memory_mb=64)
            resources.callback(store.close)
            info = measure("source_import_s", lambda: case.import_csv(source))
            document = AnalysisSnapshot(str(case.path), info, View(), b"")
            reader = WorkspaceReader([document], active=case)
            measure("index_s", lambda: store.build(reader, {document.path: 0}))
            result = measure(
                "entity_query_s", lambda: store.page(text="user0042", kind="user", exact=True)
            )
            expected = (args.rows - 1 - 42) // 101 + 1
            assert result["count"] == expected, "Independent entity count differs"
            last = measure("last_page_s", lambda: store.page(offset=args.rows - 250))
            assert [r[1] for r in last["rows"]] == list(range(args.rows - 249, args.rows + 1)), (
                "Deep-page IDs differ"
            )
            extent = store.extent()
            histogram = measure("histogram_s", lambda: store.histogram(extent[0], extent[1]))
            assert sum(r[2] for r in histogram["rows"]) == args.rows, "Histogram count differs"
            target = args.directory / "matches.csv"
            receipt = measure(
                "filtered_export_s",
                lambda: store.export_csv(
                    target, text="user0042", kind="user", exact=True, receipt=True
                ),
            )
            assert (
                receipt["written"] == receipt["expected"] == receipt["verified_rows"] == expected
            ), "Export receipt count differs"
            observed = 0
            with target.open(encoding="utf-8-sig", newline="") as stream:
                rows = csv.reader(stream)
                assert next(rows, None) == EXPORT_HEADERS, "Export header differs"
                for n in range(42, args.rows, 101):
                    row = next(rows, None)
                    assert row is not None and len(row) == len(EXPORT_HEADERS), (
                        "Missing or malformed export record"
                    )
                    assert int(row[3]) == n + 1 and "user0042" in row[5], "Export identity differs"
                    display_time = (origin + timedelta(seconds=n)).strftime("%Y-%m-%d %H:%M:%S")
                    if n % 1000:
                        display_time += f".{n % 1000:09d}"
                    assert row[0] == display_time + " UTC" and row[4] == timestamp(n), (
                        "Export timestamp differs"
                    )
                    assert row[10:] == ["Timestamp", "explicit", "UTC", "0"], (
                        "Export clock metadata differs"
                    )
                    assert (
                        Path(row[1]) == case.path
                        and Path(row[2]) == source.resolve()
                        and row[9] == before
                    ), "Export provenance differs"
                    observed += 1
                assert next(rows, None) is None, "Export contains extra records"
            assert observed == expected and digest(target) == receipt["sha256"], (
                "Export file differs from receipt"
            )
            assert digest(source) == before, "Source bytes changed"
            report.update(
                source_bytes=source.stat().st_size,
                source_sha256=before,
                memory_limit_mb_per_database=64,
                entity_matches=expected,
                verified_export_rows=observed,
                export_sha256=digest(target),
                timings=timings,
                checks=[
                    "source_integrity",
                    "full_count",
                    "last_page_independent_oracle",
                    "entity_count_independent_oracle",
                    "histogram_count",
                    "every_filtered_export_row_id",
                    "independent_export_count_header_hash",
                ],
                caveat="Synthetic repeated entities; Linux source engine. Memory budgets are per DuckDB database, not total process RSS.",
            )
        report.update(status="passed", peak_process_rss_mib=round(peak[0] / 1024**2, 1))
    except BaseException as error:
        report.update(status="failed", error=str(error) or type(error).__name__, timings=timings)
        raise
    finally:
        stop.set()
        if monitor_started:
            monitor.join()
        atomic_json(args.directory / "results.json", report)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
