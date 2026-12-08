"""Reproducible coverage and independently verified export benchmark."""

import csv
import hashlib
import json
import tempfile
import time
from pathlib import Path

from fireblade.core.coverage import audit
from fireblade.core.engine import Case
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.workspace_reader import WorkspaceReader

HEADERS = ["Timestamp", "User", "Description", "Empty"]
DATES = ["2026-11-02T12:00:00Z", "2026-11-02T12:00:00", "invalid", ""]


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def benchmark(root, rows_per_source=60000):
    if not __debug__:
        raise RuntimeError("Qualification requires assertions enabled (do not use Python -O).")
    if rows_per_source < 20 or rows_per_source % 20:
        raise ValueError("Rows per source must be a positive multiple of 20")
    evidence = root / "evidence"
    evidence.mkdir()
    docs, files, hashes = [], [], {}
    for number in range(2):
        source = evidence / f"events-{number}.csv"
        with source.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(HEADERS)
            for n in range(rows_per_source):
                writer.writerow(
                    [
                        DATES[n % 4],
                        "watch" if n % 10 == 0 else "ordinary",
                        f"Event {n} · quoted, multiline\nvalue",
                        "",
                    ]
                )
        hashes[str(source)] = digest(source)
        case = Case(root / f"analysis-{number}.timeline")
        try:
            case.import_csv(source)
            assert case.info["sha256"] == hashes[str(source)], "Import receipt hash differs"
            doc = AnalysisSnapshot(str(case.path), case.info, View(search="watch"), b"")
            docs.append(doc)
        finally:
            case.close()
        files.append(
            dict(
                path=str(source),
                size=doc.source_info["size"],
                sha256=hashes[str(source)],
                status="complete",
                tools=["native"],
                runs=[
                    dict(
                        tool="native",
                        status="complete",
                        outputs=[dict(csv=str(source), analysis=doc.path)],
                    )
                ],
            )
        )
    inventory = dict(
        source=str(evidence),
        output=str(root / "collection"),
        status="complete",
        files=files,
        documents=[dict(path=d.path) for d in docs],
    )
    started = time.monotonic()
    report = audit(WorkspaceReader(docs), collections=[inventory], verify_hashes=True)
    audit_seconds = time.monotonic() - started
    assert report["counts"]["error"] == 0, "Coverage reported errors"
    sources = report["sources"]
    assert len(sources) == 2, "Coverage must report both independent sources"
    assert {s["path"] for s in sources} == {d.path for d in docs}, (
        "Coverage source identity differs"
    )
    selected = rows_per_source // 10
    for source in sources:
        assert (
            source["read"],
            source["selected"],
            source["dated"],
            source["undated"],
            source["naive"],
        ) == (
            rows_per_source,
            selected,
            rows_per_source // 2,
            rows_per_source // 2,
            rows_per_source // 4,
        ), "Coverage counts differ from the synthetic fixture"
        assert source["empty_columns"] == ["Empty"], "Expected exactly one empty column"
    case = Case(docs[0].path)
    target = root / "export.csv"
    try:
        started = time.monotonic()
        receipt = case.export(target, docs[0].view)
        export_seconds = time.monotonic() - started
    finally:
        case.close()
    assert receipt["verified_rows"] == receipt["written"] == receipt["expected"] == selected, (
        "Export receipt count differs"
    )
    observed = 0
    with target.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        assert next(reader, None) == HEADERS, "Export header differs"
        for n in range(0, rows_per_source, 10):
            assert next(reader, None) == [
                DATES[n % 4],
                "watch",
                f"Event {n} · quoted, multiline\nvalue",
                "",
            ], f"Missing or incorrect exported record {n}"
            observed += 1
        assert next(reader, None) is None, "Unexpected extra exported records"
    exported_hash = digest(target)
    assert observed == selected and exported_hash == receipt["sha256"], (
        "Independent export verification differs"
    )
    assert all(digest(path) == value for path, value in hashes.items()), "Source bytes changed"
    return dict(
        status="passed",
        rows=2 * rows_per_source,
        analyses=2,
        audit_seconds=round(audit_seconds, 2),
        verified_export_rows=observed,
        export_sha256=exported_hash,
        export_seconds=round(export_seconds, 2),
        errors=report["counts"]["error"],
        warnings=report["counts"]["warning"],
    )


def main():
    if not __debug__:
        raise SystemExit("Qualification requires assertions enabled (do not use Python -O).")
    try:
        with tempfile.TemporaryDirectory(prefix="fireblade-coverage-benchmark-") as folder:
            print(json.dumps(benchmark(Path(folder))))
    except Exception as error:
        print(json.dumps(dict(status="failed", error=str(error))))
        raise


if __name__ == "__main__":
    main()
