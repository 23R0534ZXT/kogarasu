"""Measure a real folder import and layout changes through the Host service.

Run with a local, authorised evidence folder and a *new* work directory:
    python -m scripts.benchmarks.benchmark_collection --source /evidence/windows \
        --directory /fast-storage/windows-bench --tools /readers --cycles 2 \
        --minimum-source-files 50000 --minimum-source-bytes 100000000000 --deep-pages

The source is never modified. Case databases and the JSON report remain in the
work directory; disk preflight and all readers are the same ones as in Host.
This is opt-in, not a huge fixture in the unit-test suite.
"""

import argparse
import hashlib
import json
import math
import os
import platform
import shutil
import stat
import statistics
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

import psutil

from fireblade.core.collection_organization import source_groups
from fireblade.core.engine import Case
from fireblade.web.service import Library

MODES = ("files", "artifacts", "combined")
UNFINISHED = {"pending", "running", "cancelled", ""}
REPORT_NAME = "benchmark.json"


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def inventory(folder):
    """Independent walk of regular source files (not generated archive members)."""
    result = {}

    def walk_error(error):
        raise error

    for root, _directories, files in os.walk(folder, onerror=walk_error):
        for name in files:
            path = Path(root) / name
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                result[str(path)] = (info.st_size, info.st_mtime_ns)
    return result


def fingerprints(paths):
    """Optional independent full-content checks, kept outside the import duration."""
    result = {}
    for path in paths:
        with open(path, "rb") as stream:
            result[path] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def allocated_bytes(paths):
    """Filesystem allocation estimate, unavailable on some platforms (e.g. Windows)."""
    total = 0
    for path in paths:
        info = Path(path).stat(follow_symlinks=False)
        blocks = getattr(info, "st_blocks", None)
        if blocks is None:
            return None
        total += int(blocks) * 512
    return total


