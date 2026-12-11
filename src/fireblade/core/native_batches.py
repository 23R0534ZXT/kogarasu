"""Conservative directory-mode acceleration for pinned Windows artifact readers.

The analyst's selected directories must be complete, homogeneous subtrees.
Fresh archive extractions can also have flat PF/LNK directories containing
other recorded, independently handled files. The evidence remains in place;
no copy, link, filename or filesystem timestamp is substituted.
Every original output record is routed by the
reader's full source path, preserving its original CSV bytes, and checked
against the reader's reported record counts. Ambiguity, missing records,
diagnostics, or unsupported reader versions fall back to individual reads.
"""

from __future__ import annotations

import csv
import os
import re
import shutil
import stat
import uuid
from collections import Counter, OrderedDict
from dataclasses import dataclass
from pathlib import Path

from fireblade.core.csv_chunks import file_identity
from fireblade.core.errors import OperationCancelled

# These reader versions and their schemas are qualified together. When a pack
# changes, the independent -f path is the compatibility fallback.
QUALIFIED = {
    "EvtxECmd": ("fbf2f66736669689bfb95f735f7eca86d29d9800", ".evtx", "SourceFile"),
    "PECmd": ("6586b8ab2417e4881b3e0166668ed3f1251204e3", ".pf", "SourceFilename"),
    "LECmd": ("b5bbf29e4b58384fe7bd4384cb4851960c31dc83", ".lnk", "SourceFile"),
}
BY_SUFFIX = {value[1]: name for name, value in QUALIFIED.items()}
MIN_FILES = 4
MAX_FILES = 512
# Real Windows Prefetch directories can exceed 512 files while staying well
# within the byte budget. Keep the larger batch specific to the pinned reader.
MAX_FILES_BY_TOOL = {"PECmd": 1024}
MAX_BYTES = 256 * 1024**2
MAX_OUTPUT_BYTES = 1024**3

# Same warning policy as the individual reader, plus native range/count guards.
WARNING = re.compile(
    r"(?i)(?:\bERR\]|\bWRN\]|failed to|error (?:processing|reading|loading)|could not|"
    r"\b[1-9][\d,]* problem\(s\) with pages or records were found and skipped)"
)
# The readers use the machine's number format in their console summaries.
# A separator belongs between thousands groups, never inside an arbitrary count.
_GROUP_SEPARATORS = ",. '\u2019\u00a0\u202f"
_COUNT = rf"([0-9]+|[0-9]{{1,3}}(?:[{re.escape(_GROUP_SEPARATORS)}][0-9]{{3}})+)"
_UNGROUP = str.maketrans("", "", _GROUP_SEPARATORS)
EVTX_COUNTS = re.compile(rf"^Records included: {_COUNT} Errors: {_COUNT} Events dropped: {_COUNT}$")
FILE_COUNTS = re.compile(rf"^Processed {_COUNT} out of {_COUNT} files? in ")


@dataclass(frozen=True)
class BatchPlan:
    directory: Path
    tool: str
    members: tuple
    peers: tuple = ()


@dataclass(frozen=True)
class PreparedRead:
    output: Path
    csvs: tuple[Path, ...]
    rows: dict[str, int]
    command: list[str]
    receipt: dict


def qualified_tools(manifest):
    if not isinstance(manifest, dict) or manifest.get("format") != "fireblade-forensic-toolchain":
        return set()
    return {
        parser["name"]
        for parser in manifest.get("parsers") or ()
        if isinstance(parser, dict)
        and parser.get("name") in QUALIFIED
        and parser.get("commit") == QUALIFIED[parser["name"]][0]
    }


def _members(directory, eligible, tool, check, archive_members=()):
    """Validate the exact subtree. Only pinned PF/LNK readers may pass registered
    nonmatching peers in a flat, freshly extracted archive directory."""
    result = []
    peers = []
    size = 0
    max_files = MAX_FILES_BY_TOOL.get(tool, MAX_FILES)
    if directory.resolve() != directory:
        raise ValueError("Directory links are not eligible for batch reading")

    def error(exc):
        raise exc

    for root, dirs, names in os.walk(directory, followlinks=False, onerror=error):
        check()
        folder = Path(root)
        for name in dirs:
            child = folder / name
            if child.is_symlink() or (hasattr(child, "is_junction") and child.is_junction()):
                raise ValueError("Directory links are not eligible for batch reading")
        for name in names:
            check()
            child = folder / name
            item = eligible.get(child)
            peer = not item or item[0] != tool
            if peer and not (
                tool in ("PECmd", "LECmd")
                and folder == directory
                and not dirs
                and child.suffix.casefold() != QUALIFIED[tool][1]
                and child in archive_members
            ):
                raise ValueError("Directory contains an unselected or different artifact")
            observed = child.lstat()
            if not stat.S_ISREG(observed.st_mode) or child.resolve() != child:
                raise ValueError("Only ordinary, directly selected files are eligible")
            if peer:
                peers.append((child, file_identity(observed)))
            else:
                result.append((child, item[1]))
            size += observed.st_size
            if len(result) + len(peers) > max_files or size > MAX_BYTES:
                raise ValueError("Batch exceeds its file or byte budget")
    return tuple(sorted(result, key=lambda item: item[0])), tuple(sorted(peers))


