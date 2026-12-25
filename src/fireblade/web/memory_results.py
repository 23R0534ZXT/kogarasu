"""Validate worker outputs and publish their grids through the native case session."""

import csv
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

from fireblade.core.case_package import safe_member
from fireblade.core.collection import atomic_json
from fireblade.core.csv_chunks import file_identity
from fireblade.core.engine import Case
from fireblade.web.service import _case_operation

GRID_STATUSES = {"complete", "empty", "partial"}
RESULT_STATUSES = GRID_STATUSES | {"error", "timeout"}
TIMELINE = "volatility3.plugins.timeliner.Timeliner"


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Invalid memory output SHA-256.")
    return value


def _text(value, label, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\0" in value:
        raise ValueError(f"Invalid memory {label}.")
    return value


def _basename(name):
    if len(safe_member(name).split("/")) != 1 or len(name.encode("utf-8")) > 240:
        raise ValueError("Memory outputs must have portable file names without a directory.")
    return name


def _manifest(raw_manifest, attempt):
    if not isinstance(raw_manifest, dict) or type(raw_manifest.get("version")) is not int:
        raise ValueError("Invalid memory manifest.")
    entries, extractions = raw_manifest.get("results"), raw_manifest.get("files", [])
    if (
        raw_manifest["version"] != 1
        or not isinstance(entries, list)
        or not isinstance(extractions, list)
    ):
        raise ValueError("Invalid memory manifest version or records.")
    results, files, plugin_ids, names = [], [], set(), set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Invalid memory result.")
        plugin_id = _text(entry.get("plugin_id"), "plugin identifier", 240)
        status = entry.get("status")
        count = entry.get("row_count", 0)
        if (
            plugin_id in plugin_ids
            or not isinstance(status, str)
            or status not in RESULT_STATUSES
            or type(count) is not int
            or count < 0
            or (status not in {"complete", "partial"} and count != 0)
            or (status == "partial" and plugin_id not in {TIMELINE, TIMELINE + "Graph"})
        ):
            raise ValueError("Invalid or duplicated memory plugin result.")
        plugin_ids.add(plugin_id)
        name, digest = entry.get("file"), entry.get("sha256")
        if name is not None:
            name, digest = _basename(name), _digest(digest)
            if status not in GRID_STATUSES or not name.endswith(".csv") or name.casefold() in names:
                raise ValueError("Invalid memory grid output.")
            names.add(name.casefold())
        elif status in {"complete", "partial"} or digest is not None:
            raise ValueError("A published memory grid must identify its CSV and digest.")
        fields = entry.get("fields")
        if fields is not None and (
            not isinstance(fields, list)
            or not fields
            or any(not isinstance(field, str) or "\0" in field for field in fields)
        ):
            raise ValueError("Invalid memory result fields.")
        error = entry.get("error")
        if error is not None and not isinstance(error, str):
            raise ValueError("Invalid memory result diagnostic.")
        if status == "partial":
            _text(error, "timeline diagnostic", 100_000)
        result = {
            "plugin_id": plugin_id,
            "title": _text(entry.get("title"), "plugin title", 400),
            "status": status,
            "file": name,
            "sha256": digest,
            "row_count": count,
            "error": error,
            "attempt": attempt,
        }
        if fields is not None:
            result["fields"] = fields
        results.append(result)
    for entry in extractions:
        if not isinstance(entry, dict):
            raise ValueError("Invalid memory extraction.")
        name = _basename(entry.get("file"))
        plugin_id = _text(entry.get("plugin_id"), "plugin identifier", 240)
        size = entry.get("size")
        if (
            plugin_id not in plugin_ids
            or name.casefold() in names
            or type(size) is not int
            or size < 0
        ):
            raise ValueError("Invalid or duplicated memory extraction.")
        names.add(name.casefold())
        files.append(
            {
                "file": name,
                "sha256": _digest(entry.get("sha256")),
                "size": size,
                "title": _text(entry.get("title"), "file title", 400),
                "plugin_id": plugin_id,
                "attempt": attempt,
            }
        )
    return results, files


def _copy_verified(stage, entry, target):
    """Use a host-owned copy and reject symlinks, special files and changing bytes."""
    source = stage / entry["file"]
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    digest = hashlib.sha256()
    expected_size = entry.get("size")
    try:
        if source.is_symlink():
            raise ValueError("A memory output is a link.")
        with os.fdopen(os.open(source, flags), "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ValueError("A memory output must be a regular file owned by the run.")
            if expected_size is not None and before.st_size != expected_size:
                raise ValueError("A memory output size does not match the manifest.")
            with target.open("xb") as output:
                while block := stream.read(1024 * 1024):
                    digest.update(block)
                    output.write(block)
                output.flush()
                os.fsync(output.fileno())
            after = os.fstat(stream.fileno())
    except OSError as exc:
        raise ValueError(f"Memory output cannot be verified: {entry['file']}.") from exc
    if digest.hexdigest() != entry["sha256"] or file_identity(before) != file_identity(after):
        raise ValueError("A memory output SHA-256 or identity does not match the manifest.")


def _key(*parts):
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def owned_receipt(folder, run, collection, attempt):
    if collection.parent != folder / "collections" or collection.resolve() != collection:
        raise FileNotFoundError("The output is outside its published memory collection.")
    report_path = collection / "collection.json"
    if report_path.is_symlink() or not report_path.is_file():
        raise FileNotFoundError("The extraction receipt is unavailable.")
    receipt = json.loads(report_path.read_bytes())
    identity = receipt.get("memory", {})
    if (
        receipt.get("kind") != "memory"
        or identity.get("run_id") != run["id"]
        or identity.get("attempt") != attempt
        or identity.get("source", {}).get("id") != run["source_id"]
    ):
        raise ValueError("The published collection does not belong to this memory run.")
    return report_path, receipt


def extraction_receipt(folder, run, entry, target):
    collection = target.parent.parent
    artifact = _key(entry["plugin_id"], entry["file"]) + ".artifact"
    if target != collection / "files" / artifact:
        raise FileNotFoundError("Invalid published memory extraction path.")
    report_path, receipt = owned_receipt(folder, run, collection, entry["attempt"])
    keys = ("plugin_id", "file", "sha256", "size", "attempt")
    published = next(
        (item for item in receipt["memory_files"] if all(item[key] == entry[key] for key in keys)),
        None,
    )
    if not published or (
        published.get("storage") != entry["storage"] and not published.get("removed_at")
    ):
        raise ValueError("The extraction does not match the published receipt.")
    return report_path, receipt, published


def _grid(stage, temporary, collection, identity, result, settings):
    key = _key(result["plugin_id"])
    relative_csv = Path("results") / f"{key}.csv"
    relative_grid = Path("analyses") / f"{key}.timeline"
    csv_path = temporary / relative_csv
    if result["file"] is not None:
        _copy_verified(stage, result, csv_path)
        if "fields" in result:
            try:
                with csv_path.open(encoding="utf-8", newline="") as stream:
                    header = next(csv.reader(stream, strict=True), None)
            except csv.Error as exc:
                raise ValueError("A memory CSV header is invalid.") from exc
            if header != result["fields"]:
                raise ValueError("A memory CSV header does not match the manifest.")
    else:
        with csv_path.open("x", encoding="utf-8", newline="") as stream:
            csv.writer(stream, lineterminator="\n").writerow(result.get("fields", ["Result"]))

    case = Case(temporary / relative_grid, settings=settings)
    try:
        info = case.import_csv(
            csv_path,
            delimiter=",",
            provenance={
                "path": str(collection / relative_csv),
                "working_path": str(collection / relative_csv),
                "label": result["title"],
                "memory": {**identity, "plugin_id": result["plugin_id"]},
            },
        )
    except duckdb.Error as exc:
        raise ValueError(f"Memory CSV could not be imported: {exc}") from exc
    finally:
        case.close()
    if info["rows"] != result["row_count"]:
        raise ValueError("A memory CSV row count does not match the manifest.")
    document = {"path": str(collection / relative_grid), "source": info, "view": {}, "header": ""}
    return document, relative_csv


def _collection_report(path, identity):
    receipt = path / "collection.json"
    if receipt.is_symlink():
        raise ValueError("The memory collection receipt is a link.")
    if receipt.is_file():
        report = json.loads(receipt.read_text(encoding="utf-8"))
        if (
            not isinstance(report, dict)
            or report.get("kind") != "memory"
            or report.get("memory") != identity
        ):
            raise ValueError("Memory publication conflicts with an existing collection.")
        return report
    marker = path / ".memory-collection.json"
    if (
        path.exists()
        and any(path.iterdir())
        and (
            marker.is_symlink()
            or not marker.is_file()
            or json.loads(marker.read_text(encoding="utf-8")) != identity
        )
    ):
        raise ValueError("Memory publication conflicts with an existing collection.")
    return {
        "format": "fireblade-collection",
        "version": 1,
        "kind": "memory",
        "organization": "files",
        "status": "complete",
        "memory": identity,
        "memory_results": [],
        "memory_files": [],
        "files": [],
        "documents": [],
    }


def _commit_collection(library, identifier, collection, temporary, report):
    collection.mkdir(exist_ok=True)
    atomic_json(collection / ".memory-collection.json", report["memory"])
    for directory in temporary.iterdir():
        destination = collection / directory.name
        if destination.is_symlink():
            raise ValueError("A memory collection directory is a link.")
        destination.mkdir(exist_ok=True)
        for item in directory.iterdir():
            item.replace(destination / item.name)
    atomic_json(collection / "collection.json", report)
    library._restore_committed_collection_session(collection, report)
    library._publish_import(identifier, collection, committed_report=report)


def memory_grid_index(library, case_id):
    """Read a case's current native grid locations by memory result provenance."""
    data = library.library.read(case_id)
    entries = {}
    for item in library._analyses(data):
        lineage = item["source_info"].get("memory")
        if not item["found"] or not isinstance(lineage, dict):
            continue
        run_id = lineage.get("run_id")
        attempt = lineage.get("attempt")
        plugin_id = lineage.get("plugin_id")
        if isinstance(run_id, str) and isinstance(attempt, int) and isinstance(plugin_id, str):
            entries[run_id, attempt, plugin_id] = (item.get("index"), item.get("recorded_path"))
    return entries


def resolve_memory_results(library, case_id, run_id, attempt, results, *, grid_index=None):
    """Resolve moving grid indices, using each result's attempt when no attempt is fixed."""
    if grid_index is None:
        grid_index = memory_grid_index(library, case_id)
    resolved = []
    for result in results:
        index, path = None, None
        if result["status"] in GRID_STATUSES:
            identity = (
                run_id,
                result["attempt"] if attempt is None else attempt,
                result["plugin_id"],
            )
            index, path = grid_index.get(identity, (None, None))
        resolved.append(
            {
                **result,
                "analysis_index": index,
                "recorded_path": path,
            }
        )
    return resolved


def publish_memory_results(
    library, case_id, run_id, attempt, source, output_dir, raw_manifest
) -> dict:
    """Publish verified worker results without replacing any existing native analysis."""
    return _publish(library, case_id, run_id, attempt, source, output_dir, raw_manifest)


@_case_operation
def _publish(library, identifier, run_id, attempt, source, output_dir, raw_manifest):
    library._require_live_case(identifier, allow_shutting_down=True)
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", run_id):
        raise ValueError("Invalid memory run identifier.")
    if type(attempt) is not int or attempt < 1:
        raise ValueError("Invalid memory attempt number.")
    original = source
    source = {key: original[key] for key in ("id", "name", "sha256", "size", "os")}
    for key in ("archive", "remote"):
        if key in original:
            source[key] = original[key]
    _digest(source["sha256"])
    identity = {"run_id": run_id, "attempt": attempt, "source": source}
    results, files = _manifest(raw_manifest, attempt)
    folder = library.library.folder(identifier)
    stage = Path(output_dir).absolute()
    roots = (
        folder / "memory" / "runs" / run_id,
        folder / "evidence" / "memory" / "runs" / run_id,
    )
    if stage.resolve() != stage or not any(
        stage != root and stage.is_relative_to(root) for root in roots
    ):
        raise ValueError("Memory outputs must be in the private evidence directory of this case.")

    collections = folder / "collections"
    collection = collections / f"memory-{run_id}-{attempt}"
    if collection.is_symlink() or collections.is_symlink():
        raise ValueError("The memory collection directory is a link.")
    report = _collection_report(collection, identity)
    prior = {item["plugin_id"]: item for item in report["memory_results"]}
    prior_files = {}
    for item in report["memory_files"]:
        prior_files.setdefault(item["plugin_id"], []).append(item)
    files_by_plugin = {}
    for item in files:
        relative = Path("files") / (_key(item["plugin_id"], item["file"]) + ".artifact")
        item["storage"] = (collection / relative).relative_to(folder).as_posix()
        files_by_plugin.setdefault(item["plugin_id"], []).append(item)
    for item in results:
        plugin_id = item["plugin_id"]
        if item["file"] is not None:
            relative = Path("results") / (_key(plugin_id) + ".csv")
            item["storage"] = (collection / relative).relative_to(folder).as_posix()
        if plugin_id in prior and (
            item != prior[plugin_id]
            or files_by_plugin.get(plugin_id, []) != prior_files.get(plugin_id, [])
        ):
            raise ValueError("The published memory plugin conflicts with the new manifest.")

    collections.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix=".memory-", suffix=".tmp", dir=collections) as directory:
        temporary = Path(directory)
        for name in ("analyses", "results", "files"):
            (temporary / name).mkdir()
        for result in results:
            plugin_id = result["plugin_id"]
            if plugin_id in prior:
                continue
            if (
                result["file"] is not None or files_by_plugin.get(plugin_id)
            ) and not stage.is_dir():
                raise ValueError("The memory worker output directory is unavailable.")
            if result["status"] in GRID_STATUSES:
                document, relative_csv = _grid(
                    stage, temporary, collection, identity, result, library._import_settings(None)
                )
                report["documents"].append(document)
                info = document["source"]
                report["files"].append(
                    {
                        "kind": "file",
                        "label": result["title"],
                        "path": str(collection / relative_csv),
                        "status": "complete",
                        "sha256": info["sha256"],
                        "size": info["size"],
                    }
                )
            report["memory_results"].append(result)
            for item in files_by_plugin.get(plugin_id, []):
                _copy_verified(stage, item, temporary / "files" / Path(item["storage"]).name)
                report["memory_files"].append(item)
        _commit_collection(library, identifier, collection, temporary, report)
    return {
        "results": resolve_memory_results(library, identifier, run_id, attempt, results),
        "files": files,
    }