def corpus_digest(folder, hashes):
    """A path-relative identity lets comparisons confirm the exact same input."""
    digest = hashlib.sha256()
    for path in sorted(hashes):
        item = [Path(path).relative_to(folder).as_posix(), hashes[path]]
        digest.update(json.dumps(item, ensure_ascii=True, separators=(",", ":")).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def verify_manifest(path, folder, snapshot, hashes):
    """Match a publisher/user manifest to the complete mounted source, not a sample."""
    if path.stat().st_size > 256 * 1024**2:
        raise ValueError("The input manifest exceeds the 256 MiB benchmark metadata limit")
    payload = path.read_bytes()
    entries = json.loads(payload)
    if isinstance(entries, dict):
        entries = entries.get("file_manifest")
    if not isinstance(entries, list):
        raise ValueError(
            "Use a list of {path, bytes, sha256} or an object containing file_manifest"
        )
    expected = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Invalid manifest record")
        name, size, digest = entry.get("path"), entry.get("bytes"), entry.get("sha256")
        if not isinstance(name, str) or not isinstance(digest, str) or type(size) is not int:
            raise ValueError("Manifest paths, sizes and SHA-256 fingerprints are required")
        relative = PurePosixPath(name)
        if (
            not relative.parts
            or relative.is_absolute()
            or ".." in relative.parts
            or "\\" in name
            or relative.as_posix() != name
            or name in expected
            or size < 0
            or len(digest) != 64
            or any(c not in "0123456789abcdefABCDEF" for c in digest)
        ):
            raise ValueError("Manifest has an invalid or duplicate relative path, size or SHA-256")
        expected[name] = (size, digest.lower())
    observed = {
        Path(name).relative_to(folder).as_posix(): (snapshot[name][0], hashes[name])
        for name in snapshot
    }
    require(expected == observed, "The mounted source does not match its expected file manifest")
    return hashlib.sha256(payload).hexdigest()


class Meter:
    """Sample current process + external readers, not just DuckDB's memory limit."""

    def __init__(self, directory, result):
        self.directory = directory
        self.result = result
        self.process = psutil.Process()
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.current = None
        self.peak = 0
        self.min_free = min(result["initial_free_bytes"], shutil.disk_usage(directory).free)
        self.thread = threading.Thread(target=self._monitor, daemon=True)

    def __enter__(self):
        self._sample()
        self.thread.start()
        return self

    def __exit__(self, *_error):
        self.stop.set()
        self.thread.join()
        self._sample()
        self.result["peak_process_tree_rss_bytes"] = self.peak
        self.result["minimum_free_bytes"] = self.min_free

    def _sample(self):
        processes = [self.process, *self.process.children(recursive=True)]
        rss = 0
        for process in processes:
            try:
                rss += process.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        free = shutil.disk_usage(self.directory).free
        with self.lock:
            self.peak = max(self.peak, rss)
            self.min_free = min(self.min_free, free)
            if self.current is not None:
                self.current["peak_process_tree_rss_bytes"] = max(
                    self.current["peak_process_tree_rss_bytes"], rss
                )
                self.current["minimum_free_bytes"] = min(self.current["minimum_free_bytes"], free)

    def _monitor(self):
        while not self.stop.wait(0.1):
            self._sample()

    def measure(self, name, fn, **fields):
        operation = dict(
            operation=name,
            peak_process_tree_rss_bytes=0,
            minimum_free_bytes=shutil.disk_usage(self.directory).free,
            **fields,
        )
        with self.lock:
            self.current = operation
        self._sample()
        t0 = time.perf_counter()
        cpu0 = time.process_time()
        try:
            result = fn()
            operation["ok"] = True
            return result
        finally:
            operation.setdefault("ok", False)
            operation["seconds"] = round(time.perf_counter() - t0, 6)
            operation["process_cpu_seconds"] = round(time.process_time() - cpu0, 6)
            self._sample()
            with self.lock:
                self.current = None
            self.result["operations"].append(operation)


def read_receipt(collection):
    return json.loads((collection / "collection.json").read_text(encoding="utf-8"))


def row_count(document):
    return int(document["source"]["rows"])


def references(document, collection):
    """Support both ordinary merged metadata and compact union manifests."""
    source = document["source"]
    refs = source.get("row_sources")
    if refs is None and source.get("storage_format") == "sparse-union-v1":
        manifest = Path(source["path"]).resolve()
        require(manifest.is_relative_to(collection.resolve()), "Union manifest escaped the case")
        refs = json.loads(manifest.read_text(encoding="utf-8"))["sources"]
    return (
        refs
        if refs is not None
        else [{"path": document["path"], "first_row": 1, "rows": row_count(document)}]
    )


def select_grids(documents, maximum):
    """Sample the largest and evenly spread grids, deterministically; 0 means all."""
    if not maximum or len(documents) <= maximum:
        return documents
    largest = max(documents, key=row_count)
    selected = {largest["path"]}
    if maximum > 1:
        for number in range(maximum):
            selected.add(documents[round(number * (len(documents) - 1) / (maximum - 1))]["path"])
            if len(selected) == maximum:
                break
    return [doc for doc in documents if doc["path"] in selected]


def canonical_keys(headers):
    """Keep independent occurrence numbers for duplicate source headings."""
    occurrences = Counter()
    for header in headers:
        key = (header, occurrences[header])
        occurrences[header] += 1
        yield key


def verify_stored_ids(case, count):
    # Do not use a UI count cached from import metadata as the oracle.
    actual, unique, first, last = case.db.execute(
        "SELECT count(*), count(DISTINCT __row_id), min(__row_id), max(__row_id) FROM events"
    ).fetchone()
    require(
        actual == unique == count and (not count or (first == 1 and last == count)),
        "Stored rows/identifiers differ from the source receipt",
    )


def sample_oracle(raw, sample_grids):
    """The persisted per-file records are the oracle for reorganised grids."""
    sampled = {}
    for document in select_grids(raw, sample_grids):
        count = row_count(document)
        if not count:
            continue
        ids = sorted({1, (count + 1) // 2, count})
        with_case = Case(document["path"], read_only=True)
        try:
            verify_stored_ids(with_case, count)
            found = with_case.rows_by_ids(ids)
            width = len(document["source"]["headers"])
            require(set(found) == set(ids), "Sampled source records are missing")
            sampled[document["path"]] = {row: tuple(found[row][1 : width + 1]) for row in ids}
        finally:
            with_case.close()
    return sampled


def verify_layout(receipt, collection, raw, sampled, mode, *, verify_values):
    """Check row references are a partition of *all* original source grids."""
    documents = receipt["documents"]
    originals = {doc["path"]: doc for doc in raw}
    if mode == "files":
        require(len(documents) == len(raw), "Per-file layout is missing source grids")
    elif mode == "artifacts":
        families = source_groups(dict(receipt, organization="artifacts"), raw)
        require(len(documents) == len(families), "Expected exactly one grid per artifact family")
    else:
        require(len(documents) == 1, "Expected one combined grid")
    require(not receipt.get("organization_failures"), "Organization fell back to source grids")

    seen = set()
    checked = 0
    for document in documents:
        refs = references(document, collection)
        first = 1
        for ref in refs:
            path = ref["path"]
            require(path in originals, "Merged grid references an unknown source")
            require(path not in seen, "A source grid is duplicated in the new layout")
            require(int(ref["first_row"]) == first, "Non-contiguous merged row identifiers")
            require(int(ref["rows"]) == row_count(originals[path]), "A source grid lost rows")
            seen.add(path)
            first += int(ref["rows"])
        require(first - 1 == row_count(document), "Merged grid has a wrong number of rows")
        if not verify_values:
            continue
        selected = [ref for ref in refs if ref["path"] in sampled]
        if not selected:
            continue
        if mode == "files" or document["path"] in originals:
            positions = {
                key: i for i, key in enumerate(canonical_keys(document["source"]["headers"]))
            }
            prefix = 0
        else:
            keys = {}
            for ref in refs:
                for key in canonical_keys(originals[ref["path"]]["source"]["headers"]):
                    keys.setdefault(key, len(keys))
            positions = keys
            prefix = len(document["source"]["headers"]) - len(keys)
            require(prefix >= 3, "Merged grid lost source columns or provenance")
        case = Case(document["path"], read_only=True)
        try:
            verify_stored_ids(case, row_count(document))
            for ref in selected:
                keys = list(canonical_keys(originals[ref["path"]]["source"]["headers"]))
                projection = [1 + prefix + positions[key] for key in keys]
                expected = sampled[ref["path"]]
                delta = int(ref["first_row"]) - 1
                actual = case.rows_by_ids([row + delta for row in expected])
                for row, values in expected.items():
                    found = actual.get(row + delta)
                    require(found is not None, "Merged record is missing")
                    require(
                        tuple(found[index] for index in projection) == values,
                        "Merged record differs from its original source fields",
                    )
                    checked += 1
        finally:
            case.close()
    require(seen == set(originals), "The layout omits source grids")
    return checked


def measure_grids(library, identifier, docs, mode, cycle, meter, args):
    fields = dict(layout=mode, cycle=cycle)
    live = meter.measure("case_catalogue", lambda: library.case(identifier), **fields)
    analyses = {item["recorded_path"]: item for item in live["analyses"]}
    require(set(analyses) == {doc["path"] for doc in docs}, "Published case differs from receipt")
    selected = select_grids(docs, args.sample_grids)
    all_rows = 0
    for round_name in ("first", "repeat"):
        for document in selected:
            item = analyses[document["path"]]
            require(item["found"], "A published analysis is missing")
            count = row_count(document)
            index = item["index"]
            groups = [0] if mode == "combined" else []
            query = dict(
                limit=args.page_size,
                groups=groups,
                recorded_path=item["recorded_path"],
                include_display=True,
            )
            page = meter.measure(
                "grid_page",
                lambda index=index, query=query: library.rows(identifier, index, **query),
                round=round_name,
                grid=index,
                rows=count,
                **fields,
            )
            require(page["total"] == count, "Grid page reports a wrong total")
            require(len(page["rows"]) <= args.page_size, "Grid returned an unbounded page")
            require(not count or bool(page["rows"]), "Nonempty grid has no first page")
            path = []
            if mode == "combined" and count:
                require(page["grouped"], "Combined grid is not grouped")
                path = [page["rows"][0][0]]
                leaf = meter.measure(
                    "group_expansion",
                    lambda index=index, path=path, query=query: library.rows(
                        identifier, index, path=path, **query
                    ),
                    round=round_name,
                    grid=index,
                    rows=count,
                    **fields,
                )
                require(leaf["total"] == count and leaf["rows"], "Combined family has no records")
                page = leaf
            if args.deep_pages and round_name == "first" and page["page_total"] > args.page_size:
                offset = max(0, int(page["page_total"]) - args.page_size)
                deep = meter.measure(
                    "grid_last_page",
                    lambda index=index, path=path, offset=offset, query=query: library.rows(
                        identifier, index, path=path, offset=offset, **query
                    ),
                    grid=index,
                    rows=count,
                    **fields,
                )
                require(
                    deep["total"] == count and 0 < len(deep["rows"]) <= args.page_size,
                    "The final grid page is missing or unbounded",
                )
            if round_name == "first":
                all_rows += count
    return {"sampled_grids": len(selected), "sampled_rows": all_rows}


def progress_logger():
    last = [0.0]

    def report(message, **_fields):
        now = time.monotonic()
        if now - last[0] >= 5:
            print(message, flush=True)
            last[0] = now

    return report


def summarize(operations):
    grouped = defaultdict(list)
    for step in operations:
        key = " / ".join(str(step.get(k, "")) for k in ("operation", "layout", "round")).rstrip(
            " /"
        )
        grouped[key].append(step["seconds"])
    return {
        key: {
            "count": len(values),
            "median_s": round(statistics.median(values), 6),
            "p95_s": sorted(values)[math.ceil(len(values) * 0.95) - 1],
            "max_s": max(values),
        }
        for key, values in sorted(grouped.items())
    }


def run(args):
    source = args.source.resolve()
    directory = args.directory.resolve()
    if not source.is_dir() or source.is_relative_to(directory) or directory.is_relative_to(source):
        raise ValueError("Choose an existing source folder and a separate, new work directory")
    directory.mkdir(parents=True, exist_ok=False)
    result = dict(
        status="failed",
        source=str(source),
        platform=platform.platform(),
        python=platform.python_version(),
        logical_cpus=psutil.cpu_count(),
        machine_ram_bytes=psutil.virtual_memory().total,
        initial_free_bytes=shutil.disk_usage(directory).free,
        initial_layout=args.layout,
        cycles=0 if args.import_only else args.cycles,
        operations=[],
        layouts=[],
        caveat="Host service (same parser and engine as Desktop), no browser or upload. "
        "Process-tree RSS may double-count shared pages; sampled every 100 ms. "
        "First queries are cold handles, not a flushed operating-system cache. "
        "Repeated requests can reopen evicted handles. Disk free space is volume-wide. "
        "Layout value checks compare bounded samples to the original per-file databases.",
    )
    library = None
    try:
        with Meter(directory, result) as meter:
            before = meter.measure("source_inventory", lambda: inventory(source))
            result.update(
                source_files=len(before),
                source_bytes=sum(size for size, _ in before.values()),
                source_allocated_bytes=allocated_bytes(before),
            )
            require(before, "The source folder has no regular files")
            require(
                len(before) >= args.minimum_source_files,
                f"The source has {len(before)} regular files; this campaign "
                f"requires at least {args.minimum_source_files} regular files",
            )
            require(
                result["source_bytes"] >= args.minimum_source_bytes,
                f"The source has only {result['source_bytes']} logical bytes; "
                f"this campaign requires at least {args.minimum_source_bytes}",
            )
            hashes = (
                meter.measure("source_sha256_before", lambda: fingerprints(before))
                if args.verify_source_hashes or args.expected_manifest is not None
                else None
            )
            if hashes is not None:
                result["source_corpus_sha256"] = corpus_digest(source, hashes)
            if args.expected_manifest is not None:
                result["source_manifest_sha256"] = meter.measure(
                    "source_manifest_verification",
                    lambda: verify_manifest(args.expected_manifest, source, before, hashes),
                )
                result["source_manifest_verified"] = True
            library = Library(directory / "cases", tools_root=args.tools)
            identifier = library.create_case("Collection benchmark", "", "windows")["id"]
            if args.memory_mb is not None or args.query_threads is not None:
                library.set_preferences(
                    {
                        "resource_memory_mb": args.memory_mb or 0,
                        "query_threads": args.query_threads or 0,
                    }
                )
            settings = library._import_settings(args.threads)
            result.update(
                memory_mb=settings.memory_mb,
                parsing_threads=settings.effective_threads,
                query_threads=library._settings().effective_threads,
                import_capacity=library.import_capacity(),
            )
            result["preflight"] = library.import_space(identifier, "folder", str(source))
            imported = meter.measure(
                "import",
                lambda: library.import_source(
                    identifier,
                    source,
                    organization=args.layout,
                    parsing_threads=args.threads,
                    progress=progress_logger(),
                ),
                layout=args.layout,
            )
            result["import"] = {
                key: imported.get(key)
                for key in (
                    "status",
                    "files",
                    "analyses",
                    "rows",
                    "failed_files",
                    "warning_files",
                    "incomplete_members",
                )
                if key in imported
            }
            require(
                imported["status"] in ("complete", "complete_with_warnings"),
                "Import did not finish",
            )
            collection = Path(imported["collection"])
            receipt = read_receipt(collection)
            entries = receipt.get("files") or []
            accounted = {entry.get("path") for entry in entries}
            require(set(before).issubset(accounted), "Source inventory omitted regular files")
            dispositions = Counter(str(entry.get("status") or "") for entry in entries)
            result["file_dispositions"] = dict(dispositions)
            result["reader_dispositions"] = dict(
                Counter(
                    f"{reader.get('tool', '')} / {reader.get('status', '')}"
                    for entry in entries
                    for reader in entry.get("runs") or []
                )
            )
            require(not UNFINISHED.intersection(dispositions), "Import has non-terminal entries")
            if args.fail_on_reader_errors:
                require(
                    not any(
                        entry.get("status") == "error"
                        or any(
                            reader.get("status") == "error" for reader in entry.get("runs") or []
                        )
                        for entry in entries
                    ),
                    "The source contains failed reader results",
                )
            raw = receipt.get("raw_documents") or receipt["documents"]
            result.update(raw_grids=len(raw), rows=sum(row_count(doc) for doc in raw))
            require(result["rows"] > 0, "The collection yielded no records")
            library.close_case(identifier)
            sampled = meter.measure(
                "source_row_oracle", lambda: sample_oracle(raw, args.sample_grids)
            )
            validated = set()

            def inspect(mode, cycle):
                current = read_receipt(collection)
                require(current["organization"] == mode, "Requested layout was not published")
                docs = current["documents"]
                stats = measure_grids(library, identifier, docs, mode, cycle, meter, args)
                library.close_case(identifier)
                # Full reference validation every time, sample value checks once per layout.
                checks = meter.measure(
                    "layout_validation",
                    lambda: verify_layout(
                        current, collection, raw, sampled, mode, verify_values=mode not in validated
                    ),
                    layout=mode,
                    cycle=cycle,
                )
                validated.add(mode)
                result["layouts"].append(
                    dict(
                        layout=mode,
                        cycle=cycle,
                        grids=len(docs),
                        rows=sum(row_count(doc) for doc in docs),
                        verified_records=checks,
                        **stats,
                    )
                )

            inspect(args.layout, 0)
            rotation = MODES[MODES.index(args.layout) + 1 :] + MODES[: MODES.index(args.layout) + 1]
            for cycle in range(1, result["cycles"] + 1):
                for mode in rotation:
                    changed = meter.measure(
                        "layout_switch",
                        lambda mode=mode: library.reorganize(
                            identifier, mode, progress=progress_logger()
                        ),
                        layout=mode,
                        cycle=cycle,
                    )
                    require(changed["rows"] == result["rows"], "Layout switch lost source rows")
                    inspect(mode, cycle)
            after = meter.measure("source_reinventory", lambda: inventory(source))
            require(before == after, "Source file inventory, sizes or modification times changed")
            if hashes is not None:
                unchanged = meter.measure("source_sha256_after", lambda: fingerprints(after))
                require(hashes == unchanged, "Source file content changed")
                result["source_sha256_verified"] = True
            result["source_unchanged"] = True
            result["status"] = "complete"
    except Exception as error:
        result["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        try:
            if library is not None:
                library.close()
        except Exception as error:
            result.update(status="failed", close_error=f"{type(error).__name__}: {error}")
            raise
        finally:
            result["summary"] = summarize(result["operations"])
            result["final_free_bytes"] = shutil.disk_usage(directory).free
            result["working_directory_file_bytes"] = sum(
                size for size, _mtime in inventory(directory).values()
            )
            with (directory / REPORT_NAME).open("x", encoding="utf-8") as stream:
                json.dump(result, stream, indent=2)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--directory", required=True, type=Path, help="Must not already exist")
    parser.add_argument(
        "--tools", type=Path, help="Reader/tool pack root for native Windows artifacts"
    )
    parser.add_argument("--layout", choices=MODES, default="files")
    parser.add_argument("--threads", type=int)
    parser.add_argument("--query-threads", type=int, help="Query threads (0 is automatic)")
    parser.add_argument("--memory-mb", type=int, help="Host resource budget in MB")
    parser.add_argument("--cycles", type=int, default=2)
    parser.add_argument(
        "--import-only",
        action="store_true",
        help="Measure initial import and verify initial layout without switching",
    )
    parser.add_argument(
        "--minimum-source-bytes",
        type=int,
        default=0,
        help="Reject a source with fewer than this many logical regular-file bytes (e.g. 100000000000)",
    )
    parser.add_argument(
        "--minimum-source-files",
        type=int,
        default=0,
        help="Minimum number of regular files on disk before any archive is expanded",
    )
    parser.add_argument(
        "--expected-manifest",
        type=Path,
        help="Verify every file against an external {path, bytes, sha256} manifest before and after import",
    )
    parser.add_argument("--sample-grids", type=int, default=8, help="0 checks every grid")
    parser.add_argument("--page-size", type=int, default=64)
    parser.add_argument(
        "--deep-pages",
        action="store_true",
        help="Also open the last page of each sampled grid/family",
    )
    parser.add_argument("--fail-on-reader-errors", action="store_true")
    parser.add_argument(
        "--verify-source-hashes",
        action="store_true",
        help="Independently hash every source file before and after (not part of import time)",
    )
    args = parser.parse_args(argv)
    if (
        args.cycles < 1
        or args.minimum_source_files < 0
        or args.minimum_source_bytes < 0
        or args.sample_grids < 0
        or not 1 <= args.page_size <= 1000
    ):
        parser.error(
            "Use at least one switch cycle, nonnegative source limits and sample count, and a page size 1–1000"
        )
    result = run(args)
    print(
        json.dumps(
            {"status": result["status"], "rows": result["rows"], "summary": result["summary"]},
            indent=2,
        )
    )
    return result


if __name__ == "__main__":
    main()
