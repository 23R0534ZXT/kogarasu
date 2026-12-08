"""Opt-in >14-GiB engine qualification by replaying the existing verified CSV.

Never invokes the dataset generator. This is an engine workload, not a native
Windows GUI test or a performance comparison with Timeline Explorer.
"""

import argparse
import csv
import hashlib
import json
import os
import platform
import shutil
import sys
import tempfile
import time
from pathlib import Path

from scripts.windows.existing_dataset import prepare

REPEATS = 5


def _header(stream):
    """Measure the first logical CSV record, including quoted newlines."""
    parts = []
    length = 0

    def lines():
        nonlocal length
        while line := stream.readline(65537 - length):
            length += len(line)
            if length > 65536:
                raise ValueError("Unexpected fixture header size")
            parts.append(line)
            yield line.decode("utf-8-sig" if len(parts) == 1 else "utf-8")

    try:
        fields = next(csv.reader(lines(), strict=True))
    except (StopIteration, csv.Error, UnicodeError) as error:
        raise ValueError("Unexpected fixture header") from error
    header = b"".join(parts)
    if not fields or not header.endswith(b"\n"):
        raise ValueError("Unexpected fixture header")
    return header


def replay(source, target, expected_hash, repeats=REPEATS):
    """One header, repeated original CSV record bytes, bounded copy buffers."""
    source, target = Path(source), Path(target)
    if target.exists():
        raise FileExistsError(target)
    if not isinstance(repeats, int) or repeats < 1:
        raise ValueError("Replay requires a positive number of copies")
    with source.open("rb") as stream:
        header = _header(stream)
        body_offset = len(header)
        original = stream.seek(0, os.SEEK_END)
        if original <= body_offset:
            raise ValueError("Fixture has no data records")
        stream.seek(-1, os.SEEK_END)
        separator = (
            b""
            if stream.read(1) in (b"\n", b"\r")
            else (b"\r\n" if header.endswith(b"\r\n") else b"\n")
        )
    required = original * repeats + (len(separator) - body_offset) * (repeats - 1)
    if shutil.disk_usage(target.parent).free < required * 2 + 8 * 1024**3:
        raise RuntimeError("Replay plus database/spill requires more free disk space")
    hash_output = hashlib.sha256()
    # A failed exclusive open must never clean up a path owned by somebody else.
    output = target.open("xb")
    owned = os.fstat(output.fileno())
    try:
        with output:
            for iteration in range(repeats):
                hash_input = hashlib.sha256()
                if iteration:
                    output.write(separator)
                    hash_output.update(separator)
                with source.open("rb") as incoming:
                    current_header = incoming.read(body_offset)
                    if current_header != header:
                        raise ValueError("Published source header changed during replay")
                    hash_input.update(current_header)
                    if not iteration:
                        output.write(current_header)
                        hash_output.update(current_header)
                    while data := incoming.read(4 * 1024**2):
                        output.write(data)
                        hash_output.update(data)
                        hash_input.update(data)
                if hash_input.hexdigest() != expected_hash:
                    raise ValueError("Published source SHA-256 mismatch")
            if output.tell() != required:
                raise ValueError("Replayed source size mismatch")
        return dict(
            bytes=required,
            sha256=hash_output.hexdigest(),
            repeats=repeats,
            header_bytes=body_offset,
            added_separator_bytes=len(separator) * (repeats - 1),
            construction="one original header plus repeated original record bytes; add record separators only when missing; no regenerated base CSV",
        )
    except BaseException:
        try:
            if os.path.samestat(owned, target.stat()):
                target.unlink()
        except FileNotFoundError:
            pass
        raise


