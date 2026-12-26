"""Verified portable case archives. No executable plugins are transported."""

import base64
import copy
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from contextlib import nullcontext
from pathlib import Path, PurePosixPath, PureWindowsPath

from fireblade.core.analysis_storage import connect_analysis
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled, job_cancelled
from fireblade.core.investigations import IMPORT_DESTINATIONS_RECORD, now
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.paths import ensure_export_destination, protected_destination
from fireblade.core.recovery_manifest import MAX_RECORD_BYTES, validate_record
from fireblade.core.sessions import MAX_SESSION_BYTES, compact_view, encoded_session_json

MAX_FILES = 50_000
MAX_BYTES = 64 * 1024**3
MAX_MANIFEST = MAX_SESSION_BYTES


def check_cancelled():
    if job_cancelled():
        raise OperationCancelled()


def safe_member(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value or "\0" in value:
        raise ValueError("Chemin d’archive invalide")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("Chemin d’archive dangereux")
    if any(
        part.rstrip(" .") != part
        or any(ord(c) < 32 or c in '<>"|?*' for c in part)
        or re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)
        for part in path.parts
    ):
        raise ValueError("Chemin d’archive incompatible avec Windows")
    return str(path)


def source_member(number, source):
    """Where a source travels in the package. It keeps the analyst's file name, which is what
    every analysis is called on screen; a name Windows would refuse falls back to its number."""
    named = f"sources/{number:04}/{source.name}"
    try:
        return safe_member(named)
    except ValueError:
        # the fallback must itself be a name every system accepts
        extension = re.sub(r"[^a-z0-9]", "", source.suffix.lower())
        return f"sources/{number:04}" + (f".{extension}" if extension else "")


def _upload_evidence(relative):
    """Portable imports can nest the original evidence directory under case-extra."""
    for part in relative.parts:
        if part != "case-extra":
            return part == "evidence"
    return False


def _upload_member(path, case_folder, external_folders=()):
    if ".." in path.parts:
        return None
    if path.is_relative_to(case_folder):
        relative = path.relative_to(case_folder)
        if not _upload_evidence(relative):
            return None
        member = "case-extra/" + relative.as_posix()
    else:
        for label, folder in external_folders:
            evidence = folder / "evidence"
            if path.is_relative_to(evidence):
                relative = path.relative_to(evidence)
                member = f"case-extra/evidence/.destinations/{label}/{relative.as_posix()}"
                break
        else:
            return None
    if path.resolve() != path or path.is_symlink():
        raise ValueError("A registered upload must be inside the case evidence directory")
    return member.removesuffix("/.")


def _collection_inputs(report):
    """Only recorded files are eligible. A directory is a relocation reference."""
    yield report.get("source"), None
    yield (report.get("disk") or {}).get("source"), None
    for selected in report.get("sources") or ():
        yield selected, None
    for entry in report.get("files") or ():
        yield entry.get("path"), entry.get("sha256")
        yield from (entry.get("companions") or {}).items()


def _pending_external_inputs(collections, case_folder, external_folders=()):
    """Keep the recorded selection available to an offline Host resume."""
    roots = {}
    for collection in collections:
        folder = Path(collection["path"])
        receipt = folder / "collection.json"
        if not receipt.is_file():
            continue
        if receipt.stat().st_size > MAX_MANIFEST:
            raise ValueError("Collection metadata exceeds its memory budget")
        report = json.loads(receipt.read_text(encoding="utf-8"))
        if report.get("format") != "fireblade-collection" or report.get("disk"):
            continue
        if not report.get("host_publication") and (
            not isinstance(report.get("host_import"), dict)
            or (folder / ".host-published.json").is_file()
        ):
            continue
        selected = {Path(value) for value in report.get("sources") or ()}
        directories = {path for path in selected if path.is_dir()}
        inputs = [
            (path, None, path if path in directories else path.parent) for path in sorted(selected)
        ]
        for entry in report.get("files", []):
            if entry.get("generated") or entry.get("container"):
                continue
            path = Path(entry["path"])
            root = (
                path.parent
                if path in selected
                else next((parent for parent in path.parents if parent in selected), None)
            )
            if root is None:
                continue
            inputs.append((path, entry.get("sha256"), root))
            inputs.extend(
                (Path(value), digest, root)
                for value, digest in (entry.get("companions") or {}).items()
                if Path(value).parent == path.parent
            )
        for path, digest, root in inputs:
            if _upload_member(path, case_folder, external_folders) is not None:
                continue  # Case uploads retain their existing portable locations.
            if (
                not path.is_absolute()
                or path.resolve() != path
                or (path in directories and not report.get("inventory_complete"))
            ):
                # An incomplete directory inventory still needs the original
                # directory. Copying its known subset cannot complete it.
                yield path, digest, None
                continue
            base = roots.setdefault(root, f"sources/pending-{len(roots):04}")
            try:
                member = safe_member(
                    (PurePosixPath(base) / path.relative_to(root).as_posix()).as_posix()
                )
            except ValueError:
                member = None
            yield path, digest, member


def relocate(value, mapping, key=None):
    """Only rewrite known filesystem references, never imported evidence rows."""
    if key in ("view", "headers", "filters", "notes"):
        return copy.deepcopy(value)
    if isinstance(value, dict):
        return {
            (mapping.get(name, name) if key in ("columns", "companions") else name): relocate(
                item, mapping, name
            )
            for name, item in value.items()
        }
    if isinstance(value, list):
        if key in ("headers", "view", "filters", "notes"):
            return copy.deepcopy(value)
        return [relocate(item, mapping, key) for item in value]
    if isinstance(value, str) and key in (
        "path",
        "source",
        "output",
        "analysis",
        "csv",
        "root",
        "file",
        "directory",
        "database",
        "session",
        "context",
        "alert_analysis",
        "source_analysis",
        "working_path",
        "manifest",
        "log",
        "documents",
        "sources",
        "directories",
        "container",
        "extracted",
    ):
        if value in mapping:
            return mapping[value]
        for old, new in sorted(mapping.items(), key=lambda pair: len(pair[0]), reverse=True):
            if value.startswith(old + "/") or value.startswith(old + "\\"):
                return new + "/" + value[len(old) + 1 :].replace("\\", "/")
    return value


def _source_relocations(report, mapping, member_hashes, relocation):
    """Verified identities of relocated originals, separate from stored event text."""
    records = {}
    for entry in report.get("files", []):
        if isinstance(entry.get("path"), str):
            digest = entry.get("sha256")
            recorded = (
                digest.lower()
                if isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest)
                else None
            )
            records.setdefault(entry["path"], set()).add(recorded)
    aliases = {}
    for old, expected in records.items():
        digest = member_hashes.get(relocation.get(old))
        if digest and old in mapping and expected == {digest}:
            aliases[old] = {"path": mapping[old], "sha256": digest}
    # Carry earlier references through further portable transfers. Only retain an
    # alias when it still identifies a recorded source, and the newly packed copy
    # (if present) has the same verified digest.
    for old, previous in report.get("portable_source_relocation", {}).items():
        if not isinstance(previous, dict):
            continue
        path, digest = previous.get("path"), previous.get("sha256")
        if not isinstance(path, str) or path not in records or not isinstance(digest, str):
            continue
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            continue
        digest = digest.lower()
        if records[path] != {digest}:
            continue
        moved = aliases.get(path)
        if path in mapping and (not moved or moved["sha256"] != digest):
            continue
        candidate = moved or {"path": path, "sha256": digest}
        if old not in aliases or aliases[old] == candidate:
            aliases[old] = candidate
        else:
            # A historical path also names a new, different recorded source.
            # Do not guess which one the original alert or context referred to.
            aliases.pop(old)
    return aliases