def plan(pending, roots, tools, check, *, archive_roots=None):
    """Largest complete subtrees first, with bounded source batches."""
    if not tools or not (roots or archive_roots):
        return {}
    archive_roots = archive_roots or {}
    eligible, stats = {}, {}
    for source, entry in pending:
        check()
        tool = BY_SUFFIX.get(source.suffix.casefold())
        if (
            tool not in tools
            or not source.is_absolute()
            or entry.get("sha256")
            or entry.get("generated")
        ):
            continue
        if container := entry.get("container"):
            boundary = next(
                (parent for parent in source.parents if parent in archive_roots),
                None,
            )
            if boundary is None:
                continue
            owner, freshly_extracted = archive_roots[boundary]
            if owner != container or source not in freshly_extracted:
                continue
        else:
            boundary = next((parent for parent in source.parents if parent in roots), None)
        if boundary is None:
            continue
        eligible[source] = (tool, entry)
        size = int(entry.get("size") or 0)
        for parent in source.parents:
            previous = stats.get(parent)
            if previous is None:
                stats[parent] = [tool, 1, size]
            else:
                previous[0] = tool if previous[0] == tool else None
                previous[1] += 1
                previous[2] += size
            if parent == boundary:
                break
    selected = {}
    covered = set()
    for directory in sorted(stats, key=lambda path: (len(path.parts), str(path))):
        check()
        tool, count, size = stats[directory]
        if (
            not tool
            or not MIN_FILES <= count <= MAX_FILES_BY_TOOL.get(tool, MAX_FILES)
            or size > MAX_BYTES
            or any(parent in covered for parent in directory.parents)
        ):
            continue
        try:
            private = archive_roots.get(directory) or next(
                (archive_roots[parent] for parent in directory.parents if parent in archive_roots),
                None,
            )
            members, peers = _members(
                directory, eligible, tool, check, private[1] if private else ()
            )
        except (OSError, ValueError):
            continue
        if len(members) != count:
            continue
        group = BatchPlan(directory, tool, members, peers)
        covered.add(directory)
        for source, _entry in members:
            selected[source] = group
    return selected


class _RecordLines:
    """Retain logical CSV records verbatim, including quoted empties/newlines."""

    def __init__(self, stream):
        self.stream, self.parts = stream, []

    def __iter__(self):
        return self

    def __next__(self):
        line = next(self.stream)
        self.parts.append(line)
        return line

    def take(self):
        raw = "".join(self.parts)
        self.parts.clear()
        return raw


def _split(csv_path, tool, destinations, check):
    """Route raw records using one exact source-path column; limit open handles."""
    counts, runs, parsing_errors, handles = Counter(), {}, set(), OrderedDict()
    absolute_names = {str(source): source for source in destinations if source.is_absolute()}
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        lines = _RecordLines(stream)
        reader = csv.reader(lines, strict=True)
        header = next(reader, [])
        raw_header = lines.take()
        label = QUALIFIED[tool][2]
        if header.count(label) != 1 or not raw_header:
            raise ValueError("Unqualified reader output: missing unique source path column")
        source_col = header.index(label)
        timeline = tool == "PECmd" and "RunTime" in header
        if tool == "PECmd" and not timeline:
            run_columns = [
                i
                for i, name in enumerate(header)
                if name == "LastRun" or name.startswith("PreviousRun")
            ]
            if len(run_columns) != 8 or "ParsingError" not in header:
                raise ValueError("Unqualified Prefetch output schema")
            error_col = header.index("ParsingError")
        if tool == "EvtxECmd" and not {"EventRecordId", "TimeCreated", "Channel"}.issubset(header):
            raise ValueError("Unqualified EVTX output schema")
        if tool == "LECmd" and not {"TargetCreated", "FileSize"}.issubset(header):
            raise ValueError("Unqualified LNK output schema")
        try:
            for index, row in enumerate(reader, 1):
                if index % 128 == 0:
                    check()
                raw = lines.take()
                if len(row) != len(header):
                    raise ValueError("Reader produced a malformed CSV record")
                source_name = row[source_col]
                source = absolute_names.get(source_name)
                if source is None:
                    # Preserve the platform's separator/case equivalence for
                    # alternate spellings without caching untrusted strings.
                    source = Path(source_name)
                    if not source.is_absolute() or source not in destinations:
                        raise ValueError("Reader record refers to a source outside the batch")
                handle = handles.pop(source, None)
                if handle is None:
                    target = destinations[source] / csv_path.name
                    target.parent.mkdir(exist_ok=True)
                    exists = target.exists()
                    handle = target.open("a", encoding="utf-8", newline="")
                    if not exists:
                        handle.write(raw_header)
                handles[source] = handle
                if len(handles) > 32:
                    _old, evicted = handles.popitem(last=False)
                    evicted.close()
                handle.write(raw)
                counts[source] += 1
                if tool == "PECmd" and not timeline:
                    runs[source] = sum(bool(row[col]) for col in run_columns)
                    if row[error_col].strip().casefold() not in ("", "false", "0"):
                        parsing_errors.add(source)
        finally:
            for handle in handles.values():
                handle.close()
    return counts, timeline, runs, parsing_errors, raw_header