def qualify(directory, report_path, archive=None):
    from fireblade.core.engine import Case
    from fireblade.core.models import Filter, View
    from fireblade.core.settings import Settings

    if not __debug__:
        raise RuntimeError("Qualification requires Python assertions to be enabled")
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    report_path = Path(report_path).resolve()
    reserved = {
        directory / name
        for name in (
            "spec.json",
            "Fireblade-test-3GiB.csv",
            "Fireblade-test-3GiB.zip",
            "replayed-15GiB.csv",
            "replayed.timeline",
            "replayed.timeline.wal",
            "replayed.timeline.tmp",
        )
    }
    if archive is not None:
        reserved.add(Path(archive).resolve())
    if any(
        report_path == path.resolve() or path.resolve() in report_path.parents for path in reserved
    ):
        raise ValueError("Qualification report aliases a reserved input or output path")
    for name in (
        "replayed-15GiB.csv",
        "replayed.timeline",
        "replayed.timeline.wal",
        "replayed.timeline.tmp",
    ):
        if (directory / name).exists():
            raise FileExistsError(directory / name)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    if report_path.exists():
        raise FileExistsError(report_path)
    report = dict(
        status="running",
        kind="large-replayed-csv-engine",
        platform=sys.platform,
        operating_system=platform.platform(),
        frozen=False,
        native_windows_gui=False,
        comparison_with_tle=False,
        checks=[],
    )

    def flush():
        # Preserve the last complete report if the next write fails.
        with tempfile.NamedTemporaryFile(
            dir=report_path.parent, prefix=report_path.name + ".", suffix=".tmp", delete=False
        ) as stream:
            staged = Path(stream.name)
        try:
            staged.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            staged.replace(report_path)
        finally:
            staged.unlink(missing_ok=True)

    def check(name, operation):
        started = time.perf_counter()
        result = dict(name=name, status="running")
        report["checks"].append(result)
        try:
            result.update(status="passed", details=operation())
        except BaseException as error:
            result.update(status="failed", error=f"{type(error).__name__}: {error}")
            raise
        finally:
            result["seconds"] = round(time.perf_counter() - started, 3)
            flush()

    case = None
    try:
        spec = prepare(directory, archive=archive)
        source = Path(spec["source"])
        target = directory / "replayed-15GiB.csv"
        report["base"] = dict(
            bytes=spec["bytes"], rows=spec["rows"], sha256=spec["sha256"], regenerated=False
        )

        def build():
            result = replay(source, target, spec["sha256"])
            assert result["bytes"] > 14 * 1024**3
            report["dataset"] = result
            return result

        check("replay_verified_existing_records_above_14_gib", build)
        settings = Settings(memory_mb=256, threads=2)
        report["settings"] = dict(
            memory_mb=settings.memory_mb,
            threads=settings.threads,
            max_loaded_rows=settings.max_loaded_rows,
        )
        case = Case(directory / "replayed.timeline", settings=settings)

        def ingest():
            case.import_csv(target)
            assert case.info["sha256"] == report["dataset"]["sha256"]
            assert case.info["rows"] == REPEATS * spec["rows"]
            return dict(rows=case.info["rows"], sha256=case.info["sha256"])

        check("import_all_records_under_256_mib_duckdb_limit", ingest)

        def samples():
            first = case.page(View(), offset=0)[0]
            last = case.page(View(), offset=case.info["rows"] - 1)[0]
            assert list(first[1:]) == spec["samples"]["1"]
            assert list(last[1:]) == spec["samples"][str(spec["rows"])]
            assert last[0] == REPEATS * spec["rows"]
            return dict(first_row=first[0], last_row=last[0], source_precision_and_unicode=True)

        check("first_and_deep_last_source_records", samples)

        def filters():
            expected = REPEATS * spec["reference"]["user042"]
            view = View(filters=[Filter(3, "eq", "user042")])
            assert case.count(view) == expected
            assert len(case.page(view)) <= settings.page_size
            return dict(matches=expected, loaded_page_limit=settings.page_size)

        check("exact_filter_over_all_replayed_records", filters)

        def groups():
            rows = case.page(View(groups=[1]))
            expected = {
                item[0]: item[1] * REPEATS for item in spec["groups"][0]["levels"][0]["expected"]
            }
            assert {row[0]: row[1] for row in rows} == expected
            return dict(groups=len(rows), source_rows=sum(row[1] for row in rows))

        check("group_counts_over_all_replayed_records", groups)

        def reopen():
            nonlocal case
            case.close()
            case = Case(directory / "replayed.timeline", settings=settings)
            assert case.count(View()) == REPEATS * spec["rows"]
            return dict(rows=case.count(View()))

        check("close_and_reopen_persisted_analysis", reopen)
        report["status"] = "passed"
    except BaseException as error:
        report.update(status="failed", error=f"{type(error).__name__}: {error}")
        raise
    finally:
        try:
            if case is not None:
                case.close()
        except Exception as error:
            report.update(status="failed", close_error=f"{type(error).__name__}: {error}")
            raise
        finally:
            flush()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    qualify(args.directory, args.report, args.archive)


if __name__ == "__main__":
    main()