def portable_row_relocations(folder):
    """Map saved relative and absolute row references to verified package members.

    External analyses may share a basename. Only their full recorded paths, or
    paths relative to the original case directory, identify one analysis.
    """
    path = folder / "package-provenance.json"
    if not path.is_file():
        return {}
    manifest = json.loads(path.read_text(encoding="utf-8"))
    original_id = manifest["case"]["id"]
    candidates = {}
    for old, member in manifest["relocation"].items():
        member = safe_member(member)
        normalized = old.replace("\\", "/")
        parts = PurePosixPath(normalized).parts
        keys = set()
        if PurePosixPath(normalized).is_absolute() or PureWindowsPath(old).is_absolute():
            keys.update((old, normalized))
        if original_id in parts:
            tail = parts[parts.index(original_id) + 1 :]
            if tail:
                keys.add(PurePosixPath(*tail).as_posix())
        for key in keys:
            candidates.setdefault(key, set()).add(member)
    return {key: next(iter(values)) for key, values in candidates.items() if len(values) == 1}


def rebind_observation_rows(data, relocations, uncertain=()):
    changed = False
    for event in data.get("evidence_events", []):
        for ref in [
            *event.get("field_sources", {}).values(),
            *event.get("context", {}).get("matches", []),
        ]:
            path = ref.get("record")
            resolution = ref.get("record_resolution")
            if resolution == "ambiguous":
                continue
            if path in uncertain and resolution != "bound":
                ref["record_resolution"] = "ambiguous"
                changed = True
            elif path in relocations:
                ref.update(record=relocations[path], record_resolution="bound")
                changed = True
        origin = event["origin"]
        record = origin["record"]
        resolution = origin.get("record_resolution")
        if resolution == "ambiguous":
            continue
        if record in uncertain and resolution != "bound":
            origin["record_resolution"] = "ambiguous"
            changed = True
        elif record in relocations:
            origin.update(record=relocations[record], record_resolution="bound")
            changed = True
    return changed


def rebind_row_references(destination, members):
    """Relocate row marks, diagrams, source clocks and observations during handoff."""
    from fireblade.core import case_workspace as workspace

    if not workspace.path_of(destination).is_file():
        return
    data = workspace.load(destination)
    marks = data.get("row_marks", {})
    graph_refs = [
        ref
        for graph in data.get("analyst_graphs", [])
        for node in graph["nodes"]
        if (ref := node.get("reference")) and not ref.get("unavailable")
    ]
    clocks = data.get("timeline_clocks", {})
    reviews = [r for r in data.get("artifact_reviews", {}).values() if r.get("source_records")]
    if not (marks or clocks or data.get("evidence_events") or graph_refs or reviews):
        return
    destinations = portable_row_relocations(destination)
    prior = portable_row_relocations(destination / "case-extra")
    uncertain = {old for old, moved in prior.items() if old in destinations and old != moved}
    carried = {
        old: destinations[moved]
        for old, moved in prior.items()
        if old not in destinations and moved in destinations
    }
    resolved = destinations | carried
    changed = rebind_observation_rows(data, resolved, uncertain)
    for review in reviews:
        records = [resolved.get(record, record) for record in review["source_records"]]
        if records != review["source_records"]:
            review["source_records"] = records
            changed = True
    for ref in graph_refs:
        if ref["record"] in resolved:
            ref["record"] = resolved[ref["record"]]
        else:
            ref["unavailable"] = True
        changed = True
    if marks:
        rebound = {}
        for record, entries in marks.items():
            rebound.setdefault(resolved.get(record, record), {}).update(entries)
        data["row_marks"] = rebound
    if clocks:
        data["timeline_clocks"] = {
            resolved.get(path, members.get(path, path)): choice for path, choice in clocks.items()
        }
    if changed or marks or clocks:
        workspace.save(destination, data)


def _assistant_scope_folder(folder):
    """Find the single active assistant scope index, including portable case extras."""
    roots = []
    folder = Path(folder)
    while True:
        assistant = folder / "assistant"
        if (assistant / "scopes.json").is_file():
            if assistant.is_symlink() or (assistant / "scopes.json").is_symlink():
                raise ValueError("The assistant scope index cannot be a symbolic link")
            roots.append(assistant)
        extra = folder / "case-extra"
        if not extra.is_dir() or extra.is_symlink():
            break
        folder = extra
    if len(roots) > 1:
        raise ValueError("Several assistant scope indexes are present; preserve them separately")
    return roots[0] if roots else None


def _read_assistant_scopes(path):
    if path.stat().st_size > MAX_MANIFEST:
        raise ValueError("Assistant scope metadata exceeds its memory budget")
    scopes = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(scopes, dict):
        raise ValueError("Invalid assistant scope index")
    for old, entry in scopes.items():
        if (
            not isinstance(old, str)
            or not isinstance(entry, dict)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", str(entry.get("source_sha256", "")))
            or not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("key", "")))
        ):
            raise ValueError("Invalid assistant scope identity")
    return scopes


def _rebind_assistant_scopes(destination, mapping, original_infos):
    assistant = _assistant_scope_folder(destination)
    if assistant is None:
        return
    path = assistant / "scopes.json"
    scopes = _read_assistant_scopes(path)
    resolved = {}
    for old, entry in scopes.items():
        new = mapping.get(old)
        info = original_infos.get(new, {})
        # Apply only a verified analysis relocation and matching evidence hash.
        # A stale or untransported scope remains attributed to its old identity;
        # never guess from a basename or copy its history to another analysis.
        target = new if info.get("sha256") == entry["source_sha256"] else old
        resolved.setdefault(target, []).append((old, entry))
    rebound = {}
    for target, entries in resolved.items():
        if len(entries) == 1:
            rebound[target] = entries[0][1]
        else:
            for old, entry in entries:
                rebound[old] = entry
    from fireblade.core.layout import write_json

    write_json(path, rebound, max_bytes=MAX_MANIFEST)


def _memory_parts(relative):
    parts = relative.parts
    while parts and parts[0] == "case-extra":
        parts = parts[1:]
    return parts


def _memory_evidence(relative):
    parts = _memory_parts(relative)
    if parts[:2] == ("evidence", "memory"):
        suffix = parts[2:]
    elif len(parts) >= 4 and parts[:2] == ("evidence", ".destinations") and parts[3] == "memory":
        suffix = parts[4:]
    else:
        return False
    return bool(suffix and (suffix[0] == "runs" or re.fullmatch(r"[0-9a-f]{64}\.data", suffix[0])))


def _memory_run_work(relative):
    parts = _memory_parts(relative)
    return len(parts) >= 4 and parts[:2] == ("memory", "runs") and parts[3].startswith("attempt-")