def _log_counts(log, group, main_counts, check):
    seen = Counter()
    evtx_counts, file_counts = {}, []
    names = {path for path, _entry in group.members}
    current = None
    with log.open("rb") as stream:
        for index, line in enumerate(stream):
            if index % 128 == 0:
                check()
            try:
                text = line.decode("utf-8").strip()
            except UnicodeDecodeError:
                # Redirected .NET console output on Windows can use the OEM
                # code page (e.g. CP850 0xff for the French grouping space).
                text = line.decode("oem" if os.name == "nt" else "utf-8", "replace").strip()
            if WARNING.search(text):
                raise ValueError("Batch reader reported a diagnostic; use individual receipts")
            if text.startswith("Processing "):
                path = text.removeprefix("Processing ")
                if group.tool == "EvtxECmd":
                    path = path.removesuffix("...")
                # Compare Path objects on Windows (case-insensitive, separator aware).
                if Path(path) in names:
                    current = Path(path)
                    seen[current] += 1
                else:
                    raise ValueError("Reader processed a path outside the batch")
            if match := EVTX_COUNTS.fullmatch(text):
                count, errors, drops = (int(value.translate(_UNGROUP)) for value in match.groups())
                if errors or drops:
                    raise ValueError("EVTX reader reported errors or dropped records")
                if current is None or current in evtx_counts:
                    raise ValueError("Ambiguous EVTX per-file summary")
                evtx_counts[current] = count
            if match := FILE_COUNTS.match(text):
                file_counts.append(
                    tuple(int(value.translate(_UNGROUP)) for value in match.groups())
                )
    if set(seen) != {path for path, _entry in group.members} or any(
        value != 1 for value in seen.values()
    ):
        raise ValueError("Reader processing log does not cover the exact batch")
    if group.tool == "EvtxECmd":
        # The pinned reader's directory loop calls ProcessFile serially (its
        # internal chunk parsing may be parallel). Match each explicit count
        # to its immediately preceding full source path, including zero.
        if any(main_counts.get(path, 0) != count for path, count in evtx_counts.items()) or (
            set(main_counts) - set(evtx_counts)
        ):
            raise ValueError("EVTX summary counts disagree with split records")
    elif file_counts != [(len(main_counts), len(group.members))]:
        raise ValueError("Reader's file summary disagrees with its output")
    return evtx_counts