def _restore_memory_directories(destination):
    extra = destination / "case-extra"
    memory = extra / "memory"
    if not memory.is_dir():
        return False
    memory.rename(destination / "memory")
    evidence = extra / "evidence" / "memory"
    if evidence.is_dir():
        target = destination / "evidence" / "memory"
        target.parent.mkdir(exist_ok=True)
        evidence.rename(target)
        for path in target.glob("*.data"):
            if re.fullmatch(r"[0-9a-f]{64}", path.stem):
                path.chmod(0o400 if os.name != "nt" else stat.S_IWRITE | stat.S_IREAD)
    return True


def _memory_collection_paths(original_collections, portable_collections):
    paths = {}
    seen = set()
    for received in portable_collections:
        destination = PurePosixPath(safe_member(received["path"]))
        # The portable directory number is the index in the original case.
        # Missing collections keep their ordinal even though they are omitted.
        if (
            destination.parent != PurePosixPath("collections")
            or not re.fullmatch(r"[0-9]+", destination.name)
            or len(destination.name) > 10
        ):
            raise ValueError("Invalid collection reference in a memory package")
        ordinal = int(destination.name)
        if (
            destination.name != f"{ordinal:04}"
            or ordinal >= len(original_collections)
            or ordinal in seen
        ):
            raise ValueError("Invalid collection reference in a memory package")
        seen.add(ordinal)
        original = original_collections[ordinal]
        old = PurePosixPath(original["path"].replace("\\", "/")).parts[-2:]
        if len(old) == 2 and old[0] == "collections":
            paths[old] = destination
    return paths


def _memory_csv_member(source, collections):
    """Keep the path expected by a memory collection's output receipt."""
    if source.suffix.lower() != ".csv":
        return None
    for number, entry in enumerate(collections):
        root = Path(entry["path"]).resolve()
        if source.parent == root / "results" and (root / "collection.json").is_file():
            return f"collections/{number:04}/results/{source.name}"
    return None


def _rebind_memory_storage(record, keys, paths, member_hashes):
    for key in keys:
        for entry in record.get(key, []):
            stored = entry.get("storage")
            if stored is None:
                continue
            parts = PurePosixPath(safe_member(stored)).parts
            collection = paths.get(parts[:2])
            if collection is None or len(parts) < 3:
                raise ValueError("A memory output must be stored in a transported collection.")
            member = collection.joinpath(*parts[2:]).as_posix()
            digest = entry.get("sha256")
            if digest is None or member_hashes.get(member) != digest:
                raise ValueError("A memory output does not match the transported collection.")
            entry["storage"] = member


def _recover_memory_publication(run, collection):
    pending = run.pop("pending", None)
    if pending is None:
        return
    progress = run["progress"]
    unit = progress["completed"]
    cancelled = run.get("status") == "cancelled"
    run.pop("retry_pending", None)
    if not cancelled:
        run.update(
            status="interrupted",
            error="The package omitted the worker staging. Resume the memory analysis.",
        )
        # A transported collection already owns its attempt, under its portable name.
        if collection is None:
            run["retry_pending"] = True
    # Scratch is intentionally excluded. An already committed collection is
    # the durable counterpart of the pending result, and survives the import.
    if (
        not isinstance(pending, dict)
        or pending.get("unit") != unit
        or collection is None
        or collection["memory"].get("source") != run.get("source")
        or not 0 <= unit < progress["total"]
    ):
        return
    request = run["request"]
    results = collection["memory_results"]
    operation, plugins = request["operation"], request["plugins"]
    if operation == "plugins" and request.get("include_timeline") and unit == len(plugins):
        operation = "timeline"
    if operation == "timeline":
        timeliner = "volatility3.plugins.timeliner.Timeliner"
        results = [
            item for item in results if item.get("plugin_id") in {timeliner, timeliner + "Graph"}
        ]
        if not any(item["plugin_id"] == timeliner for item in results):
            return
    else:
        if operation in {"plugins", "extract"}:
            if unit >= len(plugins):
                return
            expected = plugins[unit]["id"]
            results = [item for item in results if item.get("plugin_id") == expected]
        if len(results) != 1:
            return
    statuses = {"complete", "empty", "error", "timeout"}
    if operation == "timeline":
        statuses.add("partial")
    if any(
        item.get("attempt") != run["attempt"] or item.get("status") not in statuses
        for item in results
    ):
        return
    result_ids = {item["plugin_id"] for item in results}
    if len(result_ids) != len(results) or any(
        item.get("plugin_id") in result_ids for item in run["results"]
    ):
        return
    recovered = [item for item in collection["memory_files"] if item.get("plugin_id") in result_ids]
    recorded_at = run.get("updated") or now()
    run["results"].extend(
        {**item, "operation": operation, "recorded_at": recorded_at} for item in results
    )
    run["files"].extend(
        {**item, "id": f"{run['attempt']}-{unit}-{position}"}
        for position, item in enumerate(recovered)
    )
    progress["completed"] = unit + 1
    run["events"].append(
        {
            "sequence": len(run["events"]) + 1,
            "plugin_id": "timeline" if operation == "timeline" else results[0]["plugin_id"],
            "time": recorded_at,
            "status": results[0]["status"],
        }
    )
    run.pop("retry_pending", None)
    if cancelled:
        return
    if progress["completed"] < progress["total"]:
        run["error"] = "Published memory results were recovered. Resume the remaining analysis."
    elif all(item["status"] in {"error", "timeout"} for item in run["results"]):
        run.update(status="failed", error=run["results"][0].get("error") or "No plug-in completed.")
    else:
        run.update(status="complete", error=None)


def _restore_memory_runs(destination, relocation, storage_paths, member_hashes, publications):
    from fireblade.core.layout import write_json

    for receipt in (destination / "memory" / "runs").glob("*/run.json"):
        if receipt.stat().st_size > MAX_MANIFEST:
            raise ValueError("The memory run receipt exceeds its size limit.")
        run = relocate(json.loads(receipt.read_bytes()), relocation)
        _rebind_memory_storage(run, ("results", "files"), storage_paths, member_hashes)
        if "pending" in run:
            publication = publications.get((run["id"], run["attempt"]))
            _recover_memory_publication(run, publication)
        write_json(receipt, run)


def _assert_memory_removals_finished(case_folder):
    for receipt in (case_folder / "memory" / "runs").glob("*/run.json"):
        if receipt.resolve() != receipt or receipt.stat().st_size > MAX_MANIFEST:
            raise ValueError("Invalid memory run receipt in this case.")
        if json.loads(receipt.read_bytes()).get("retirement"):
            raise ValueError(
                "Reopen the case in Host to finish its pending memory result removal before export."
            )


def _recovery_storage(relative):
    parts = _memory_parts(relative)
    return bool(parts and parts[0] == "recovery")


def _recovery_folder(folder):
    """Find one recovery store, including earlier portable case-extra nesting."""
    roots = []
    while True:
        root = folder / "recovery"
        if root.exists() or root.is_symlink():
            if root.is_symlink() or not root.is_dir() or root.resolve() != root:
                raise ValueError("Invalid recovery directory in this case.")
            roots.append(root)
        extra = folder / "case-extra"
        if not extra.is_dir() or extra.is_symlink():
            break
        folder = extra
    if len(roots) > 1:
        raise ValueError("Several recovery directories are present; preserve them separately.")
    return roots[0] if roots else None


def _recovery_files(folder, member_hashes=None):
    """Validate durable receipts without touching historical evidence paths.

    At export the archive writer verifies every output hash while streaming it.
    At import the already verified package hashes must also match each receipt.
    Staging is never a durable result, even if it happens to contain a manifest.
    """
    root = _recovery_folder(folder)
    if root is None:
        return []
    files = []
    for run in sorted(root.iterdir()):
        check_cancelled()
        if re.fullmatch(r"\.[0-9a-f]{32}\.tmp", run.name):
            continue
        if (
            not re.fullmatch(r"[0-9a-f]{32}", run.name)
            or run.is_symlink()
            or not run.is_dir()
            or run.resolve() != run
        ):
            raise ValueError("Invalid recovery run directory in this case.")
        receipt = run / "manifest.json"
        if (
            receipt.is_symlink()
            or not receipt.is_file()
            or receipt.stat().st_size > MAX_RECORD_BYTES
        ):
            raise ValueError("Invalid recovery manifest in this case.")
        encoded = receipt.read_bytes()
        manifest = validate_record(json.loads(encoded), run.name)
        files.append((receipt, hashlib.sha256(encoded).hexdigest()))
        names = set()
        for output in manifest["files"]:
            name = safe_member(output["path"])
            digest = output["sha256"]
            if name.casefold() in names:
                raise ValueError("Duplicate portable recovery output path.")
            names.add(name.casefold())
            path = run / name
            if (
                path.is_symlink()
                or path.resolve() != path
                or not path.is_file()
                or path.stat().st_size != output["size"]
            ):
                raise ValueError("Recovery output is missing, linked, or has changed size: " + name)
            if (
                member_hashes is not None
                and member_hashes.get(path.relative_to(folder).as_posix()) != digest
            ):
                raise ValueError("Recovery output fingerprint does not match its manifest: " + name)
            files.append((path, digest))
    return files


def _timeline_state_digest(path):
    """Validate the JSON that import must decode to relocate timeline references."""
    invalid = "Invalid timeline-state.json in this case."
    if path.is_symlink() or path.stat().st_size > MAX_MANIFEST:
        raise ValueError(invalid)
    encoded = path.read_bytes()
    try:
        timeline = json.loads(encoded.decode("utf-8"))
    except ValueError as exc:
        raise ValueError(invalid) from exc
    if not isinstance(timeline, dict):
        raise ValueError(invalid)
    return hashlib.sha256(encoded).hexdigest()


def _raise_walk_error(error):
    # A failed directory scan must not look like an empty directory on release.
    raise error


def _case_entries(root, *, skip=()):
    for directory, dirs, names in os.walk(root, onerror=_raise_walk_error):
        folder = Path(directory)
        dirs[:] = [name for name in dirs if folder / name not in skip]
        for name in dirs:
            yield folder / name
        for name in names:
            yield folder / name


def _restore_recovery_directory(destination):
    root = _recovery_folder(destination)
    target = destination / "recovery"
    if root is not None and root != target:
        root.rename(target)


def _validate_active(active, open_count):
    if type(active) is not int or not (
        0 <= active < open_count or (open_count == 0 and active == -1)
    ):
        raise ValueError("Onglet actif invalide")