def prepare(collection, group):
    """Run one validated directory read. No output is published here."""
    from fireblade.core.collection import atomic_json, check_cancel, execute, identify, sha256

    tool = group.tool
    if not collection.pack.available(tool):
        return {}
    folder = collection.output / "results" / ("native-batch-" + uuid.uuid4().hex)
    raw_folder = folder / "raw"
    kept = False
    try:
        # Recheck the directory immediately before the command; all sources
        # must still be regular, directly selected members of this subtree.
        eligible = {path: (tool, entry) for path, entry in group.members}
        peers = {path for path, _stamp in group.peers}
        expected = group.members, group.peers
        if _members(group.directory, eligible, tool, check_cancel, peers) != expected:
            raise ValueError("Directory membership changed before the batch")
        size = 0
        fingerprints = {}
        for source, entry in group.members:
            check_cancel()
            if identify(source) != [tool]:
                raise ValueError("A source's reader identity is ambiguous")
            before = source.stat()
            size += before.st_size
            if size > MAX_BYTES:
                raise ValueError("The directory exceeded the batch size budget")
            digest = sha256(source)
            entry["sha256"] = digest
            fingerprints[source] = digest
            if file_identity(before) != file_identity(source.stat()):
                raise ValueError("A source changed while calculating its batch fingerprint")
        collection.progress(f"{tool}: reading {len(group.members)} files in one directory")
        raw_folder.mkdir(parents=True)
        command = collection.pack.arguments(tool, group.directory, raw_folder)
        # ToolPack arguments use the fixed single-file flag; don't replace
        # source strings or modify any other parser option.
        command[command.index("-f")] = "-d"
        if tool in ("EvtxECmd", "PECmd"):
            # EvtxECmd defaults to dedupe in directory mode, unlike its
            # single-file mode. Kogarasu owns its richer de-duplication rule.
            command += ["--dedupe", "false"]
        log = folder / "parser.log"
        execute(command, str(Path(collection.pack.root) / tool), log)
        check_cancel()
        if _members(group.directory, eligible, tool, check_cancel, peers) != expected:
            raise ValueError("Directory membership changed during the batch")
        reports = sorted(raw_folder.rglob("*.csv"))
        if not reports or sum(path.stat().st_size for path in reports) > MAX_OUTPUT_BYTES:
            raise ValueError("Batch output is absent or exceeds the bounded split budget")
        if len(reports) > (2 if tool == "PECmd" else 1):
            raise ValueError("Unexpected number of reader output files")
        destinations = {
            source: folder / str(number) for number, (source, _entry) in enumerate(group.members)
        }
        counts_by_file = {}
        headers_by_file = {}
        main_counts, timeline_counts, expected_runs, parsing_errors = (
            Counter(),
            Counter(),
            {},
            set(),
        )
        main_seen = timeline_seen = False
        raw_receipts = []
        csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024**2))
        for report in reports:
            check_cancel()
            counts, timeline, runs, errors, raw_header = _split(
                report, tool, destinations, check_cancel
            )
            if report.name in counts_by_file:
                raise ValueError("Ambiguous output filename")
            counts_by_file[report.name] = counts
            headers_by_file[report.name] = raw_header
            if timeline:
                if timeline_seen:
                    raise ValueError("Multiple Prefetch timeline outputs")
                timeline_seen = True
                timeline_counts = counts
            else:
                if main_seen:
                    raise ValueError("Multiple primary reader outputs")
                main_seen = True
                main_counts = counts
                expected_runs = runs
                parsing_errors = errors
            raw_receipts.append(
                {"file": report.name, "sha256": sha256(report), "rows": sum(counts.values())}
            )
        evtx_counts = _log_counts(log, group, main_counts, check_cancel)
        # The pinned EVTX reader writes its CSV header before opening the
        # input. An explicit per-file zero-record/zero-error/zero-drop receipt
        # is equivalent to its single-file header-only CSV. No record-count
        # summary at all is NOT proof of emptiness and still falls back.
        accepted = set(evtx_counts if tool == "EvtxECmd" else main_counts)
        if tool in ("PECmd", "LECmd"):
            accepted = {source for source in accepted if main_counts[source] == 1}
        if tool == "PECmd":
            accepted = {
                source
                for source in accepted
                if source not in parsing_errors and timeline_counts[source] == expected_runs[source]
            }
        if not accepted:
            raise ValueError("No individually verified nonempty output in the batch")
        manifest = folder / "batch.json"
        receipt = {
            "tool": tool,
            "directory": str(group.directory),
            "command": command,
            "log": str(log),
            "outputs": raw_receipts,
            "sources": [],
        }
        prepared = {}
        for source, _entry in group.members:
            checks = {}
            paths = []
            if source in accepted:
                for filename, counts in sorted(counts_by_file.items()):
                    count = counts[source]
                    explicit_empty = tool == "EvtxECmd" and evtx_counts[source] == 0
                    if count or explicit_empty:
                        path = destinations[source] / filename
                        if explicit_empty:
                            path.parent.mkdir(exist_ok=True)
                            with path.open("x", encoding="utf-8", newline="") as stream:
                                stream.write(headers_by_file[filename])
                        checks[str(path)] = count
                        paths.append(path)
                prepared[source] = PreparedRead(
                    destinations[source],
                    tuple(paths),
                    checks,
                    command,
                    {"manifest": str(manifest), "log": str(log), "sha256": fingerprints[source]},
                )
            else:
                shutil.rmtree(destinations[source], ignore_errors=True)
            receipt["sources"].append(
                {
                    "path": str(source),
                    "sha256": fingerprints[source],
                    "outputs": checks,
                    "fallback": source not in accepted,
                }
            )
        atomic_json(manifest, receipt)
        # The split CSVs preserve the original records exactly, while this
        # manifest records the unsplit output's hash and count.
        shutil.rmtree(raw_folder)
        kept = True
        collection.event(
            "reader.batch",
            tool=tool,
            directory=str(group.directory),
            files=len(group.members),
            accepted=len(prepared),
        )
        return prepared
    except OperationCancelled:
        raise
    except (OSError, ValueError, RuntimeError, csv.Error) as exc:
        collection.event(
            "reader.batch_fallback",
            tool=tool,
            directory=str(group.directory),
            reason=str(exc)[:400],
        )
        return {}
    finally:
        if not kept:
            shutil.rmtree(folder, ignore_errors=True)