def export_package(
    library,
    data,
    documents,
    active,
    target,
    *,
    include_sources=False,
    active_case=None,
    settings=None,
    include_case_files=False,
    include_extra_files=False,
    closed_documents=(),
    unregistered_documents=(),
    include_unregistered_evidence=False,
    required_sources=None,
    required_folders=(),
    max_bytes=None,
    external_folders=(),
):
    documents = list(documents)
    registered_count = len(documents)
    documents.extend(unregistered_documents)
    open_count = len(documents)
    documents.extend(closed_documents)
    if documents:
        _validate_active(active, open_count)
    # Packing assigns each tab a fresh filename, hiding duplicate source grids.
    seen = set()
    for document in documents:
        path = Path(document.path).resolve()
        if path in seen:
            raise ValueError(f"Analyse dupliquée : {path}")
        seen.add(path)
        if document.web_display is not None and not isinstance(document.web_display, dict):
            raise ValueError("Invalid analysis display settings")
    case_folder = library.folder(data["id"]).resolve()
    _assert_memory_removals_finished(case_folder)
    max_bytes = MAX_BYTES if max_bytes is None else max_bytes
    target = Path(target).resolve()
    ensure_export_destination(
        target,
        documents=documents,
        case_folder=library.folder(data["id"]),
        collection_directories=[entry["path"] for entry in data["collections"]],
    )
    protected = [Path(doc.path) for doc in documents] + [
        Path(doc.source_info["path"]) for doc in documents
    ]
    protected.append(library.folder(data["id"]) / "case.json")
    if data["session"]:
        protected.append(library.session_path(data))
    if protected_destination(target, protected):
        raise ValueError("L’archive ne peut pas remplacer une analyse ou une source")
    for entry in data["collections"]:
        folder = Path(entry["path"]).resolve()
        if target.is_relative_to(folder):
            raise ValueError("Enregistrez l’archive hors du dossier de collecte")
    hunt_root = library.folder(data["id"]) / "IOC-hunts"
    if target.is_relative_to(hunt_root.resolve()):
        raise ValueError("Enregistrez l’archive hors du dossier des chasses IOC")
    mapping, files, missing = {}, [], []
    source_directories, source_parents, collection_hashes = {}, set(), {}
    companion_hashes = {}
    temporary = None
    total_bytes = 0

    def add(archive, source, member, expected=None, *, copy_to=None):
        nonlocal total_bytes
        source = Path(source)
        if source.is_symlink():
            raise ValueError("Un fichier à transporter est un lien : " + str(source))
        member = safe_member(member)
        before = source.stat()
        if len(files) >= MAX_FILES or total_bytes + before.st_size > max_bytes:
            raise ValueError("Archive limitée à 50000 fichiers et 64 Gio")
        sha = hashlib.sha256()
        with source.open("rb") as incoming, archive.open(member, "w", force_zip64=True) as outgoing:
            while block := incoming.read(1024 * 1024):
                check_cancelled()
                sha.update(block)
                outgoing.write(block)
                if copy_to is not None:
                    copy_to.write(block)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Un fichier a changé pendant la sauvegarde : " + str(source))
        if expected and sha.hexdigest() != expected:
            raise ValueError("Empreinte source différente de celle de l’import : " + str(source))
        files.append(dict(path=member, size=before.st_size, sha256=sha.hexdigest()))
        total_bytes += before.st_size
        mapping[str(source.resolve())] = member
        return member

    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent, suffix=".partial", delete=False
        ) as stream:
            temporary = Path(stream.name)
        with zipfile.ZipFile(
            temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True
        ) as archive:
            if include_sources:
                # Pack these first so open grids and their pending siblings
                # share the same source directory after the transfer.
                for path, expected, member in _pending_external_inputs(
                    data["collections"], case_folder, external_folders
                ):
                    if member is not None and path.is_dir():
                        source_directories[path] = member
                    elif member is not None and path.is_file():
                        if str(path) not in mapping:
                            add(archive, path, member, expected)
                        source_parents.update(
                            zip(
                                path.parents,
                                PurePosixPath(mapping[str(path)]).parents,
                                strict=False,
                            )
                        )
                        if expected and collection_hashes.setdefault(path, expected) != expected:
                            raise ValueError("Conflicting fingerprints for a collection source")
                    else:
                        missing.append(str(path))
            packed = []
            for number, document in enumerate(documents):
                check_cancelled()
                member = f"analyses/{number:04}.timeline"
                if number >= registered_count:
                    # Validate closed and unregistered grids on a private copy.
                    wal = Path(str(document.path) + ".wal")
                    if wal.exists():
                        raise ValueError("Close the analysis before archiving its pending changes.")
                    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
                        snapshot = Path(scratch) / "closed.timeline"
                        with snapshot.open("wb") as copy_to:
                            add(archive, document.path, member, copy_to=copy_to)
                        if wal.exists():
                            raise ValueError("The closed analysis changed during the archive.")
                        case = Case(snapshot, settings=settings, read_only=True)
                        try:
                            if not case.matches_source_info(document.source_info):
                                raise ValueError("Analyse remplacée : " + document.path)
                            info = case.info
                        finally:
                            case.close()
                elif include_case_files:
                    # Cold-storage cases are closed and leased. Stream the
                    # checkpointed database directly, without a second disk copy.
                    case = Case(document.path, settings=settings)
                    try:
                        if not case.matches_source_info(document.source_info):
                            raise ValueError("Analyse remplacée : " + document.path)
                        case.db.execute("CHECKPOINT")
                        info = copy.deepcopy(case.info)
                    finally:
                        case.close()
                    add(archive, document.path, member)
                else:
                    own = active_case is None or str(active_case.path) != document.path
                    case = Case(document.path, settings=settings) if own else active_case
                    try:
                        with case.operation():
                            if not case.matches_source_info(document.source_info):
                                raise ValueError("Analyse remplacée : " + document.path)
                            # Copy through DuckDB: Windows locks prevent reading the
                            # live database with Python's file API, even after CHECKPOINT.
                            # DuckDB permits its own spill directory while external
                            # SQL access is disabled. No host-directory grant needed.
                            spill = Path(str(case.path) + ".tmp")
                            spill.mkdir(exist_ok=True)
                            with tempfile.TemporaryDirectory(
                                dir=spill, prefix=".snapshot-"
                            ) as scratch:
                                snapshot = Path(scratch) / "analysis.timeline"
                                database = case.db.execute("SELECT current_database()").fetchone()[
                                    0
                                ]
                                quoted_database = '"' + database.replace('"', '""') + '"'
                                quoted_path = "'" + str(snapshot).replace("'", "''") + "'"
                                case.db.execute(
                                    f"ATTACH {quoted_path} AS __fireblade_portable_snapshot"
                                )
                                try:
                                    case.db.execute(
                                        f"COPY FROM DATABASE {quoted_database} TO __fireblade_portable_snapshot"
                                    )
                                finally:
                                    case.db.execute("DETACH __fireblade_portable_snapshot")
                                add(archive, snapshot, member)
                                mapping.pop(str(snapshot.resolve()))
                                mapping[str(case.path.resolve())] = member
                        info = copy.deepcopy(case.info)
                    finally:
                        if own:
                            case.close()
                entry = dict(
                    database=member,
                    source=info,
                    view=compact_view(json.loads(document.view.to_json())),
                    header=base64.b64encode(document.header_state).decode("ascii"),
                )
                if number >= open_count:
                    entry["closed"] = True
                if document.web_display is not None:
                    entry["web_display"] = document.web_display
                packed.append(entry)
                source = Path(document.source_info["path"])
                source_key = str(source.resolve())
                if include_sources and source.is_file():
                    if source_key not in mapping:
                        memory_member = (
                            _memory_csv_member(Path(source_key), data["collections"])
                            if document.source_info.get("memory")
                            else None
                        )
                        add(
                            archive,
                            source,
                            memory_member
                            or _upload_member(source, case_folder, external_folders)
                            or source_member(number, source),
                            document.source_info.get("sha256"),
                        )
                else:
                    missing.append(str(source))
                for value, expected in (document.source_info.get("companions") or {}).items():
                    companion = Path(value)
                    resolved = str(companion.resolve())
                    if expected and companion_hashes.setdefault(resolved, expected) != expected:
                        raise ValueError("Conflicting fingerprints for a source companion")
                    if include_sources and companion.is_file():
                        # Adjacent raw inputs retain their relationship on the
                        # receiver, including an external SQLite/WAL or hive pair.
                        parent_member = PurePosixPath(
                            mapping.get(source_key, source_member(number, source))
                        ).parent
                        member = _upload_member(
                            companion, case_folder, external_folders
                        ) or safe_member((parent_member / companion.name).as_posix())
                        if resolved not in mapping:
                            add(archive, companion, member, expected)
                        elif (
                            companion.parent == source.parent
                            and PurePosixPath(mapping[resolved]).parent != parent_member
                        ):
                            raise ValueError(
                                "A source companion has an ambiguous portable location"
                            )
                    else:
                        missing.append(value)
                working_path = document.source_info.get("working_path")
                if isinstance(working_path, str) and working_path:
                    working = Path(working_path)
                    if (
                        include_sources
                        and working.is_file()
                        and str(working.resolve()) not in mapping
                    ):
                        # A collection's own outputs are packed below under its
                        # registered root; standalone parser outputs need a copy.
                        if not any(
                            working.resolve().is_relative_to(Path(entry["path"]).resolve())
                            for entry in data["collections"]
                        ):
                            add(
                                archive,
                                working,
                                _upload_member(working, case_folder, external_folders)
                                or "working/" + f"{number:04}/" + working.name,
                            )
                    missing.append(working_path)
            collections = []
            for number, entry in enumerate(data["collections"]):
                folder = Path(entry["path"]).resolve()
                if (
                    not folder.is_dir()
                    or folder.is_symlink()
                    or not (folder / "collection.json").is_file()
                ):
                    missing.append(str(folder))
                    continue
                base = f"collections/{number:04}"
                mapping[str(folder)] = base
                collections.append(dict(path=base, name=entry["name"]))
                if include_sources:
                    report_path = folder / "collection.json"
                    if report_path.stat().st_size > MAX_MANIFEST:
                        raise ValueError("Collection metadata exceeds its memory budget")
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                    for value, expected in _collection_inputs(report):
                        if not isinstance(value, str) or not value:
                            continue
                        path = Path(value)
                        member = _upload_member(path, case_folder, external_folders)
                        if member is None:
                            continue
                        if path.is_dir():
                            source_directories[path] = member
                            continue
                        if not path.is_file():
                            missing.append(value)
                            continue
                        if str(path) not in mapping:
                            add(archive, path, member, expected)
                        source_parents.update(
                            zip(
                                path.parents,
                                PurePosixPath(mapping[str(path)]).parents,
                                strict=False,
                            )
                        )
                        if expected and collection_hashes.setdefault(path, expected) != expected:
                            raise ValueError("Conflicting fingerprints for a registered upload")
                for directory, dirs, names in os.walk(folder, onerror=_raise_walk_error):
                    check_cancelled()
                    missing.extend(
                        str(Path(directory) / d) for d in dirs if (Path(directory) / d).is_symlink()
                    )
                    dirs[:] = [
                        d
                        for d in dirs
                        if not (Path(directory) / d).is_symlink() and not d.endswith(".tmp")
                    ]
                    for name in names:
                        path = Path(directory) / name
                        if path.is_symlink():
                            missing.append(str(path))
                            continue
                        if path.is_symlink() or name.lower().endswith(
                            (".wal", ".partial", ".lock", ".dll", ".exe", ".so", ".dylib", ".pdb")
                        ):
                            continue
                        if str(path.resolve()) in mapping:
                            continue
                        if path.suffix.lower() == ".timeline":
                            connection = connect_analysis(path)
                            try:
                                connection.execute("CHECKPOINT")
                            finally:
                                connection.close()
                        if (
                            name == "collection.json" or name.endswith(".fireblade-session")
                        ) and path.stat().st_size > MAX_MANIFEST:
                            raise ValueError(
                                f"Références de collecte trop volumineuses pour le transport ({MAX_MANIFEST} octets maximum)"
                            )
                        add(archive, path, base + "/" + path.relative_to(folder).as_posix())
            from fireblade.core.ioc_results import HuntStore, discover_hunts

            saved_hunts, hunt_errors = discover_hunts(hunt_root)
            if hunt_errors:
                raise ValueError("Chasse IOC illisible : " + " ; ".join(hunt_errors))
            for saved in saved_hunts:
                check_cancelled()
                path = Path(saved["path"])
                if saved.get("status") not in ("complete", "partial"):
                    missing.append(str(path))
                    continue
                store = HuntStore(path)
                try:
                    for source in store.sources():
                        reference = Path(source["path"])
                        if str(reference.resolve()) not in mapping:
                            missing.append(str(reference))
                    add(archive, path, "IOC-hunts/" + path.parent.name + "/results.sqlite")
                finally:
                    store.close()
            coverage_state = library.folder(data["id"]) / "coverage-state.json"
            if coverage_state.is_file():
                from fireblade.core.coverage import load_state

                load_state(coverage_state)
                add(archive, coverage_state, "coverage-state.json")
            coverage_last = library.folder(data["id"]) / "coverage-last.json"
            if coverage_last.is_file():
                from fireblade.core.coverage import load_report

                load_report(coverage_last)
                add(archive, coverage_last, "coverage-last.json")
            state = library.folder(data["id"]) / "timeline-state.json"
            if state.is_file():
                add(archive, state, "timeline-state.json", _timeline_state_digest(state))
            if include_case_files or include_extra_files:
                folder = library.folder(data["id"])
                recovery_files = _recovery_files(folder)
                recovery_root = _recovery_folder(folder)
                for path, digest in recovery_files:
                    member = "case-extra/recovery/" + path.relative_to(recovery_root).as_posix()
                    add(archive, path, member, digest)
                if include_sources and (folder / "memory").exists():
                    # Host memory receipts live outside evidence, and raw images remain optional.
                    from fireblade.web.memory_sources import MemorySources

                    store = MemorySources(folder, destinations=dict(external_folders))
                    for source in store.list_sources():
                        try:
                            path = store.source_path(source["id"], verify=False)
                        except FileNotFoundError:
                            missing.append(f"Memory evidence: {source['name']} ({source['id']})")
                            continue
                        add(
                            archive,
                            path,
                            f"case-extra/evidence/memory/{source['id']}.data",
                            source["sha256"],
                        )
                from fireblade.core.case_workspace import FILENAME, path_of

                workspace = path_of(folder)
                if workspace.is_file():
                    add(archive, workspace, f"case-extra/{FILENAME}")
                assistant = _assistant_scope_folder(folder)
                if assistant:
                    _read_assistant_scopes(assistant / "scopes.json")
                    for item in assistant.rglob("*"):
                        if item.is_symlink():
                            raise ValueError("Link in assistant history: " + str(item))
                        if item.is_file():
                            add(
                                archive,
                                item,
                                "case-extra/assistant/" + item.relative_to(assistant).as_posix(),
                            )
                # Everything already packed above must not be packed twice: an open
                # analysis database cannot be read a second time on Windows, and a copy
                # under case-extra would shadow the real one after an import.
                already = {Path(document.path).resolve() for document in documents}
                collection_roots = [Path(entry["path"]).resolve() for entry in data["collections"]]
                for extra in _case_entries(folder):
                    check_cancelled()
                    relative = extra.relative_to(folder)
                    if (
                        relative.parts[0] == ".upload-staging"
                        or _memory_run_work(relative)
                        or _memory_evidence(relative)
                        or _recovery_storage(relative)
                    ):
                        continue  # Memory and recovery use their verified durable receipts above.
                    upload = _upload_evidence(relative)
                    if relative.parts[0] == ".export-templates" or (
                        upload and not include_unregistered_evidence
                    ):
                        continue
                    if extra.is_symlink() or (
                        hasattr(extra, "is_junction") and extra.is_junction()
                    ):
                        raise ValueError("Lien dans le dossier du case : " + str(extra))
                    if not extra.is_file():
                        continue
                    resolved = extra.resolve()
                    if upload:
                        if str(resolved) not in mapping:
                            add(archive, extra, "case-extra/" + relative.as_posix())
                        continue
                    if extra.parent == folder and extra.name in (
                        "case.json",
                        "case.lock",
                        "case.active.lock",
                        IMPORT_DESTINATIONS_RECORD,
                        "coverage-state.json",
                        "coverage-last.json",
                        "timeline-state.json",
                    ):
                        continue
                    if resolved in already or any(
                        root in resolved.parents for root in collection_roots
                    ):
                        continue
                    if resolved.suffix.lower() == ".timeline":
                        # Cold storage removes the case tree. A standalone grid
                        # absent from its session cannot be silently discarded.
                        if required_folders and str(resolved) not in mapping:
                            raise ValueError(
                                "Analyse non enregistrée dans la session. Espace conservé : "
                                + str(extra)
                            )
                        continue
                    if str(resolved) not in mapping:
                        add(archive, extra, "case-extra/" + relative.as_posix())
                if include_unregistered_evidence:
                    for _label, storage in external_folders:
                        evidence = storage / "evidence"
                        if evidence.is_symlink():
                            raise ValueError(
                                "Link in the case evidence directory: " + str(evidence)
                            )
                        # A missing receipt can hide an entire import, including
                        # completed grids. Only registered collections were
                        # packed above with their own scratch-file exclusions.
                        skip = {*collection_roots, storage / ".upload-staging"}
                        for item in _case_entries(storage, skip=skip):
                            check_cancelled()
                            if item.is_symlink() or (
                                hasattr(item, "is_junction") and item.is_junction()
                            ):
                                raise ValueError("Link in the case storage: " + str(item))
                            if not item.is_file() or str(item) in mapping:
                                continue
                            if not item.is_relative_to(evidence):
                                if required_folders:
                                    raise ValueError(
                                        "Fichier externe non enregistré. Espace conservé : "
                                        + str(item)
                                    )
                                continue
                            if _memory_evidence(item.relative_to(storage)):
                                continue
                            member = _upload_member(item, case_folder, external_folders)
                            add(archive, item, member)
            by_member = {item["path"]: item for item in files}
            for source, expected in (required_sources or {}).items():
                member = mapping.get(str(Path(source).resolve()))
                if member not in by_member:
                    raise ValueError("Source locale non incluse dans l’archive : " + str(source))
                if expected and by_member[member]["sha256"] != expected:
                    raise ValueError("Empreinte source locale différente : " + str(source))
            for path, member in source_directories.items():
                if (path, PurePosixPath(member)) in source_parents:
                    mapping[str(path)] = member
            for path, expected in collection_hashes.items():
                if by_member[mapping[str(path)]]["sha256"] != expected:
                    raise ValueError(
                        "Registered collection source fingerprint changed: " + str(path)
                    )
            for path, expected in companion_hashes.items():
                member = mapping.get(path)
                if member in by_member and by_member[member]["sha256"] != expected:
                    raise ValueError("Source companion fingerprint changed: " + path)
            for document in documents:
                member = mapping.get(str(Path(document.source_info["path"]).resolve()))
                if (
                    member
                    and document.source_info.get("sha256")
                    and by_member[member]["sha256"] != document.source_info["sha256"]
                ):
                    raise ValueError(
                        "Empreinte source différente de celle de l’import : "
                        + document.source_info["path"]
                    )
            missing = [
                path
                for path in missing
                if Path(path).is_symlink() or str(Path(path).resolve()) not in mapping
            ]
            # Refuse an incomplete cold archive before it replaces an earlier backup.
            if any(
                Path(path).resolve().is_relative_to(local)
                for path in missing
                for local in required_folders
            ):
                raise ValueError(
                    "L’archive ne contient pas toutes les sources locales ; espace conservé."
                )
            manifest = dict(
                format="fireblade-case-package",
                version=1,
                case=data,
                documents=packed,
                active=active,
                files=files,
                collections=collections,
                relocation=mapping,
                missing_sources=sorted(set(missing)),
            )
            encoded = encoded_session_json(manifest)
            if len(encoded) > MAX_MANIFEST:
                raise ValueError(f"Manifeste limité à {MAX_MANIFEST} octets")
            archive.writestr("manifest.json", encoded)
        verify_package(temporary, max_bytes=max_bytes)
        check_cancelled()
        os.replace(temporary, target)
        return dict(path=str(target), files=len(files), missing_sources=manifest["missing_sources"])
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def verify_package(source, staging=None, max_bytes=None):
    """Read back hashes and ZIP CRCs, optionally extracting into private staging."""
    max_bytes = MAX_BYTES if max_bytes is None else max_bytes
    with zipfile.ZipFile(source) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_FILES + 1 or len({i.filename.casefold() for i in infos}) != len(infos):
            raise ValueError("Archive trop grande ou entrées dupliquées")
        for info in infos:
            safe_member(info.filename)
            if stat.S_ISLNK(info.external_attr >> 16) or info.is_dir():
                raise ValueError("Liens et entrées de dossier interdits dans l’archive")
        try:
            info = archive.getinfo("manifest.json")
        except KeyError as error:
            raise ValueError("Manifeste absent de l’archive") from error
        if info.file_size > MAX_MANIFEST:
            raise ValueError(f"Manifeste limité à {MAX_MANIFEST} octets")
        manifest = json.loads(archive.read(info).decode("utf-8"))
        if (
            not isinstance(manifest, dict)
            or manifest.get("format") != "fireblade-case-package"
            or type(manifest.get("version")) is not int
            or manifest.get("version") != 1
        ):
            raise ValueError("Format d’archive de case inconnu")
        files = manifest.get("files")
        if (
            not isinstance(files, list)
            or len(files) > MAX_FILES
            or any(not isinstance(item, dict) for item in files)
        ):
            raise ValueError("Liste de fichiers invalide")
        members = {safe_member(item.get("path")) for item in files}
        if len(members) != len(files) or members != {i.filename for i in infos} - {"manifest.json"}:
            raise ValueError("Fichiers absents, dupliqués ou non déclarés")
        total = 0
        for item in files:
            check_cancelled()
            info = archive.getinfo(item["path"])
            if (
                type(item["size"]) is not int
                or info.file_size != item["size"]
                or info.file_size < 0
            ):
                raise ValueError("Taille de fichier incohérente")
            total += info.file_size
            if total > max_bytes:
                raise ValueError("Archive décompressée limitée à 64 Gio")
            if staging is not None:
                path = staging / item["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
            sha = hashlib.sha256()
            written = 0
            with (
                archive.open(info) as incoming,
                path.open("xb") if staging is not None else nullcontext() as outgoing,
            ):
                while block := incoming.read(1024 * 1024):
                    check_cancelled()
                    written += len(block)
                    if written > item["size"]:
                        raise ValueError("Fichier décompressé trop grand")
                    sha.update(block)
                    if outgoing is not None:
                        outgoing.write(block)
            if written != item["size"] or sha.hexdigest() != item["sha256"]:
                raise ValueError("Échec de vérification SHA-256 : " + item["path"])
    return manifest


def _rebind_analysis(path, mapping, expected_source=None):
    connection = connect_analysis(path)
    try:
        info = json.loads(
            connection.execute("SELECT value FROM metadata WHERE key='source'").fetchone()[0]
        )
        if expected_source is not None and info != expected_source:
            raise ValueError("Métadonnées d’analyse incohérentes")
        connection.execute(
            "UPDATE metadata SET value=? WHERE key='source'", [json.dumps(relocate(info, mapping))]
        )
        return info
    finally:
        connection.close()


def import_package(library, source, *, max_bytes=None):
    """Verify every byte before publishing a new case; never overwrite a case."""
    source = Path(source)
    library.root.mkdir(parents=True, exist_ok=True)
    created = None
    try:
        with tempfile.TemporaryDirectory(prefix=".import-", dir=library.root) as scratch:
            staging = Path(scratch)
            manifest = verify_package(source, staging, max_bytes=max_bytes)
            files = manifest["files"]
            members = {item["path"] for item in files}
            member_hashes = {item["path"]: item["sha256"] for item in files}
            _recovery_files(staging, member_hashes)
            documents = manifest.get("documents")
            if not isinstance(documents, list) or any(
                not isinstance(doc, dict) for doc in documents
            ):
                raise ValueError("Nombre d’analyses invalide")
            if len({doc["database"] for doc in documents}) != len(documents):
                raise ValueError("Analyses dupliquées dans l’archive")
            if any(type(doc.get("closed", False)) is not bool for doc in documents):
                raise ValueError("Invalid closed analysis state")
            open_count = sum(not doc.get("closed") for doc in documents)
            active = manifest["active"]
            if documents:
                _validate_active(active, open_count)
            original = manifest.get("case")
            if not isinstance(original, dict) or any(
                not isinstance(original.get(key), str)
                for key in ("name", "description", "environment", "status")
            ):
                raise ValueError("Description de case invalide dans le manifeste")
            created = library.create(
                original["name"] + " (import)"
                if len(original["name"]) <= 111
                else original["name"],
                original["description"],
                original["environment"],
                original["status"],
                display_timezone=original.get("display_timezone", "UTC"),
                hide_empty_columns=original.get("hide_empty_columns"),
                empty_column_revision=original.get("empty_column_revision"),
                hidden_columns=original.get("hidden_columns"),
            )
            destination = library.folder(created["id"])
            mapping = {}
            for old, member in manifest["relocation"].items():
                member = safe_member(member)
                if member not in members and not any(m.startswith(member + "/") for m in members):
                    raise ValueError("Référence de déplacement non déclarée")
                relocated_member = (
                    Path(*_memory_parts(PurePosixPath(member)))
                    if _recovery_storage(PurePosixPath(member))
                    else Path(member)
                )
                mapping[old] = str(destination / relocated_member)
            for child in staging.iterdir():
                shutil.move(str(child), destination / child.name)
            _restore_recovery_directory(destination)
            memory_paths = None
            memory_publications = {}
            if _restore_memory_directories(destination):
                memory_paths = _memory_collection_paths(
                    original["collections"], manifest["collections"]
                )
            # Rebind each copied database, including inactive collection outputs.
            original_infos = {}
            for path in destination.rglob("*.timeline"):
                relative = path.relative_to(destination)
                if (
                    _upload_evidence(relative)
                    or _recovery_storage(relative)
                    or relative.parts[0] in ("sources", "working")
                ):
                    continue
                original_infos[str(path)] = _rebind_analysis(path, mapping)
            from fireblade.core.ioc_results import HuntStore

            for path in (destination / "IOC-hunts").glob("*/results.sqlite"):
                store = HuntStore(path)
                try:
                    store.rebind(mapping)
                finally:
                    store.close()
            # Workspaces are JSON references; original event values stay untouched.
            collection_receipts = {
                destination / safe_member(entry["path"]) / "collection.json"
                for entry in manifest["collections"]
            }
            for path in (
                (destination / "collections").rglob("*")
                if (destination / "collections").exists()
                else []
            ):
                if (
                    path.name in ("collection.json", "disk-source.json")
                    or path.suffix == ".fireblade-session"
                ):
                    if path.stat().st_size > MAX_MANIFEST:
                        raise ValueError("Références de collecte trop volumineuses")
                    from fireblade.core.layout import write_json

                    original_report = json.loads(path.read_text(encoding="utf-8"))
                    rebound = relocate(original_report, mapping)
                    if path.name == "collection.json":
                        if memory_paths is not None and rebound.get("kind") == "memory":
                            _rebind_memory_storage(
                                rebound,
                                ("memory_results", "memory_files"),
                                memory_paths,
                                member_hashes,
                            )
                            identity = rebound.get("memory")
                            if path in collection_receipts and isinstance(identity, dict):
                                run_id, attempt = identity.get("run_id"), identity.get("attempt")
                                if isinstance(run_id, str) and type(attempt) is int:
                                    key = (run_id, attempt)
                                    if key in memory_publications:
                                        raise ValueError(
                                            "Duplicate memory publication in the package."
                                        )
                                    memory_publications[key] = rebound
                        # Unpublished worksheet grids travel in their collection under
                        # their original .duckdb name, before becoming open case tabs.
                        if (
                            path in collection_receipts
                            and original_report.get("kind") == "worksheet"
                        ):
                            for document in original_report["documents"]:
                                member = manifest["relocation"].get(document["path"])
                                if member not in members or not member.endswith(".duckdb"):
                                    continue
                                grid = destination / member
                                if (
                                    grid.parent == path.parent / "analyses"
                                    and document.get("verification", {}).get("status") == "ok"
                                ):
                                    original_infos[str(grid)] = _rebind_analysis(
                                        grid, mapping, document["source"]
                                    )
                        aliases = {
                            old: mapping.get(new, new)
                            for old, new in original_report.get("portable_relocation", {}).items()
                        }
                        aliases.update(
                            {
                                old: new
                                for old, new in mapping.items()
                                if new.lower().endswith(".timeline")
                            }
                        )
                        rebound["portable_relocation"] = aliases
                        rebound["portable_source_relocation"] = _source_relocations(
                            original_report, mapping, member_hashes, manifest["relocation"]
                        )
                    write_json(path, rebound)
            if memory_paths is not None:
                _restore_memory_runs(
                    destination, mapping, memory_paths, member_hashes, memory_publications
                )
            coverage_state = destination / "coverage-state.json"
            if coverage_state.exists():
                from fireblade.core.coverage import load_state, save_state

                save_state(coverage_state, relocate(load_state(coverage_state), mapping))
            coverage_last = destination / "coverage-last.json"
            if coverage_last.exists():
                from fireblade.core.coverage import load_report, save_report

                report = relocate(load_report(coverage_last), mapping)
                report["stale"] = True
                save_report(coverage_last, report)
            state = destination / "timeline-state.json"
            if state.exists():
                from fireblade.core.layout import write_json

                write_json(state, relocate(json.loads(state.read_text(encoding="utf-8")), mapping))
            snapshots = []
            closed = []
            for document in documents:
                member = safe_member(document["database"])
                if member not in members or not member.startswith("analyses/"):
                    raise ValueError("Analyse non déclarée")
                path = destination / member
                connection = connect_analysis(path)
                try:
                    info = json.loads(
                        connection.execute(
                            "SELECT value FROM metadata WHERE key='source'"
                        ).fetchone()[0]
                    )
                    if original_infos[str(path)] != document["source"]:
                        raise ValueError("Métadonnées d’analyse incohérentes")
                finally:
                    connection.close()
                display = document.get("web_display")
                if display is not None and not isinstance(display, dict):
                    raise ValueError("Invalid analysis display settings")
                target_tabs = closed if document.get("closed") else snapshots
                target_tabs.append(
                    AnalysisSnapshot(
                        str(path),
                        info,
                        View.from_json(json.dumps(document["view"])),
                        base64.b64decode(document["header"], validate=True),
                        display,
                    )
                )
            collections = [
                dict(path=str(destination / safe_member(c["path"])), name=c["name"])
                for c in manifest["collections"]
            ]
            for collection in collections:
                for name in ("results", "analyses"):
                    (Path(collection["path"]) / name).mkdir(parents=True, exist_ok=True)
            active_collection = (
                mapping.get(original["active_collection"])
                if original["active_collection"]
                else None
            )
            if active_collection not in [c["path"] for c in collections]:
                active_collection = None
            check_cancelled()
            from fireblade.core.layout import write_json

            write_json(destination / "package-provenance.json", manifest)
            _rebind_assistant_scopes(destination, mapping, original_infos)
            rebind_row_references(destination, manifest["relocation"])
            result = library.save(
                created["id"],
                snapshots,
                manifest["active"] if snapshots else -1,
                collections,
                active_collection,
                created["revision"],
                closed=closed,
            )
            return dict(case=result, missing_sources=manifest["missing_sources"], files=len(files))
    except BaseException:
        if created is not None:
            shutil.rmtree(library.folder(created["id"]), ignore_errors=True)
        raise
