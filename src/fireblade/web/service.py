"""HTTP-facing, read-only access to a Kogarasu case library.

Nothing here imports Qt: this module is what the container runs. The desktop
keeps its own window and its own copy of the same core calls.

A case on disk keeps the structure the desktop writes: Cases/<32 hex>/case.json,
a session file listing the analyses, and one DuckDB file per analysis. The web
service only reads that structure and never rewrites it, so a case created on
Windows opens here and the other way round.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import heapq
import io
import json
import math
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time as clock
import uuid
from collections import OrderedDict
from contextlib import ExitStack, closing, contextmanager, nullcontext, suppress
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, time
from functools import lru_cache, partial, wraps
from itertools import chain, islice
from pathlib import Path

import duckdb

from fireblade.core import case_workspace
from fireblade.core.case_destruction import case_output_path, case_outputs
from fireblade.core.catscale import unread_members
from fireblade.core.collection import (
    Collection,
    ToolPack,
    atomic_json,
    legacy_evtx_receipts,
    legacy_evtx_reviews,
    normalise_sources,
    settle_empty_runs,
)
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled, cancellation_scope, job_cancelled
from fireblade.core.investigations import InvestigationLibrary, session_counts_match
from fireblade.core.models import OPERATORS as CORE_OPERATORS
from fireblade.core.models import AnalysisSnapshot, Filter, SortKey, View
from fireblade.core.sessions import (
    MAX_SESSION_BYTES,
    collection_session_bytes,
    collection_session_payload,
    compact_view,
    encoded_session_json,
    read_session,
    read_session_payload,
    resolve_analysis_path,
    snapshots_from_payload,
)
from fireblade.core.summaries import BOOKMARK_GROUP_COLUMN, TAG_GROUP_COLUMN, group_expression
from fireblade.core.timeline import TIMELINE_GROUPS, TimelineStore, timeline_column_options
from fireblade.core.workspace_reader import WorkspaceReader
from fireblade.web import english, family_layout, grid_review, timeline_views
from fireblade.web.search_cache import SearchCache, file_identity, search_identity

# Columns the grid always shows before the analysis own columns, in display order.
META_COLUMNS = ["__row_id"]
TREE_CACHE_BYTES = 32 * 1024**2


def _tree_bytes(value):
    """Size the retained tree and its dependencies, counting shared objects once."""
    seen = set()
    total = 0

    def visit(item):
        nonlocal total
        if total > TREE_CACHE_BYTES or id(item) in seen:
            return
        seen.add(id(item))
        total += sys.getsizeof(item)
        if isinstance(item, dict):
            for key, child in item.items():
                visit(key)
                visit(child)
                if total > TREE_CACHE_BYTES:
                    break
        elif isinstance(item, (list, tuple, set)):
            for child in item:
                visit(child)
                if total > TREE_CACHE_BYTES:
                    break

    visit(value)
    return total


# The comparisons are the core's own list, never a copy of it: a filter or a rule the desktop can
# write must be one the Host accepts.
OPERATORS = {code for _label, code in CORE_OPERATORS} | {"one_of"}


class ServiceError(Exception):
    """A request the service refuses, with a message meant for a human."""


def _folder_files(root):
    """Yield path strings and sizes from the directory entries without resolving them."""
    directories = [root]
    while directories:
        directory = directories.pop()
        try:
            with os.scandir(directory) as children:
                for child in children:
                    try:
                        info = child.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if not (
                            getattr(info, "st_file_attributes", 0)
                            & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        ):
                            directories.append(child.path)
                    elif stat.S_ISREG(info.st_mode):
                        yield child.path, info.st_size
        except OSError:
            continue


def json_value(value):
    """DuckDB cells are typed; the wire is JSON."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): json_value(item) for key, item in value.items()}
    return str(value)


@contextmanager
def _progress_case_gate(gate, progress):
    waiting = not gate.acquire(blocking=False)
    if waiting:
        progress("Waiting for another action in this case…", phase="waiting")
        while not gate.acquire(timeout=0.1):
            if job_cancelled():
                raise OperationCancelled("stopped")
    try:
        if job_cancelled():
            raise OperationCancelled("stopped")
        if waiting:
            progress("Running the command…", phase="work")
        yield
    finally:
        gate.release()


def _case_operation(method=None, *, grid_read=False):
    """Keep a case's handle alive through grid rendering and lifecycle changes.

    Locks are per case, so a slow layout does not hold the service's job/status lock.
    """
    if method is None:
        return partial(_case_operation, grid_read=grid_read)

    @wraps(method)
    def guarded(self, *args, **kwargs):
        identifier = args[0] if args else kwargs.get("identifier")
        with self._lock:
            depth = getattr(self._local, "operation_depth", 0)
            if (
                self._closing
                and not depth
                and not any(
                    job.get("thread") is threading.current_thread() for job in self._jobs.values()
                )
            ):
                raise ServiceError("The service is shutting down.")
            gate = self._case_operations.setdefault(identifier, threading.RLock())
        progress = getattr(self._local, "task_progress", None) if not depth else None
        if grid_read:
            gate = self._published_grid_read(identifier, gate)
        elif progress is not None:
            gate = _progress_case_gate(gate, progress)
        with gate:
            if self._closed:
                raise ServiceError("The service is closed.")
            if progress is not None:
                # A lifecycle change may already have held the case when the
                # job registered. Validate it again after that change.
                self._require_live_case(identifier, allow_shutting_down=True)
            self._local.operation_depth = depth + 1
            with self._lock:
                self._inflight += 1
            try:
                return method(self, *args, **kwargs)
            finally:
                self._local.operation_depth = depth
                with self._lock:
                    self._inflight -= 1

    return guarded


def _case_activity(method):
    """Reserve a live case throughout a long import without blocking grid reads."""

    @wraps(method)
    def reserved(self, *args, **kwargs):
        identifier = args[0] if args else kwargs["identifier"]
        with self.case_activity(identifier):
            return method(self, *args, **kwargs)

    return reserved


class Library:
    """Case catalogue plus one open analysis at a time per (case, index)."""

    MAX_OPEN = 4
    MAX_FINISHED_JOBS = 64
    FINISHED_JOB_TTL = 24 * 3600
    SOURCE_FINGERPRINT_FIELDS = (
        "sha256",
        "size",
        "rows",
        "path",
        "sheet",
        "format",
        "parser",
        "working_path",
        "storage_format",
        "field_storage",
        "encoding",
        "encoding_override",
        "delimiter",
        "headers",
        "companions",
        "row_sources",
    )

    def __init__(
        self,
        root: str | Path,
        tools_root: str | Path | None = None,
        plugins_root: str | Path | None = None,
    ):
        self.root = Path(root).resolve()
        self.tools_root = Path(tools_root).resolve() if tools_root else None
        # Presentation profiles live outside the cases: an instance-level setting,
        # which a container must mount or lose on the next run.
        self.plugins_root = Path(plugins_root).resolve() if plugins_root else None
        self.library = InvestigationLibrary(self.root)
        from fireblade.web.import_storage import ImportStorage

        self.import_storage = ImportStorage(self.library)
        self._open: dict[tuple[str, int], Case] = {}
        self._timelines: dict[tuple, TimelineStore] = {}
        # One request at a time reads or replaces a timeline store: a build closes the stores it
        # replaces, and a request still reading one of them would meet a closed connection.
        self._timeline_lock = threading.RLock()
        self._hunters: dict = {}  # the reader of the hunt running on a case, for Interrupt
        self._temporary_dir = Path(tempfile.mkdtemp(prefix="fireblade-host-"))
        self._timeline_dir = str(self._temporary_dir / "timelines")
        Path(self._timeline_dir).mkdir()
        self._lock = threading.RLock()
        self._local = threading.local()
        self._idle = threading.Condition(self._lock)
        self._jobs: dict[str, dict] = {}
        self._case_operations: dict[str, threading.RLock] = {}
        self._layout_readers: dict[str, tuple[threading.Lock, bool]] = {}
        self._activities: dict[str, int] = {}
        self._closing = False
        self._closed = False
        self._inflight = 0
        self._downloads: dict[Path, str] = {}
        self._client_previews: dict[str, tuple] = {}
        self._search_cache = SearchCache()
        self._result_grids = OrderedDict()
        self._next_result_grid = 2**31
        self._collection_tree_cache = OrderedDict()
        self._collection_tree_bytes = 0

    def _require_live_case(self, identifier, *, allow_shutting_down=False):
        with self._lock:
            if self._closing and not allow_shutting_down:
                raise ServiceError("The service is shutting down.")
        if self.library.read(identifier).get("storage_archive"):
            raise ServiceError("Restore this archived case before starting another operation.")

    @contextmanager
    def case_activity(self, identifier):
        """Reserve the case before staging any evidence or starting a long import."""
        with self._lock:
            gate = self._case_operations.setdefault(identifier, threading.RLock())
        with gate:
            self._require_live_case(identifier)
            with self._lock:
                # Resolving the persistent case record above releases the
                # service lock. Shutdown may have started in that interval:
                # publish the reservation and the closing check atomically.
                if self._closing:
                    raise ServiceError("The service is shutting down.")
                self._activities[identifier] = self._activities.get(identifier, 0) + 1
        depth = getattr(self._local, "operation_depth", 0)
        self._local.operation_depth = depth + 1
        try:
            yield
        finally:
            self._local.operation_depth = depth
            with self._idle:
                self._activities[identifier] -= 1
                if not self._activities[identifier]:
                    del self._activities[identifier]
                self._idle.notify_all()

    def _require_idle_case(self, identifier, *, imports_only=False):
        """Called under the case gate; a worker reserves its case before it starts."""
        with self._lock:
            self._downloads = {
                path: owner for path, owner in self._downloads.items() if path.is_file()
            }
            if (
                self._activities.get(identifier)
                or any(
                    job.get("identifier") == identifier
                    and not job.get("finished")
                    and (
                        not imports_only
                        or job.get("kind") in ("import", "disk", "memory", "recovery")
                    )
                    for job in self._jobs.values()
                )
                or (not imports_only and identifier in self._downloads.values())
            ):
                raise ServiceError("This case has a running operation. Finish or stop it first.")

    def _prune_jobs_locked(self):
        now = clock.monotonic()
        finished = sorted(
            (job["finished_monotonic"], key)
            for key, job in self._jobs.items()
            if "finished_monotonic" in job
        )
        keep = set(key for _, key in finished[-self.MAX_FINISHED_JOBS :])
        for when, key in finished:
            if key not in keep or now - when > self.FINISHED_JOB_TTL:
                self._jobs.pop(key, None)

    def _launch_worker(self, job, work, name):
        worker = threading.Thread(target=work, name=name, daemon=True)
        with self._lock:
            if self._closing:
                self._jobs.pop(job["id"], None)
                raise ServiceError("The service is shutting down.")
            job["thread"] = worker
            try:
                worker.start()
            except BaseException:
                self._jobs.pop(job["id"], None)
                raise

    def _own_download(self, identifier, target):
        with self._lock:
            self._downloads[Path(target)] = identifier

    def release_download(self, target):
        with self._lock:
            self._downloads.pop(Path(target), None)

    def driver_busy(self) -> bool:
        """A case container must not be evicted while its Host still owns active work."""
        with self._lock:
            self._downloads = {
                path: owner for path, owner in self._downloads.items() if path.is_file()
            }
            return bool(
                self._closing
                or self._inflight
                or self._activities
                or self._downloads
                or any(not job.get("finished") for job in self._jobs.values())
            )

    # -- preferences -------------------------------------------------------

    PREFERENCE_DEFAULTS = {"resource_memory_mb": 0, "query_threads": 0, "parsing_threads": 0}

    def _preferences_path(self) -> Path:
        return self.root / ".fireblade-host-preferences.json"

    def preferences(self) -> dict:
        """The machine's resource choices, as the desktop's Preferences keeps them (0 is automatic)."""
        from fireblade.core import machine

        stored = {}
        try:
            stored = json.loads(self._preferences_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        if not isinstance(stored, dict):
            stored = {}
        values = {
            key: int(stored.get(key, default)) if isinstance(stored.get(key), int) else default
            for key, default in self.PREFERENCE_DEFAULTS.items()
        }
        resolved = machine.from_settings(values["parsing_threads"], values["resource_memory_mb"])
        return {
            **values,
            "auto_profiles": stored.get("auto_profiles", True) is not False,
            "automatic_memory_mb": resolved.memory_mb,
            "automatic_threads": resolved.threads,
        }

    def preferences_auto_profiles(self) -> bool:
        try:
            stored = json.loads(self._preferences_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        if not isinstance(stored, dict):
            return True
        return stored.get("auto_profiles", True) is not False

    def set_preferences(self, values: dict) -> dict:
        clean = {}
        for key, (low, high) in {
            "resource_memory_mb": (0, 16384),
            "query_threads": (0, 32),
            "parsing_threads": (0, 32),
        }.items():
            try:
                value = int((values or {}).get(key, 0))
            except (TypeError, ValueError) as exc:
                raise ServiceError(f"{key} must be a whole number.") from exc
            if not low <= value <= high:
                raise ServiceError(f"{key} must be between {low} and {high}.")
            clean[key] = value
        clean["auto_profiles"] = (values or {}).get("auto_profiles", True) is not False
        from fireblade.core.layout import write_json

        with self._lock:
            write_json(self._preferences_path(), clean)
        return self.preferences()

    def _settings(self, threads: str = "query"):
        """The engine settings the saved preferences describe: for the next analyses opened."""
        from fireblade.core import machine
        from fireblade.core.settings import Settings, available_memory_mb

        stored = self.preferences()
        wanted = stored["parsing_threads" if threads == "parsing" else "query_threads"]
        if not stored["resource_memory_mb"] and not wanted:
            if threads == "parsing":
                return Settings(threads=0)
            # Automatic should neither force a single CPU on a workstation
            # nor overcommit the four retained grid handles in a container.
            return Settings(memory_mb=max(64, min(2048, available_memory_mb() // 5)), threads=0)
        memory = stored["resource_memory_mb"] or machine.from_settings(0, 0).memory_mb
        return Settings(memory_mb=max(64, min(16384, int(memory))), threads=int(wanted))

    def _import_resources(self):
        """Describe the resources the Host process can use for its next import."""
        from fireblade.core.settings import auto_threads, available_memory_mb, cpu_threads

        settings = self._settings("parsing")
        cpu, memory = cpu_threads(), available_memory_mb()
        budget = max(64, min(settings.memory_mb, memory))
        # Each concurrent DuckDB writer needs at least 64 MiB of the chosen
        # budget. Leave at least as much RAM for its parser and the service.
        maximum = max(1, min(auto_threads(cpu), budget // 64, memory // 128))
        return replace(settings, memory_mb=budget), {
            "max_threads": maximum,
            "recommended_threads": max(1, min(budget // 128, maximum * 3 // 4)),
            "cpu_threads": cpu,
            "memory_mb": memory,
        }

    def import_capacity(self) -> dict:
        _settings, capacity = self._import_resources()
        return capacity

    def _import_settings(self, parsing_threads=None):
        settings, capacity = self._import_resources()
        maximum = capacity["max_threads"]
        if parsing_threads is None:
            return replace(settings, threads=min(settings.threads, maximum))
        if type(parsing_threads) is not int or not 1 <= parsing_threads <= maximum:
            raise ServiceError(f"Choose a whole number of import threads between 1 and {maximum}.")
        return replace(settings, threads=parsing_threads)

    # -- catalogue ---------------------------------------------------------

    def cases(self) -> dict:
        records, errors = self.library.list()
        return {
            "root": str(self.root),
            "cases": [self._summary(item) for item in records],
            "errors": list(errors),
        }

    def _summary(self, data: dict) -> dict:
        return {
            "id": data.get("id"),
            "name": data.get("name", ""),
            "description": data.get("description", ""),
            "environment": data.get("environment", ""),
            "display_timezone": data.get("display_timezone", "UTC"),
            "status": data.get("status", ""),
            "updated": data.get("updated", ""),
            "created": data.get("created", ""),
            "analysis_count": data.get("analysis_count", len(data.get("analyses") or [])),
            # The number of collections is the "Collects" column of the desktop's
            # catalogue; the list itself is only read when a case is opened.
            "collection_count": len(data.get("collections") or []),
            "recovery_needed": bool(data.get("recovery_needed")),
            # A case kept in an archive outside its folder: it is listed, and restored to be read.
            "storage_archive": bool(data.get("storage_archive")),
        }

    def case(self, identifier: str, *, include_headers: bool = True) -> dict:
        data = self.library.read(identifier)
        summary = self._summary(data)
        summary["hide_empty_columns"] = data.get("hide_empty_columns")
        summary["empty_column_revision"] = data.get("empty_column_revision", 0)
        summary["hidden_columns"] = data.get("hidden_columns", [])
        summary["analyses"] = self._analyses(data)
        # What the Artifacts tree groups by: the collection an analysis came from and its family.
        folder = self.library.folder(identifier)
        directories = [
            Path(entry.get("path") or "")
            for entry in data.get("collections") or []
            if isinstance(entry, dict) and entry.get("path")
        ]
        directories = [path if path.is_absolute() else folder / path for path in directories]
        # Report-only and older disk imports have durable receipts but were
        # omitted from the catalogue. They remain discoverable without
        # modifying the investigator's existing case merely to read it.
        directories = list(
            dict.fromkeys(
                [
                    *directories,
                    *self._local_receipt_directories(folder),
                ]
            )
        )
        summary["collections"] = [
            {"name": self._collection_key(folder, path) or path.name, "path": str(path)}
            for path in directories
        ]
        summary["collection_count"] = len(summary["collections"])
        collection_cache = {}
        family_profiles = {}
        memory_runs = {}
        memory_names = {}
        owners = {}
        for entry in summary["collections"]:
            directory = Path(entry["path"])
            key = self._collection_key(folder, directory)
            if not key:
                continue
            metadata = self._collection_tree_info(directory, key=key)
            collection_cache[key] = metadata
            if (memory := metadata["memory"]) and isinstance(run_id := memory.get("run_id"), str):
                source_id = str((memory.get("source") or {}).get("id") or metadata["name"])
                runs = memory_runs.setdefault(source_id, {})
                run = runs.setdefault(run_id, len(runs) + 1)
                name = f"{metadata['name']} · Run {run}"
                if isinstance(attempt := memory.get("attempt"), int) and attempt > 1:
                    name += f" · Attempt {attempt}"
                memory_names[key] = name
            if metadata["folders"]:
                entry["folders"] = metadata["folders"]
            owners.update(dict.fromkeys(metadata["documents"], key))
        for item in summary["analyses"]:
            if (item.get("web_display") or {}).get("session_view"):
                item["session_view"] = self._view_fields(View.from_json(json.dumps(item["view"])))
            path = Path(item["path"])
            key = owners.get(item["recorded_path"])
            if not key and path.is_relative_to(folder / "collections"):
                key = path.relative_to(folder / "collections").parts[0]
                if key not in collection_cache:
                    collection_cache[key] = self._collection_tree_info(folder / "collections" / key)
            owner = collection_cache.get(key, {})
            deleted_sources = owner.get("deleted_sources", {})
            if deleted_sources.get(item.get("source_info", {}).get("path") or item.get("source")):
                item["source_deleted"] = True
            item["collection"] = (
                {field: owner[field] for field in ("key", "name", "layout")}
                if owner
                else {"key": "", "name": "Analyses outside a collection"}
            )
            if key in memory_names:
                item["collection"]["name"] = memory_names[key]
            if isinstance(item["source_info"].get("memory"), dict):
                item["family"] = "Memory results"
                item["tree_label"] = self._label(item["source_info"], item["label"])
            else:
                item["family"] = self._family_of(item, family_profiles)
            if folders := owner.get("grid_folders", {}).get(item["recorded_path"]):
                item["tree_folders"] = folders
            action = owner.get("family_controls", {}).get(item["recorded_path"])
            if action:
                item["family_layout"] = dict(action)
                label = english.english_text(action["label"]).split(" · ", 1)[0]
                item["family"] = "Supporting files" if label == "Files" else label
            if item["family"] == "Supporting files":
                self._supporting_tree_name(item, collection_cache)
            if files := owner.get("tree_sources", {}).get(item["recorded_path"]):
                item["tree_source_files"] = [
                    {
                        **file,
                        "first_rows": list(file["first_rows"]),
                        **({"deleted": True} if deleted_sources.get(file["path"]) else {}),
                    }
                    for file in files
                ]
                # Retain the human-facing source names for ordinary tree searches too.
                item["tree_sources"] = [
                    file["label"] for file in files if not deleted_sources.get(file["path"])
                ]
            if not include_headers:
                # The grid gets its column labels with its first page of rows.
                item["source_info"] = {
                    field: value
                    for field, value in item["source_info"].items()
                    if field != "headers"
                }
        layouts = {info["layout"] for info in collection_cache.values()}
        summary["layout"] = next(iter(layouts)) if len(layouts) == 1 else None
        return summary

    @staticmethod
    def _metadata_stamp(path):
        try:
            stat = Path(path).stat()
            return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
        except OSError:
            return None

    def _collection_tree_info(self, directory: Path, *, key=None) -> dict:
        """The collection folder an analysis lives under, named after its evidence."""
        key = key or directory.name
        name = key
        report = directory / "collection.json"
        stamp = self._metadata_stamp(report)
        cache_key = directory, key
        with self._lock:
            cached = self._collection_tree_cache.get(cache_key)
        if (
            cached
            and cached[0] == stamp
            and all(self._metadata_stamp(path) == signature for path, signature in cached[1])
        ):
            with self._lock:
                if self._collection_tree_cache.get(cache_key) is cached:
                    self._collection_tree_cache.move_to_end(cache_key)
            return cached[2]
        layout = None
        supporting = {}
        family_controls = {}
        tree_sources = {}
        folders = []
        grid_folders = {}
        documents = []
        deleted_sources = {}
        dependencies = None
        memory = None
        try:
            metadata = json.loads(report.read_text(encoding="utf-8"))
            deleted_sources = {
                str(item.get("path")): True
                for item in metadata.get("files", [])
                if isinstance(item, dict) and item.get("status") == "deleted"
            }
            documents = [doc["path"] for doc in metadata.get("documents") or []]
            for document in metadata.get("raw_documents") or metadata.get("documents") or []:
                info = document.get("source") or {}
                if info.get("parser") == "Files":
                    shape = tuple(info.get("headers") or [])
                    source_name = str(info.get("label") or info.get("path") or "")
                    supporting.setdefault(shape, set()).add(source_name)
            source = (metadata.get("disk") or {}).get("source") or metadata.get("source")
            layout = metadata.get("organization")
            from fireblade.core.sparse_union import sparse

            # Unlike dense row references, sparse reference manifests are
            # independent files and can change without the receipt changing.
            manifests = {
                doc["source"]["path"]
                for doc in [
                    *(metadata.get("documents") or []),
                    *(metadata.get("split_grids") or []),
                ]
                if sparse(doc.get("source") or {})
            }
            dependencies = tuple((path, self._metadata_stamp(path)) for path in manifests)
            family_controls = family_layout.controls(metadata, key)
            folders, grid_folders, paths = family_layout.tree_folders(metadata)
            tree_sources = family_layout.tree_sources(metadata, paths)
            if layout not in ("files", "artifacts", "combined", "schemas"):
                layout = None
            if metadata.get("organization_failures"):
                originals = {doc["path"] for doc in metadata.get("raw_documents") or []}
                layout = "files" if all(path in originals for path in documents) else "mixed"
            if metadata.get("kind") == "memory":
                name = "Memory"
                identity = metadata.get("memory")
                if isinstance(identity, dict) and isinstance(image := identity.get("source"), dict):
                    memory = identity
                    filename = Path(str(image.get("name") or "").replace("\\", "/")).name
                    if filename:
                        name = f"Memory · {filename}"
            elif source:
                name = Path(str(source).replace("\\", "/")).name or key
        except (OSError, ValueError, AttributeError):
            pass
        result = {
            "key": key,
            "name": name,
            "memory": memory,
            "layout": layout,
            "supporting": supporting,
            "family_controls": family_controls,
            "tree_sources": tree_sources,
            "folders": folders,
            "grid_folders": grid_folders,
            "documents": documents,
            "deleted_sources": deleted_sources,
        }
        if (
            stamp
            and dependencies is not None
            and (
                self._metadata_stamp(report) == stamp
                and all(self._metadata_stamp(path) == signature for path, signature in dependencies)
            )
        ):
            # The raw receipt is discarded. Account for what remains in the
            # cache even when a large inventory was needed to produce the tree.
            cache_size = _tree_bytes((cache_key, stamp, dependencies, result))
            with self._lock:
                previous = self._collection_tree_cache.pop(cache_key, None)
                if previous:
                    self._collection_tree_bytes -= previous[3]
                if cache_size > TREE_CACHE_BYTES:
                    return result
                self._collection_tree_cache[cache_key] = stamp, dependencies, result, cache_size
                self._collection_tree_bytes += cache_size
                while (
                    len(self._collection_tree_cache) > 4
                    or self._collection_tree_bytes > TREE_CACHE_BYTES
                ):
                    _, removed = self._collection_tree_cache.popitem(last=False)
                    self._collection_tree_bytes -= removed[3]
        return result

    @staticmethod
    def _supporting_tree_name(item: dict, cache: dict) -> None:
        info = item.get("source_info") or {}
        if info.get("encoding_override"):
            item["tree_label"] = item["label"]
            item["tree_sources"] = [str(info.get("path") or item.get("source") or "")]
            return
        headers = list(info.get("headers") or [])
        organized = "/results/organisation-" in str(item.get("source") or "").replace("\\", "/")
        if organized:
            from fireblade.core.sparse_union import PREFIX, sparse

            headers = headers[PREFIX if sparse(info) else 3 :]
            owner = cache.get((item.get("collection") or {}).get("key"), {})
            sources = sorted(owner.get("supporting", {}).get(tuple(headers), []))
        else:
            sources = [str(info.get("label") or info.get("path") or item.get("source") or "")]
        if not sources:
            return
        names = [Path(source.replace("\\", "/")).name for source in sources]
        if organized and headers[:2] == ["Line", "Text"]:
            label = f"Text and collection logs ({len(sources)} files)"
        else:
            label = names[0] + (f" +{len(sources) - 1} files" if len(sources) > 1 else "")
        item["tree_label"] = label
        item["tree_sources"] = sources

    def _family_of(self, item: dict, profiles=None) -> str:
        """What an analysis is, as the desktop's tree names it: a recognised profile, else a family by name."""
        from fireblade.core.profiles import detect_profile

        info = item.get("source_info") or {}
        source = Path(str(info.get("path") or item.get("source") or "").replace("\\", "/"))
        raw = str(item.get("source") or "").replace("\\", "/")
        stem = source.stem
        if "/results/organisation-" in raw:
            family = str(item.get("label") or stem).split(" · ", 1)[0]
            return "Supporting files" if family == "Files" else family
        if info.get("parser") == "Files":
            return "Supporting files"
        from fireblade.core.collection_organization import ARTIFACTS

        if info.get("parser") == "Inventory":
            return "Files inventory"
        family = ARTIFACTS.get(info.get("parser"))
        if family:
            return english.english_text(family)
        if "hayabusa" in stem.casefold():
            return "Hayabusa detection"
        if stem == "Contexte EVTX":
            return "EVTX context"
        headers = tuple(info.get("headers") or [])
        if profiles is None:
            profile = detect_profile(headers)
        else:
            if headers not in profiles:
                profiles[headers] = detect_profile(headers)
            profile = profiles[headers]
        if profile is not None:
            return profile.name
        import re

        name = re.sub(r"^\d{8,14}[_ -]*", "", stem)
        for family, needles in (
            ("Windows logs", ("evtx", "eventlog")),
            ("Registry", ("registry", "regcmd", "system", "software", "ntuser")),
            ("File system", ("mft", "usn", "file", "recycle")),
            ("Execution", ("prefetch", "amcache", "shimcache", "appcompat", "pecmd")),
            ("Browsers", ("webcache", "chrome", "firefox", "history")),
            ("Linux logs", ("linux", "syslog", "auth.log", "journal")),
        ):
            if any(word in name.casefold() for word in needles):
                return family
        return name or "Other artifacts"

    def _analyses(self, data: dict, *, closed=False, include_header=False) -> list[dict]:
        """The session's analyses, with the recorded path repaired when the case moved.

        A session written on Windows stores absolute paths such as
        C:\\Users\\...\\analysis.duckdb. Once the folder is copied to Linux the
        file is there but the path is not, so the recorded path is tried first and
        the case folder is searched by file name. Nothing on disk is rewritten.
        """
        session = self.library.session_path(data)
        if not session or not Path(session).is_file():
            return []
        folder = Path(session).parent
        if Path(session).stat().st_size > MAX_SESSION_BYTES:
            raise ServiceError("The session file is too large.")
        payload = read_session_payload(session, max_bytes=MAX_SESSION_BYTES)
        if payload.get("format") != "fireblade-session" or payload.get("version") != 1:
            raise ServiceError("Unknown Kogarasu session format.")
        documents = payload.get("closed" if closed else "documents") or []
        if not isinstance(documents, list):
            raise ServiceError("Invalid Kogarasu session.")
        active = payload.get("active", 0)
        entries = []
        relocated = None
        parents = {}
        unavailable = self._unavailable_collections(folder, data)

        def candidates(name):
            # A moved Windows case can have thousands of now-absolute foreign
            # paths. Walk the case once, not once per missing analysis. Keep at
            # most two matches because any ambiguity must still be refused.
            nonlocal relocated
            if relocated is None:
                wanted = {
                    Path(str(doc["path"]).replace("\\", "/")).name
                    for doc in documents
                    if isinstance(doc, dict) and "path" in doc
                }
                relocated = {}
                for directory, _, names in os.walk(folder, followlinks=False):
                    for basename in wanted.intersection(names):
                        matches = relocated.setdefault(basename, [])
                        if len(matches) < 2:
                            candidate = Path(directory) / basename
                            if candidate.is_file() and not candidate.is_symlink():
                                matches.append(candidate)
            return relocated.get(name, [])

        for index, document in enumerate(documents):
            if not isinstance(document, dict) or "path" not in document:
                continue
            source = document.get("source") or {}
            recorded = str(document["path"])
            offline = self._unavailable_analysis(Path(recorded), unavailable)
            resolved = (
                None
                if offline
                else self._resolve_analysis(
                    folder, recorded, source, candidates=candidates, parents=parents
                )
            )
            entries.append(
                {
                    "index": index,
                    "source_info": source if isinstance(source, dict) else {},
                    "label": self._label(source, resolved or recorded),
                    "path": str(resolved or ""),
                    "recorded_path": recorded,
                    "found": resolved is not None,
                    "source": str(source.get("path", "")) if isinstance(source, dict) else "",
                    "view": document.get("view") if isinstance(document.get("view"), dict) else {},
                    "web_display": document.get("web_display"),
                    "active": index == active,
                }
            )
            if offline:
                entries[-1]["unavailable_destination"] = offline
            if include_header:
                entries[-1]["header"] = document.get("header", "")
        self._tell_apart(entries)
        return entries

    @staticmethod
    def _tell_apart(entries: list[dict]) -> None:
        """Give each analysis of one source its own name in the tree.

        A reader that writes several tables from one file (a registry hive read by RECmd, a
        database by SQLECmd, a WebCache by its containers) gives every table the name of the
        file: fifteen tabs called "SYSTEM". The analyst needs to know which table is which, and
        the reader has already said it, in the name of the file it wrote. Anything still alike
        is numbered.
        """
        counts: dict[str, int] = {}
        for entry in entries:
            counts[entry["label"]] = counts.get(entry["label"], 0) + 1
        for entry in entries:
            if counts[entry["label"]] < 2:
                continue
            info = entry["source_info"]
            if isinstance(info.get("memory"), dict):
                continue
            name = Library._output_name(info)
            # the reader's own word for a table is not what an analyst reads
            name = OUTPUT_NAMES.get(name, english.english_text(name))
            if name and name.casefold() not in entry["label"].casefold():
                entry["label"] = f"{entry['label']} — {name}"
        # Still alike: two files of one name in different folders (two scheduled tasks called
        # WiFiTask) are told apart by the folder that holds them, before any number.
        groups: dict[str, list[dict]] = {}
        for entry in entries:
            groups.setdefault(entry["label"], []).append(entry)
        for label, same in groups.items():
            if len(same) < 2 or any(isinstance(e["source_info"].get("memory"), dict) for e in same):
                continue
            parents = [
                Path(str((e["source_info"] or {}).get("path", "")).replace("\\", "/")).parent.name
                for e in same
            ]
            if all(parents) and len(set(parents)) == len(parents):
                for entry, parent in zip(same, parents, strict=True):
                    entry["label"] = f"{label} ({parent})"
        seen: dict[str, int] = {}
        for entry in entries:
            seen[entry["label"]] = seen.get(entry["label"], 0) + 1
            if seen[entry["label"]] > 1:
                entry["label"] = f"{entry['label']} ({seen[entry['label']]})"

    @staticmethod
    def _output_name(info: dict) -> str:
        """What a table is, from the file its reader wrote it to."""
        working = str(info.get("working_path", "") or "")
        if not working:
            return ""
        if info.get("parser") == "WebCache":
            try:
                with open(working, encoding="utf-8", newline="") as handle:
                    first = next(csv.DictReader(handle), None) or {}
            except (OSError, UnicodeDecodeError, csv.Error):
                first = {}
            named = first.get("WebCache_Container") or first.get("WebCache_Table")
            if named:
                return str(named)
        path = Path(working.replace("\\", "/"))
        source = Path(str(info.get("path", "")).replace("\\", "/")).stem.casefold()

        def clean(text: str) -> str:
            text = re.sub(r"^\d{12,20}_?", "", text)  # the reader's run stamp
            text = re.sub(r"_[0-9a-f]{8}-[0-9a-f-]{27}$", "", text)  # a database's id
            return text.strip("_ ")

        stem = clean(path.stem)
        if stem.casefold() == source:  # one folder per batch: the folder is the name
            stem = clean(path.parent.name) or stem
        return stem

    @staticmethod
    def _label(source, fallback) -> str:
        """The tab label the desktop would show: the source file name, not its path.

        A sheet is named after the file and the sheet: two sheets of one workbook
        are two analyses, and the tree must not show the same name twice.
        """
        if isinstance(source, dict):
            if isinstance(memory := source.get("memory"), dict):
                plugin = str(memory.get("plugin_id") or "").rsplit(".", 1)[-1]
                return str(source.get("label") or plugin or "Memory result")
            raw = str(source.get("path", "") or "")
            if raw:
                name = Path(raw.replace("\\", "/")).name
                sheet = str(source.get("sheet", "") or "")
                if name in GENERATED_NAMES:  # a file Kogarasu wrote, named in its source language
                    return GENERATED_NAMES[name]
                if name and "/results/organisation-" in raw.replace("\\", "/"):
                    # An analysis Kogarasu organised (a CatScale family): its name is the
                    # core's, in its source language. The name of a file the analyst brought
                    # is evidence and is never translated.
                    # It is a name Kogarasu chose, not a file the analyst brought: the
                    # extension of the table it was written to says nothing, so it is dropped.
                    stem = name.rpartition(".")[0]
                    name = english.english_text(stem or name)
                if name:
                    label = f"{name} — {sheet}" if sheet else name
                    table = source.get("reader_table")
                    if table and source.get("parser") == "SQLiteTables":
                        label += f" — raw table {table}"
                    elif table and source.get("reader_table_count", 0) > 1:
                        label += f" — {table}"
                    if source.get("encoding_override"):
                        label += f" · {source['encoding_override']}"
                    return label
        return Path(str(fallback).replace("\\", "/")).stem or "analysis"

    @staticmethod
    def _resolve_analysis(
        folder: Path, recorded: str, expected=None, *, candidates=None, parents=None
    ) -> Path | None:
        # A Windows session stores backslashes; on Linux they are ordinary characters,
        # not separators, so the separator is normalised before anything else.
        candidate = Path(recorded.replace("\\", "/"))
        if candidate.is_absolute() and candidate.is_file():
            return resolve_analysis_path(candidate, parents)
        if not candidate.is_absolute():
            relative = folder / candidate
            if relative.is_file():
                return resolve_analysis_path(relative, parents)
        name = candidate.name
        if not name or name in (".", ".."):
            return None
        # A moved file may be found by basename, but only the recorded source
        # metadata can establish that it is the analysis we meant to reopen.
        if not isinstance(expected, dict) or not expected.get("sha256"):
            return None
        matches = []
        for path in candidates(name) if candidates is not None else folder.rglob(name):
            if path.is_file() and not path.is_symlink():
                matches.append(path)
            if len(matches) > 1:
                break
        if len(matches) != 1:
            return None
        from fireblade.core.analysis_storage import connect_analysis

        match = matches[0].resolve()
        try:
            try:
                connection = connect_analysis(match, read_only=True)
            except duckdb.ConnectionException:
                # The Host may already have the relocated grid open. Use the
                # same connection mode but read metadata in a read-only transaction.
                connection = connect_analysis(match)
                connection.execute("BEGIN TRANSACTION READ ONLY")
            with closing(connection):
                row = connection.execute("SELECT value FROM metadata WHERE key='source'").fetchone()
                info = json.loads(row[0]) if row else {}
        except (duckdb.Error, OSError, ValueError, KeyError):
            return None
        fields = ("sha256", "size", "rows", "path", "sheet")
        return match if all(info.get(key) == expected.get(key) for key in fields) else None

    # -- attack graph ------------------------------------------------------

    def graph(self, identifier: str, navigator: bool = False) -> dict:
        """The kill-chain graph, built from the detection findings and the case record."""
        from fireblade.core import attack_graph as ag
        from fireblade.core.case_workspace import load as load_workspace

        folder = self.library.folder(identifier)
        data = self.library.read(identifier)
        groups, source = self._graph_groups(identifier, folder)
        try:
            workspace = load_workspace(folder)
        except (OSError, ValueError):
            workspace = {}
        manual = (workspace.get("graph") or {}).get("nodes") or []
        has_tags = bool(workspace.get("evidence_events") or workspace.get("row_marks"))
        if (
            not groups
            and not workspace.get("entities")
            and not manual
            and not has_tags
            and not workspace.get("iocs")
        ):
            # An empty graph is a state of the case, not a failure: the window says what to do.
            message = (
                "No finding, no entity and no free node: run a detection, "
                "declare a machine, or add a node by hand."
            )
            if navigator:
                raise ServiceError("Nothing to export: " + message[0].lower() + message[1:])
            return {"empty": True, "message": message, "nodes": [], "edges": [], "summary": {}}
        graph = ag.build(groups, workspace)
        if navigator:
            layer = ag.navigator_layer(
                graph,
                name=data.get("name") or "Kogarasu",
                description=data.get("description") or "",
                case=data.get("name") or "",
            )
            text = json.dumps(layer, ensure_ascii=False, indent=2)
            # The layer goes to the analyst, not to a folder inside the container.
            return {
                "layer": layer,
                "bytes": len(text.encode("utf-8")),
                "techniques": len(layer.get("techniques") or []),
            }
        positioned = ag.layout(graph)
        from fireblade.web import graph_evidence

        graph_evidence.build(positioned, groups, workspace, source)
        omitted_tags = grid_review.graph_tags(positioned, workspace)
        return {
            "nodes": positioned.get("nodes", []),
            "edges": positioned.get("edges", []),
            "groups": len(groups),
            "source": source,
            "tags_omitted": omitted_tags,
        }

    def _graph_groups(self, identifier: str, folder: Path) -> tuple[list, dict]:
        """The alert groups the graph is drawn from, and where they were read.

        The alert analysis of the case is preferred: its groups carry the identifiers of the
        rows behind them, so every claim of the graph can open the exact line. The detection
        output file is the fallback when no alert analysis is open; its groups then point at
        the line numbers of that file.
        """
        from fireblade.core.findings import Group

        try:
            found, _incidents, source = self._read_findings(identifier)
            if source["label"] or source["receipts"]:
                return found, {
                    "analysis": source["index"],
                    "label": source["label"],
                    "rows": source["count"],
                    "file": "",
                }
        except (ServiceError, ValueError, OSError, KeyError):
            pass
        groups = {}
        files = []
        for collection, _receipt in self._recorded_import_reports(folder)[0]:
            try:
                csv_path = self.detection_sources(identifier, collection.name)
            except (ServiceError, OSError, ValueError):
                continue
            files.append(csv_path.name)
            source = f"{collection.name}/{csv_path.name}"
            identity = self._finding_identity(folder, csv_path, {})
            with csv_path.open(encoding="utf-8-sig", errors="replace", newline="") as stream:
                reader = csv.DictReader(stream)
                for line, record in enumerate(reader, start=1):
                    host = (record.get("Computer") or "").strip()
                    title = (record.get("RuleTitle") or "").strip()
                    if not host or not title:
                        continue
                    key = hashlib.sha256(json.dumps([identity, host, title]).encode()).hexdigest()
                    group = groups.get(key)
                    if group is None:
                        groups[key] = Group(
                            key=key,
                            title=title,
                            level=(record.get("Level") or "").strip(),
                            host=host,
                            channel=(record.get("Channel") or "").strip(),
                            event_ids=((record.get("EventID") or "").strip(),),
                            tactics=(record.get("MitreTactics") or "").strip(),
                            techniques=(record.get("MitreTags") or "").strip(),
                            rule_id=(record.get("RuleID") or "").strip(),
                            rule_file=(record.get("RuleFile") or "").strip(),
                            start=None,
                            end=None,
                            count=1,
                            samples=[line],
                            source=source,
                        )
                    else:
                        group.count += 1
                        group.samples.append(line)
        return list(groups.values()), {
            "analysis": None,
            "label": f"the detection output across {len(files)} files" if len(files) > 1 else "",
            "rows": sum(group.count for group in groups.values()),
            "file": files[0] if len(files) == 1 else "",
        }

    def add_graph_node(self, identifier: str, label: str, tags=None, kind: str = "custom") -> dict:
        """Add a node the data does not carry, as the desktop's free node does.

        The node belongs to the case workspace, so it survives a reopen and is
        merged with the computed graph on the next build.
        """
        from fireblade.core.case_workspace import tag_node

        clean = (label or "").strip()
        if not clean:
            raise ServiceError("Give the node a name.")
        if isinstance(tags, str):
            tags = [item.strip() for item in tags.split(",")]
        cleaned = [str(item).strip() for item in (tags or []) if str(item).strip()]
        folder = self.library.folder(identifier)
        node_id = tag_node(folder, clean, kind=kind, tags=cleaned)
        return {"id": node_id, "label": clean, "tags": cleaned, "kind": kind}

    # -- client and mission ------------------------------------------------

    def client_info(self, identifier: str) -> dict:
        """The client and the engagement of the case, as the desktop's "Client et mission" dialog holds them."""
        from fireblade.core.case_workspace import load as load_workspace

        data = load_workspace(self.library.folder(identifier))
        return {"client": data.get("client") or {}, "engagement": data.get("engagement") or {}}

    def set_client_info(self, identifier: str, client: dict, engagement: dict) -> dict:
        """Write the client record and the engagement, validated by the workspace itself."""
        from fireblade.core import case_workspace

        folder = self.library.folder(identifier)

        def change(data):
            data["client"] = {
                key: str((client or {}).get(key) or "").strip()
                for key in ("name", "reference", "sector", "contact")
            }
            given = engagement or {}
            data["engagement"] = {
                "contract": str(given.get("contract") or "").strip(),
                "lead": str(given.get("lead") or "").strip(),
                "start": str(given.get("start") or "").strip() or None,
                "end": str(given.get("end") or "").strip() or None,
                "notes": str(given.get("notes") or "").strip(),
            }

        case_workspace.mutate(folder, change)
        return self.client_info(identifier)

    # -- Hayabusa ----------------------------------------------------------

    @_case_operation
    def run_chainsaw(self, identifier: str, progress=None) -> dict:
        from fireblade.web import chainsaw

        self._require_idle_case(identifier, imports_only=True)
        return chainsaw.run(self, identifier, progress)

    @_case_operation
    def detect(
        self, identifier: str, min_level: str = "low", progress=None, *, summary_only=False
    ) -> dict:
        """Run the detection engine over the case's verified EVTX copies.

        `Collection.reopen` restores the import record — the files, their hashes
        and the toolchain — and `analyze()` is the desktop's own run: same rule
        folder, same command, same cross-file context.
        """
        if min_level not in ("informational", "low", "medium", "high", "critical"):
            raise ServiceError("Invalid Hayabusa level.")
        self._require_idle_case(identifier, imports_only=True)
        self.library.read(identifier)
        reports, _receipts = self._recorded_import_reports(self.library.folder(identifier))
        pack = (
            ToolPack(Path(self.tools_root))
            if self.tools_root
            else ToolPack(Path(tempfile.gettempdir()) / "pack")
        )
        results = []
        usable = [
            item
            for item, report in reports
            if any("EvtxECmd" in (file.get("tools") or []) for file in report.get("files") or [])
        ]
        for position, entry in enumerate(usable, start=1):
            if progress:
                progress(f"Hayabusa · collection {position}/{len(usable)} — {entry.name}")
            self.close_case(identifier)
            collection = Collection.reopen(entry, pack)
            if progress:
                # Every parser message of the run goes through this hook: the rule
                # pack, the EVTX files, the alert count.
                collection.emit_text = progress
            has_evtx = any(
                "EvtxECmd" in (item.get("tools") or [])
                for item in collection.report.get("files") or []
            )
            if not has_evtx:
                continue
            collection.analyze(min_level, rules_base=self._rules_base())
            detection = collection.report.get("detection") or {}
            # The run imports its alerts as an analysis and saves the collection's
            # session: adding it here puts the alerts in the case's workspace, so
            # "show the alerts in the grid" has something to open.
            analysis_index = None
            try:
                self._merge_session(identifier, entry / "collection.fireblade-session")
                recorded = (detection.get("outputs") or [None])[0]
                alerts = detection.get("analysis") or (
                    recorded.get("analysis") if isinstance(recorded, dict) else None
                )
                analysis_index = self._analysis_index_of(identifier, alerts or "")
            except (OSError, ValueError, ServiceError):
                analysis_index = None
            rows = []
            total = 0
            outputs = self._detection_csvs(entry, detection)
            recorded_count = detection.get("alerts")
            if summary_only and outputs and type(recorded_count) is int and recorded_count >= 0:
                # The reader counts every validated CSV row while writing the alert analysis.
                total = recorded_count
            else:
                for path in outputs:
                    with path.open(encoding="utf-8-sig", errors="replace", newline="") as stream:
                        for record in csv.DictReader(stream):
                            # Distinct rule hits can have identical timestamps and EventIDs.
                            total += 1
                            if not summary_only and len(rows) < 2000:
                                rows.append(
                                    {
                                        key: record.get(key, "")
                                        for key in (
                                            "Timestamp",
                                            "RuleTitle",
                                            "Level",
                                            "Computer",
                                            "Channel",
                                            "EventID",
                                            "RecordID",
                                            "RuleID",
                                            "RuleFile",
                                            "MitreTactics",
                                            "MitreTags",
                                            "Details",
                                        )
                                    }
                                )
            results.append(
                {
                    "collection": entry.name,
                    "status": detection.get("status"),
                    "summary": detection.get("summary") or {},
                    "error": _english(detection.get("error")) if detection.get("error") else "",
                    "warnings": (detection.get("warnings") or [])[:20],
                    "findings": rows,
                    "total": total,
                    "count_kind": "rule_hits",
                    "analysis": analysis_index,
                    "sources": str(outputs[0]) if outputs else "",
                }
            )
        if not results:
            raise ServiceError("No import of this case carries an EVTX journal to analyse.")
        merged = [finding for item in results for finding in item["findings"]]
        return {
            "runs": results,
            "findings": merged[:2000],
            "total": sum(item["total"] for item in results),
            "count_kind": "rule_hits",
        }

    FINDING_COLUMNS = (
        ("Timestamp", "TimeCreated"),
        ("Computer", "Hostname"),
        ("EventID", "EventId"),
        ("RuleTitle",),
    )

    def _analysis_index_of(self, identifier: str, path: str | Path) -> int | None:
        """Where a document sits in the case session, or None when it is not open."""
        if not path:
            return None
        want = str(Path(str(path)))
        try:
            snapshots, _active = self._session_snapshots(identifier)
        except (OSError, ValueError):
            return None
        for position, snapshot in enumerate(snapshots):
            if str(Path(str(snapshot.path))) == want:
                return position
        return None

    @_case_operation
    def bookmark_finding(
        self, identifier: str, index: int, finding: dict, note: str | None = None
    ) -> dict:
        """Mark every row of an alert analysis that the finding names.

        The desktop marks the alerts of a finding in one gesture; this is the same
        gesture over HTTP. The match is on the fields the finding carries, so a
        rule that fired on the same event is marked once.
        """
        case = self._recorded_case(identifier, index, finding.get("recorded_path"))
        if finding.get("key"):
            with case.lock, case.operation():
                group, ids = self._finding_members(identifier, case, finding["key"], limit=100_000)
                text = (note or f"Hayabusa: {group.title}").strip()
            return self._mark_finding_rows(identifier, index, case, ids, text)
        headers = [str(name).casefold() for name in case.headers]
        filters = []
        for names in self.FINDING_COLUMNS:
            value = ""
            for name in names:
                if finding.get(name):
                    value = str(finding.get(name))
                    break
            if not value:
                continue
            column = next(
                (
                    position
                    for position, name in enumerate(headers)
                    if name in {item.casefold() for item in names}
                ),
                None,
            )
            if column is None:
                raise ServiceError(
                    "A field of this finding is not present in the selected analysis."
                )
            filters.append(Filter(column, "eq", value))
        if not filters:
            raise ServiceError("Choose an identified finding to mark.")
        view = View(filters=filters)
        label = str(finding.get("RuleTitle") or "Hayabusa finding").strip()[:120]
        text = (note or f"Hayabusa: {label}").strip()
        with case.lock:
            total = int(case.count(view))
            if total > 2000:
                raise ServiceError(
                    "The legacy finding description is too broad. Choose its exact group."
                )
            ids = [int(row[0]) for row in case.page(view, offset=0, limit=total)] if total else []
        return self._mark_finding_rows(identifier, index, case, ids, text)

    def _mark_finding_rows(self, identifier, index, case, ids, note):
        before = self._timeline_stamps_before(identifier)
        with case.lock:
            existing = case.bookmarks(ids) if ids else {}
            empty = [row for row in ids if not existing.get(row)]
            # Preserve an analyst's existing note; a group mark must not erase
            # review context attached to an individual evidence row.
            if empty:
                case.bookmark_many(empty, note, "replace")
        if ids:
            if len(ids) > 2000:
                self._invalidate_timelines(identifier)
            else:
                self._update_timeline_bookmarks(identifier, index, case, ids, before)
        return {
            "matched": len(ids),
            "marked": len(ids),
            "note": note,
            "notes_preserved": len(ids) - len(empty),
        }

    @_case_operation
    def finding_scope(self, identifier, index, key, *, recorded_path=None):
        """Return the compact exact predicate of a current finding group."""
        from fireblade.core.findings import finding_filter

        case = self._recorded_case(identifier, index, recorded_path)
        with case.lock, case.operation():
            group = self._current_finding(identifier, case, key)
            if group._group_identity is not None:
                condition = finding_filter(case, group)
            elif len(group.samples) == group.count and group.count <= 100:
                condition = Filter(-1, "one_of", json.dumps([str(row) for row in group.samples]))
            else:
                raise ServiceError("The exact rows of this legacy finding are unavailable.")
        return {
            "expression": {
                "logic": "and",
                "children": [_condition_payload(condition)],
            },
            "count": group.count,
            "recorded_path": case.review_recorded_path,
        }

    def _current_finding(self, identifier, case, key):
        identity = self._finding_identity(self.library.folder(identifier), case.path, case.info)
        groups, _count, _error = self._group_finding_analysis(case, source_identity=identity)
        group = next((item for item in groups if item.key == key), None)
        if group is None:
            raise ServiceError(
                "This finding changed. Refresh the findings before selecting its rows."
            )
        return group

    def _finding_members(self, identifier, case, key, limit):
        from fireblade.core.findings import finding_rows

        group = self._current_finding(identifier, case, key)
        if group.count > limit:
            raise ServiceError(
                f"This finding has more than {limit} rows. Inspect its samples or narrow the selection."
            )
        if group._group_identity is not None:
            ids = finding_rows(case, group, limit=limit)
        elif len(group.samples) == group.count:
            ids = list(group.samples)
        else:
            raise ServiceError("The exact rows of this finding are unavailable.")
        return group, ids

    def _row_values(self, case, row_id: int) -> dict:
        """One row of an open analysis, by the identifier the grid shows.

        The table stores the raw columns (`c0`, `c1`…) and the analysis keeps the
        displayed names beside them: the mapping is positional, never by name.
        """
        with case.lock:
            row = case.rows_by_ids([int(row_id)]).get(int(row_id))
        if row is None:
            raise ServiceError("This row does not exist in the analysis.")
        offset = 1
        values = {}
        for position, header in enumerate(case.headers):
            index = offset + position
            values[str(header)] = row[index] if index < len(row) else None
        return values

    def _collection_of(self, analysis_path: str | Path) -> Path:
        """The collection folder that wrote an analysis, two levels above it."""
        folder = Path(analysis_path).parent.parent
        if not (folder / "collection.json").is_file():
            raise ServiceError("The collection that produced this alert is not beside it.")
        return folder

    @_case_operation
    def alert_context(
        self, identifier: str, index: int, row_id: int, minutes: int = 5, *, recorded_path=None
    ) -> dict:
        """The EVTX events around an alert, built by the core's own builder.

        The desktop opens this as a new tab holding the alert's event and its
        temporal neighbours; the Host opens it as a new analysis of the case.
        """
        from fireblade.core.alert_context import build_context
        from fireblade.core.collection import Collection

        if not 1 <= int(minutes) <= 1440:
            raise ServiceError("The context window is 1 to 1440 minutes.")
        self._require_idle_case(identifier, imports_only=True)
        case = self._recorded_case(identifier, index, recorded_path)
        alert = {
            key: ("" if value is None else str(value))
            for key, value in self._row_values(case, row_id).items()
        }
        if not alert.get("Fireblade_EVTX_Source"):
            raise ServiceError("This row is not an alert: it carries no source EVTX reference.")
        folder = self._collection_of(case.path)
        pack = (
            ToolPack(Path(self.tools_root))
            if self.tools_root
            else ToolPack(Path(tempfile.gettempdir()) / "pack")
        )
        # DuckDB refuses two connections with different configurations on one file.
        self.close_case(identifier)
        collection = Collection.reopen(folder, pack)
        result = build_context(collection, alert, str(case.path), int(row_id), minutes=int(minutes))
        self._merge_session(identifier, folder / "collection.fireblade-session")
        position = self._analysis_index_of(identifier, result.get("analysis"))
        if position is None:
            raise ServiceError("The context was built but the case could not open it.")
        summary = {
            key: result[key]
            for key in (
                "rule",
                "level",
                "minutes",
                "references",
                "events",
                "truncated",
                "association",
                "machines",
                "timestamp",
            )
            if key in result
        }
        summary["analysis"] = position
        summary["recorded_path"] = self._grid_session(identifier, position)["recorded_path"]
        summary["notes"] = list(result.get("notes") or [])
        return summary

    @_case_operation
    def alert_evidence(
        self, identifier: str, index: int, row_id: int, *, recorded_path=None
    ) -> dict:
        from fireblade.web.alert_evidence import lookup

        self._assert_recorded_path(identifier, index, recorded_path)
        try:
            return lookup(self, identifier, index, row_id)
        except ValueError as exc:
            raise ServiceError(str(exc)) from exc

    def alert_source_event(
        self, identifier: str, index: int, row_id: int, *, recorded_path=None
    ) -> dict:
        """Locate the original event, retaining the existing source endpoint fields."""
        result = self.alert_evidence(identifier, index, row_id, recorded_path=recorded_path)
        source = result["source"]
        if source is None:
            raise ServiceError(result["message"])
        record = next(field for field in result["fields"] if field["key"] == "record")
        return {
            "analysis": source["analysis"],
            "recorded_path": source.get("recorded_path"),
            "row_id": source["row_id"],
            "column": record["source_column"],
            "value": record["alert"],
            "matches": 1,
            "source": source["file"],
        }

    @staticmethod
    def _detection_csvs(folder: Path, detection: dict) -> list[Path]:
        """Resolve the recorded run's outputs within its possibly relocated collection."""
        outputs = []
        for item in detection.get("outputs") or []:
            reference = item.get("csv") if isinstance(item, dict) else item
            if not reference:
                continue
            source = Path(str(reference).replace("\\", "/"))
            path = folder / "results" / source.parent.name / source.name
            if path.is_file() and path.resolve().is_relative_to(folder.resolve()):
                outputs.append(path)
        return outputs

    @staticmethod
    def _completed_detection(report: dict) -> dict | None:
        """An interrupted attempt does not supersede a completed alert document."""
        detection = report.get("detection")
        if detection is None or detection.get("status") not in ("running", "error", "cancelled"):
            return detection
        for document in reversed(report.get("documents") or []):
            source = (document.get("source") or {}).get("path") or ""
            csv_path = Path(str(source).replace("\\", "/"))
            if (
                csv_path.parent.name.startswith("hayabusa-")
                and csv_path.name == "Alertes Hayabusa.csv"
            ):
                return {"outputs": [{"csv": source, "analysis": document.get("path")}]}
        return {}

    def detection_sources(self, identifier: str, collection: str) -> Path:
        """The alert CSV a detection run wrote, for the analyst to take away."""
        root = self.library.folder(identifier)
        collection = Path(str(collection)).name
        try:
            folder = self._collection_directory(root, collection)
        except ServiceError:
            folder = root / "collections" / collection
        if not folder.is_dir():
            raise ServiceError("This collection does not exist in the case.")
        report = folder / "collection.json"
        detection = (
            self._completed_detection(json.loads(report.read_text(encoding="utf-8")))
            if report.is_file()
            else None
        )
        if detection is not None:
            outputs = self._detection_csvs(folder, detection)
            if outputs:
                return outputs[0]
        else:
            legacy = []
            for run in (folder / "results").glob("hayabusa-*"):
                for name in ("Alertes Hayabusa.csv", "hayabusa.csv"):
                    path = run / name
                    if path.is_file():
                        legacy.append(path)
                        break
            if legacy:
                return max(legacy, key=lambda path: path.stat().st_mtime_ns)
        raise ServiceError("This collection carries no Hayabusa output.")

    # -- archive and release -----------------------------------------------

    @_case_operation
    def archive_case(self, identifier: str) -> dict:
        """Pack the case into an archive outside its folder, then free the folder."""
        from fireblade.core.case_storage import archive_and_release

        self._require_idle_case(identifier)
        folder = self.library.folder(identifier)
        external = self.import_storage.attached(folder, required=True)
        extra_collections = []
        if external:
            reports, _ = self._recorded_import_reports(folder, include_legacy=False)
            extra_collections = [
                {"path": str(path), "name": self._collection_key(folder, path)}
                for path, report in reports
                if not path.is_relative_to(folder)
                and report.get("format") == "fireblade-collection"
                and report.get("version") == 1
            ]
        target = case_output_path(self.root, identifier, "archive")
        target.parent.mkdir(parents=True, exist_ok=True)
        self.close_case(identifier)
        result = archive_and_release(
            self.library,
            identifier,
            target,
            external_folders=tuple(external.items()),
            extra_collections=extra_collections,
        )
        self.import_storage.release(external.values())
        return {
            "archive": str(target),
            "bytes": target.stat().st_size,
            "removed_bytes": int(result.get("removed_bytes") or 0),
        }

    def restore_case(self, identifier: str) -> dict:
        """Re-open an archive as a new case: the archive is the retained copy, and
        the emptied folder stays as the catalogue entry that points at it."""
        from fireblade.core.case_storage import restore_archive

        if not self.library.read(identifier).get("storage_archive"):
            raise ServiceError("This case is not archived: there is nothing to restore.")
        result = restore_archive(self.library, identifier)
        case = result.get("case") or {}
        restored = self.case(case["id"]) if case.get("id") else {}
        return {
            "id": case.get("id"),
            "name": case.get("name"),
            "analyses": len(restored.get("analyses") or []),
        }

    # -- settings ----------------------------------------------------------

    def settings(self) -> dict:
        """What this instance runs with, and which readers are actually present."""
        import importlib.util

        from fireblade.core.case_workspace import ACTION_TYPES
        from fireblade.core.collection import ADDITIONAL_PARSERS, PARSERS
        from fireblade.core.themes import THEMES

        pack = ToolPack(self.tools_root) if self.tools_root else None
        readers = {}
        # The thirteen Zimmerman tools, then Kogarasu's own: the Shellbags host (a .NET dll beside
        # the others) and the WebCache reader (Python, so it is there when its library is).
        for name in (*PARSERS, *ADDITIONAL_PARSERS, "SRUM"):
            try:
                if name in ("WebCache", "SRUM"):
                    readers[name] = importlib.util.find_spec("dissect.esedb") is not None
                else:
                    readers[name] = bool(pack and pack.available(name))
            except Exception:
                readers[name] = False
        hayabusa = bool(
            pack
            and Path(self.tools_root or "") / "Hayabusa" / "hayabusa"
            and (Path(self.tools_root or "") / "Hayabusa" / "hayabusa").is_file()
        )
        edition = os.environ.get("FIREBLADE_EDITION", "host")
        return {
            "cases_root": str(self.root),
            "tools_root": str(self.tools_root or ""),
            # Where a destruction certificate goes, and whether the analyst may pick.
            # In the per-case edition the driver writes it, outside the volume: the
            # path shown is the one on the host, and it cannot be moved from here.
            "certificate_folder": (
                os.environ.get("FIREBLADE_CERTIFICATES") or str(self.root / "certificates")
            ),
            "certificate_choice": edition != "case",
            "page_size": Case.PAGE_SIZE,
            # The action types come from the core, not from the window: a list
            # written twice is a list that drifts (the window offered
            # "containment", which the core refuses).
            "action_types": list(ACTION_TYPES),
            "themes": {
                key: {"mode": preset.mode, "colors": preset.palette()}
                for key, preset in THEMES.items()
            },
            "readers": readers,
            "readers_ready": sum(1 for value in readers.values() if value),
            "hayabusa": hayabusa,
            "csv_encodings": list(self.CSV_ENCODINGS),
            "csv_delimiters": list(self.CSV_DELIMITERS),
        }

    # -- import profiles ---------------------------------------------------

    def profiles(self) -> dict:
        """The import profiles this instance recognises, plugins included."""
        from fireblade.core.profiles import all_profiles

        entries = []
        for profile in all_profiles():
            entries.append(
                {
                    "name": profile.name,
                    "signature": list(profile.signature),
                    "timestamps": list(profile.timestamp),
                    "booleans": list(profile.booleans),
                    "columns": list(profile.columns),
                }
            )
        entries.sort(key=lambda item: item["name"].casefold())
        return {"profiles": entries, "count": len(entries)}

    def _rules_base(self) -> Path:
        """Where this instance keeps the analyst's Hayabusa rule overrides."""
        return self._plugins_dir() / "hayabusa"

    def rules_inventory(self, changed_only: bool = False) -> dict:
        """Every detection rule the next run would load, with its state."""
        from fireblade.core import hayabusa_rules

        pack = self._hayabusa_rules_dir()
        base = self._rules_base()
        rows = hayabusa_rules.inventory(pack, base)
        if changed_only:
            rows = [
                row for row in rows if row.get("source") == "user" or not row.get("enabled", True)
            ]
        return {
            "rules": rows,
            "count": len(rows),
            "overrides": sum(1 for row in rows if row.get("source") == "user"),
            "disabled": sum(1 for row in rows if not row.get("enabled", True)),
            "base": str(base),
        }

    def _hayabusa_rules_dir(self) -> Path:
        if not self.tools_root:
            raise ServiceError("This instance has no tool pack: no detection rule to read.")
        return Path(self.tools_root) / "Hayabusa" / "rules"

    def rule_text(self, name: str) -> dict:
        from fireblade.core import hayabusa_rules

        text = hayabusa_rules.read_rule(self._hayabusa_rules_dir(), name, self._rules_base())
        return {"name": Path(str(name)).name, "text": text, "bytes": len(text.encode("utf-8"))}

    def create_detection_rule(self, name: str, text: str) -> dict:
        from fireblade.core import hayabusa_rules

        target = hayabusa_rules.create_rule(
            self._hayabusa_rules_dir(), name, text, self._rules_base()
        )
        return {"name": target.name, "custom": True}

    def save_rule(self, name: str, text: str) -> dict:
        """Keep an override; the delivered pack is never touched."""
        from fireblade.core import hayabusa_rules

        target = hayabusa_rules.save_rule(
            self._hayabusa_rules_dir(), name, text or "", self._rules_base()
        )
        return {"name": target.name, "path": str(target), "overridden": True}

    def reset_rule(self, name: str) -> dict:
        from fireblade.core import hayabusa_rules

        removed = hayabusa_rules.reset_rule(name, self._rules_base())
        return {"name": Path(str(name)).name, "removed": bool(removed)}

    def set_rule_enabled(self, name: str, enabled: bool) -> dict:
        from fireblade.core import hayabusa_rules

        hayabusa_rules.set_enabled(name, bool(enabled), self._rules_base())
        return {"name": Path(str(name)).name, "enabled": bool(enabled)}

    def _plugins_dir(self) -> Path:
        from fireblade.core.profile_plugins import plugin_path

        return Path(self.plugins_root) if self.plugins_root else Path(plugin_path())

    def plugins(self) -> dict:
        """The presentation plugins this instance loads, and the ones it refuses.

        A presentation plugin declares columns and their types; the source values
        stay untouched. An invalid file is listed with its reason rather than
        silently skipped, so an analyst can repair it.
        """
        from fireblade.core.profile_plugins import load_plugins

        directory = self._plugins_dir()
        loaded, errors = load_plugins(directory if directory.exists() else None)
        files = (
            sorted(path.name for path in directory.glob("*.json"))[:100]
            if directory.exists()
            else []
        )
        return {
            "directory": str(directory),
            "exists": directory.exists(),
            "plugins": loaded,
            "errors": errors,
            "files": files,
        }

    def install_plugin(self, payload: dict) -> dict:
        """Validate a presentation plugin and store it where the core will read it."""
        import hashlib

        from fireblade.core.layout import write_json
        from fireblade.core.profile_plugins import MAX_BYTES, validate_plugin

        data = validate_plugin(payload if isinstance(payload, dict) else {})
        encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_BYTES:
            raise ServiceError("A presentation plugin is limited to 2 MB.")
        directory = self._plugins_dir()
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / (
            hashlib.sha256(data["name"].encode("utf-8")).hexdigest()[:24] + ".json"
        )
        write_json(target, data)
        return {
            "name": data["name"],
            "path": str(target),
            "fields": {
                key: len(data.get(key) or [])
                for key in ("signature", "columns", "timestamp", "booleans", "transforms")
            },
        }

    @_case_operation
    def create_profile(self, identifier: str, index: int, name: str) -> dict:
        """Build a profile from an open analysis, as the desktop's dialog does.

        The signature is the first three columns, the date column is the one the
        core would guess, and every column of the analysis is kept: a profile is a
        presentation, it never rewrites a value.
        """
        clean = name.strip() if isinstance(name, str) else ""
        if not clean:
            raise ServiceError("Give the profile a name.")
        from fireblade.core.timeline import guess_time_column

        case = self._case_for(identifier, index)
        headers = list(case.headers)
        if not headers:
            raise ServiceError("This analysis has no column to describe.")
        stamp = guess_time_column(headers)
        payload = {
            "name": clean,
            "signature": headers[: min(3, len(headers))],
            "columns": headers,
            "timestamp": [headers[stamp]] if stamp is not None else [],
            "booleans": [],
            "transforms": [],
        }
        return self.install_plugin(payload)

    # -- portable case -----------------------------------------------------

    def _living_snapshots(self, identifier: str, *, closed=False) -> tuple[list, list[dict]]:
        """The case's analyses with the fingerprint their files carry today.

        A session written before the same source was imported again may retain
        its old fingerprint. The correction is reported and the actual file is
        packed. A different recorded acquisition or worksheet must be restored
        explicitly rather than silently substituted.
        """
        data = self.library.read(identifier)
        snapshots, repaired = [], []
        for entry in self._analyses(data, closed=closed, include_header=True):
            if not entry["found"]:
                raise ServiceError("An analysis is missing; restore it before exporting.")
            path = Path(entry["path"])
            try:
                case = Case(path, read_only=True)
            except (OSError, ValueError) as exc:
                raise ServiceError(f"The analysis cannot be read: {path}") from exc
            try:
                info = dict(case.info or {})
            finally:
                try:
                    case.close()
                except Exception:
                    pass
            recorded = entry.get("source_info") or {}
            # A stale fingerprint from a re-import of the same acquisition can
            # be reported and refreshed. A *different* acquisition or worksheet
            # must not inherit this tab's saved view and evidence references.
            for key in ("path", "sheet"):
                expected = recorded.get(key)
                if expected not in (None, "") and expected != info.get(key):
                    raise ServiceError(
                        "The recorded source identity changed. Restore the original source "
                        "analysis before exporting the case."
                    )
            fingerprint = ("sha256", "size", "rows")
            if recorded and any(
                str(recorded.get(key, "")) != str(info.get(key, "")) for key in fingerprint
            ):
                repaired.append(
                    {
                        "path": str(path),
                        "recorded": str(recorded.get("sha256", "")),
                        "now": str(info.get("sha256", "")),
                    }
                )
            view = View.from_json(json.dumps(entry["view"]))
            header = base64.b64decode(entry["header"], validate=True)
            snapshots.append(AnalysisSnapshot(path, info, view, header, entry["web_display"]))
        return snapshots, repaired

    @_case_operation
    def export_package(self, identifier: str, include_sources: bool = True, progress=None) -> dict:
        """Write the case as a portable .fireblade archive and hand back a URL."""
        from fireblade.core.case_package import export_package
        from fireblade.web.memory_jobs import MemoryRuns

        self._require_idle_case(identifier, imports_only=True)
        memory = MemoryRuns(self)
        memory.recover_removals(identifier)
        if progress:
            progress("Portable case · fingerprints of the analyses")
        data = self.library.read(identifier)
        folder = self.library.folder(identifier)
        external = self.import_storage.attached(folder, required=True)
        # Earlier report-only imports also have durable case-local reports.
        # Include those receipts in the portable manifest, not only in its
        # extra files, without rewriting the original case on export.
        registered = {(folder / entry["path"]).resolve() for entry in data["collections"]}
        reports, _ = self._recorded_import_reports(folder)
        publication_directories = {}
        for directory, report in reports:
            identity = report.get("memory")
            if report.get("kind") == "memory" and isinstance(identity, dict):
                run_id, attempt = identity.get("run_id"), identity.get("attempt")
                if isinstance(run_id, str) and type(attempt) is int:
                    publication_directories[(run_id, attempt)] = directory.resolve()
        pending_publications = list(memory.committed_pending_publications(identifier))
        for directory, report, _ in pending_publications:
            identity = report["memory"]
            key = (identity["run_id"], identity["attempt"])
            if publication_directories.setdefault(key, directory) != directory:
                raise ServiceError("A different collection already owns this memory publication.")
            if directory not in registered:
                reports.append((directory, report))
        for directory, report in reports:
            resolved = directory.resolve()
            if resolved not in registered and (
                report.get("status") not in ("running", "pending")
                and report.get("format") == "fireblade-collection"
                and report.get("version") == 1
            ):
                registered.add(resolved)
                data["collections"].append(
                    {"path": str(directory), "name": self._collection_key(folder, directory)}
                )
        self.library.validate(data)
        # DuckDB refuses a second connection to a file with another configuration, and the
        # grid keeps its own open: release them first, or reading the analyses below fails
        # with "Can't open a connection to same database file".
        self.close_case(identifier)
        # The snapshots come from the repaired path resolution (a case written on
        # Windows packs here even though its session stores absolute paths), and
        # from the files themselves, so a stale session cannot block the export.
        documents, repaired = self._living_snapshots(identifier)
        closed, closed_repaired = self._living_snapshots(identifier, closed=True)
        if not session_counts_match(data, documents, closed):
            raise ServiceError("The case session is incomplete. Restore it before exporting.")
        repaired.extend(closed_repaired)
        active = next(
            (position for position, entry in enumerate(self._analyses(data)) if entry["active"]),
            -1,
        )
        existing = {Path(document.path).resolve() for document in documents + closed}
        portable_memory = []
        for _, _, snapshots in pending_publications:
            for document in snapshots:
                path = Path(document.path).resolve()
                if path not in existing:
                    existing.add(path)
                    portable_memory.append(document)
        if not documents and portable_memory:
            active = 0
        # The archive is written outside the case folder: a file inside it would
        # change while it is being packed, and the packer refuses that.
        target = case_output_path(self.root, identifier, "package")
        target.parent.mkdir(parents=True, exist_ok=True)
        result = export_package(
            self.library,
            data,
            documents,
            active,
            target,
            include_sources=include_sources,
            include_case_files=True,
            closed_documents=closed,
            unregistered_documents=portable_memory,
            max_bytes=4 * 1024**4,
            external_folders=tuple(external.items()),
        )
        return {
            "name": target.name,
            "bytes": target.stat().st_size,
            "url": f"/api/cases/{identifier}/package/download",
            "repaired": repaired,
            "result": {k: str(v)[:120] for k, v in (result or {}).items()},
        }

    def package_file(self, identifier: str) -> Path:
        try:
            self.library.read(identifier)
            target = next(case_outputs(self.root, identifier, "package"), None)
        except (ValueError, OSError) as exc:
            raise ServiceError("This case package is unavailable.") from exc
        if target is None:
            raise ServiceError("No package has been exported for this case yet.")
        return target

    def import_package(self, source: str | Path) -> dict:
        """Open a .fireblade archive as a new case, every byte verified first."""
        from fireblade.core.case_package import import_package

        result = import_package(self.library, Path(source), max_bytes=4 * 1024**4)
        case = result.get("case") or {}
        # Write then read: the packer's own document list is not the case's tab
        # list (it reports 0 for a case that holds one analysis), so the count
        # comes from the case as the catalogue sees it.
        written = len(result.get("documents") or [])
        if case.get("id"):
            try:
                written = len(self.case(case["id"]).get("analyses") or [])
            except (ServiceError, OSError, ValueError, KeyError):
                pass
        return {"id": case.get("id"), "name": case.get("name"), "analyses": written}

    # -- cell notes --------------------------------------------------------

    @_case_operation
    def cell_notes(self, identifier: str, index: int, row_ids: list[int] | None = None) -> dict:
        """Cell notes grouped by row, for the page on screen or a single row."""
        case = self._case_for(identifier, index)
        with case.lock:
            notes = case.cell_notes([int(value) for value in row_ids] if row_ids else None)
        grouped: dict[str, dict[str, str]] = {}
        for (row, column), note in notes.items():
            grouped.setdefault(str(row), {})[str(column)] = note
        return {"notes": grouped}

    @_case_operation
    def cell_note(
        self,
        identifier: str,
        index: int,
        row_id: int,
        column: int,
        note: str,
        *,
        recorded_path: str | None = None,
    ) -> dict:
        case = self._recorded_case(identifier, index, recorded_path)
        clean = (note or "").strip()
        if type(row_id) is not int or not 1 <= row_id <= case.info.get("rows", 0):
            raise ServiceError("Choose an evidence row.")
        if type(column) is not int or not 0 <= column < len(case.headers):
            raise ServiceError("Choose a column in this analysis.")
        with case.lock:
            case.set_cell_note(row_id, column, clean or None)
        return {"row_id": row_id, "column": column, "note": clean}

    # -- column layout -----------------------------------------------------

    DISPLAY_VIEW = "__fireblade_display__"

    @staticmethod
    @lru_cache(maxsize=2)
    def _grid_session_fields(session: Path, signature) -> dict:
        # Case revisions name immutable sessions. Retain the grid fields only.
        if session.stat().st_size > MAX_SESSION_BYTES:
            raise ServiceError("The session file is too large.")
        payload = read_session_payload(session, max_bytes=MAX_SESSION_BYTES)
        if payload.get("format") != "fireblade-session" or payload.get("version") != 1:
            raise ServiceError("Unknown Kogarasu session format.")
        documents = payload.get("documents") or []
        if not isinstance(documents, list):
            raise ServiceError("Invalid Kogarasu session.")
        fields = {}
        for index, doc in enumerate(documents):
            if not isinstance(doc, dict) or "path" not in doc:
                continue
            layout = doc.get("web_display")
            source, view = doc.get("source"), doc.get("view")
            fields[index] = {
                "recorded_path": str(doc["path"]),
                "source": source.get("path", "") if isinstance(source, dict) else "",
                "source_info": {key: source.get(key) for key in Library.SOURCE_FINGERPRINT_FIELDS}
                if isinstance(source, dict)
                else {},
                "timestamps": (view.get("timestamp_columns") or [])
                if isinstance(view, dict)
                else [],
                "display": layout
                if isinstance(layout, dict) and layout.get("restore_id")
                else None,
            }
        return fields

    def _grid_session(self, identifier, index):
        with self._lock:
            key = (identifier, index)
            if key in self._result_grids:
                fields = self._result_grids[key]
                self._result_grids.move_to_end(key)
                return fields
        case_data = self.library.read(identifier)
        session = self.library.session_path(case_data)
        try:
            signature = self._metadata_stamp(session) if session else None
            fields = (
                self._grid_session_fields(session, signature).get(index, {}) if signature else {}
            )
        except FileNotFoundError:
            return {}
        if not fields:
            return {}
        return {**fields, "display_timezone": case_data.get("display_timezone", "UTC")}

    @contextmanager
    def _layout_copy(self, identifier, *, shared_reads=False):
        # organize reads the originals and writes only new, unpublished files.
        # Stop admitting readers and drain the last one before restoring notes
        # or changing which analysis an index refers to.
        reader = threading.Lock()
        with self._lock:
            self._layout_readers[identifier] = (reader, shared_reads)
        try:
            yield
        finally:
            with self._lock:
                del self._layout_readers[identifier]
            with reader:
                pass

    @contextmanager
    def _published_grid_read(self, identifier, gate):
        # A request can arrive before the writer has finished checkpointing.
        # Give it access when copying begins, even if it is already waiting.
        while not gate.acquire(timeout=0.1):
            with self._lock:
                window = self._layout_readers.get(identifier)
            if window is not None:
                reader, shared_reads = window
                with reader:
                    with self._lock:
                        if self._layout_readers.get(identifier) is not window:
                            continue
                    if shared_reads:
                        yield
                        return
                    with ExitStack() as handles:
                        self._local.layout_handles = handles
                        try:
                            yield
                        finally:
                            del self._local.layout_handles
                    return
        try:
            yield
        finally:
            gate.release()

    @_case_operation(grid_read=True)
    def display(self, identifier: str, index: int) -> dict:
        """Widths, hidden and pinned columns, kept in the analysis like a view."""
        case = self._case_for(identifier, index)
        return self._grid_display(case, self._grid_session(identifier, index).get("display"))

    def _grid_display(self, case, restored):
        with case.lock:
            stored = case.view(self.DISPLAY_VIEW)
        try:
            layout = json.loads(stored.header_state) if stored and stored.header_state else {}
        except ValueError:
            layout = {}
        if restored and restored["restore_id"] != layout.get("restore_id"):
            layout = dict(restored)
        if not layout:
            return {"widths": {}, "hidden": [], "pinned": [], "pinned_right": [], "order": []}
        layout.setdefault("pinned_right", [])
        layout.setdefault("order", [])
        layout["configured"] = True
        return layout

    @_case_operation
    def save_display(self, identifier: str, index: int, layout: dict) -> dict:
        case = self._recorded_case(identifier, index, layout.get("recorded_path"))
        clean = self._display_fields(layout)
        restored = self._grid_session(identifier, index).get("display")
        if restored:
            clean["restore_id"] = restored["restore_id"]
            clean["session_view"] = True
        self._save_presentation_view(
            identifier, case, self.DISPLAY_VIEW, View(header_state=json.dumps(clean))
        )
        return clean

    def _save_presentation_view(self, identifier, case, name, view):
        # A view writes to the analysis database without changing the indexed events.
        before = self._timeline_stamps_before(identifier)
        with case.lock:
            case.save_view(name, view)
        self._refresh_timeline_stamps(identifier, before, {str(case.path)})

    @staticmethod
    def _display_fields(layout: dict) -> dict:
        widths = layout.get("widths") or {}
        if not isinstance(widths, dict):
            raise ServiceError("Column widths must be an object keyed by column number.")
        hidden = [int(value) for value in layout.get("hidden") or [] if int(value) >= 0]
        empty = {int(value) for value in layout.get("hidden_empty") or [] if int(value) > 0}
        empty_column_revision = layout.get("empty_column_revision", 0)
        return {
            "widths": {
                str(key): int(value)
                for key, value in widths.items()
                if str(key).isdigit() and int(value) > 0
            },
            "hidden": hidden,
            "hidden_empty": [column for column in hidden if column in empty],
            "hide_empty": bool(layout.get("hide_empty", empty)),
            "empty_column_revision": (
                empty_column_revision
                if type(empty_column_revision) is int and empty_column_revision >= 0
                else 0
            ),
            **(
                {"hide_empty_override": layout["hide_empty_override"]}
                if type(layout.get("hide_empty_override")) is bool
                else {}
            ),
            "shown_empty": [
                int(value) for value in layout.get("shown_empty") or [] if int(value) > 0
            ],
            "pinned": [int(value) for value in layout.get("pinned") or [] if int(value) >= 0],
            "pinned_right": [
                int(value) for value in layout.get("pinned_right") or [] if int(value) >= 0
            ],
            # the order the analyst gave the columns (the desktop's "drag to reorder")
            "order": list(
                dict.fromkeys(int(value) for value in layout.get("order") or [] if int(value) >= 0)
            ),
        }

    FILTER_HISTORY_VIEW = "__fireblade_filter_history__"

    def _read_filter_history(self, identifier, fields, case):
        if scope := fields.get("filter_history_scope"):
            workspace = case_workspace.load(self.library.folder(identifier))
            histories = workspace.get("result_filter_history")
            data = histories.get(scope) if isinstance(histories, dict) else None
        else:
            with case.lock:
                view = case.view(self.FILTER_HISTORY_VIEW)
            data = json.loads(view.header_state) if view and view.header_state else None
        return (
            [
                item
                for item in data
                if isinstance(item, dict)
                and item.get("kind") in ("column", "advanced")
                and isinstance(item.get("condition"), dict)
                and isinstance(item.get("columns"), dict)
            ]
            if isinstance(data, list)
            else []
        )

    @_case_operation(grid_read=True)
    def filter_history(self, identifier, index, recorded_path):
        fields = self._assert_recorded_path(identifier, index, recorded_path)
        case = self._case_for(identifier, index, fields=fields)
        return {"filters": self._read_filter_history(identifier, fields, case)}

    def _write_filter_history(self, identifier, fields, case, history):
        if scope := fields.get("filter_history_scope"):

            def save(workspace):
                if not isinstance(workspace.get("result_filter_history"), dict):
                    workspace["result_filter_history"] = {}
                workspace["result_filter_history"][scope] = history

            case_workspace.mutate(self.library.folder(identifier), save)
        else:
            self._save_presentation_view(
                identifier, case, self.FILTER_HISTORY_VIEW, View(header_state=json.dumps(history))
            )

    @_case_operation
    def remove_filter_history(self, identifier, index, recorded_path, filter_id=None):
        fields = self._assert_recorded_path(identifier, index, recorded_path)
        case = self._case_for(identifier, index, fields=fields)
        previous = self._read_filter_history(identifier, fields, case)
        history = (
            [] if filter_id is None else [item for item in previous if item.get("id") != filter_id]
        )
        if history != previous:
            self._write_filter_history(identifier, fields, case, history)
        return {"filters": history}

    @_case_operation
    def remember_filter(self, identifier, index, recorded_path, payload):
        from fireblade.web import filter_history

        fields = self._assert_recorded_path(identifier, index, recorded_path)
        case = self._case_for(identifier, index, fields=fields)
        item = filter_history.entry(payload, column_labels(case))
        condition = item["condition"]
        if item["kind"] == "advanced":
            self._view_from(case, expression=condition)
        else:
            self._view_from(
                case, filters=[(condition["column"], condition["operator"], condition["value"])]
            )
        previous = self._read_filter_history(identifier, fields, case)
        history = filter_history.append(previous, item)
        if history is not previous:
            self._write_filter_history(identifier, fields, case, history)
        return {"filters": history}

    # -- saved views -------------------------------------------------------

    @_case_operation
    def views(self, identifier: str, index: int) -> dict:
        case = self._case_for(identifier, index)
        with case.lock:
            stored = case.views()
        return {"views": sorted(name for name in stored if not name.startswith("__fireblade_"))}

    @_case_operation
    def save_view(self, identifier: str, index: int, name: str, view: dict) -> dict:
        """Keep the grid state under a name, as the core's own View: the whole of what the grid shows.

        Search, filters, the advanced expression, the sorts with their types, groups and their
        interval, the summaries and totals, the group order and footers, bookmarks only, and the
        highlighted text — the fields the desktop's "Save the view" keeps.
        """
        clean = name.strip() if isinstance(name, str) else ""
        if not clean or len(clean) > 120:
            raise ServiceError("Invalid view name (1 to 120 characters).")
        if clean.startswith("__fireblade_"):
            raise ServiceError("This view name is reserved for Kogarasu settings.")
        case = self._recorded_case(identifier, index, (view or {}).get("recorded_path"))
        saved = self._grid_view(case, view or {})
        self._save_presentation_view(identifier, case, clean, saved)
        return {"name": clean}

    def _grid_view(self, case, fields: dict) -> View:
        saved = self._view_from(
            case,
            search=str(fields.get("search") or ""),
            sort=(int(fields["sort"]) if fields.get("sort") is not None else None),
            descending=bool(fields.get("descending")),
            sort_type=str(fields.get("sort_type") or "text"),
            filters=[
                (int(item["column"]), str(item["operator"]), str(item.get("value", "")))
                for item in fields.get("filters") or []
            ],
            bookmarks_only=bool(fields.get("bookmarks_only")),
            groups=[int(value) for value in fields.get("groups") or []],
            sorts=[
                (int(item["column"]), bool(item.get("descending")), str(item.get("kind") or "text"))
                for item in fields.get("sorts") or []
            ],
            interval=str(fields.get("interval") or ""),
            expression=fields.get("expression") or None,
            summaries=[
                (
                    int(item["column"]),
                    str(item["operation"]),
                    str(item["kind"]),
                    item.get("footer", -1),
                )
                for item in fields.get("summaries") or []
            ],
            order=str(fields.get("order") or ""),
            order_descending=fields.get("order_descending") is not False,
            order_summary=int(fields.get("order_summary") or 0),
            total_summaries=[
                (int(item["column"]), str(item["operation"]), str(item["kind"]))
                for item in fields.get("total_summaries") or []
            ],
            footer_mode=str(fields.get("footer_mode") or "hidden"),
            show_total=fields.get("show_total") is not False,
            resolve_meridiem_sort=False,
        )
        saved.highlight = str(fields.get("highlight") or "")
        return saved

    @_case_operation
    def view(self, identifier: str, index: int, name: str, *, recorded_path=None) -> dict:
        if name.startswith("__fireblade_"):
            raise ServiceError("View not found.")
        case = self._recorded_case(identifier, index, recorded_path)
        with case.lock:
            stored = case.views().get(name)
        if stored is None:
            raise ServiceError("View not found.")
        return {"name": name, **self._view_fields(stored)}

    @staticmethod
    def _view_fields(stored: View) -> dict:
        interval = next(iter((stored.group_intervals or {}).values()), "")
        return {
            "search": stored.search,
            "filters": [
                {"column": f.column, "operator": f.operator, "value": f.value}
                for f in stored.filters
            ],
            "expression": _condition_payload(stored.expression) if stored.expression else None,
            "groups": list(stored.groups),
            "interval": interval if interval != "value" else "",
            "sort": stored.sort_column,
            "descending": stored.descending,
            "sort_type": stored.sort_type,
            "sorts": [
                {"column": key.column, "descending": key.descending, "kind": key.kind}
                for key in stored.sorts
            ],
            "bookmarks_only": stored.bookmarks_only,
            "highlight": stored.highlight,
            "summaries": [
                {
                    "column": item.column,
                    "operation": item.operation,
                    "kind": item.kind,
                    "footer": item.footer_column,
                }
                for item in stored.summaries
            ],
            "total_summaries": [
                {"column": item.column, "operation": item.operation, "kind": item.kind}
                for item in stored.total_summaries
            ],
            "footer_mode": stored.group_footer_mode,
            "show_total": stored.show_total_footer,
            "order": stored.group_order if stored.group_order != "count" else "",
            "order_descending": stored.group_descending,
            "order_summary": stored.group_summary,
        }

    # -- colour rules ------------------------------------------------------

    RULES_VIEW = "__fireblade_rules__"

    @staticmethod
    def _rule_payload(rule) -> dict:
        """One rule as the grid can apply it: a single condition, and its colours."""
        condition = getattr(rule, "condition", None)
        children = list(getattr(condition, "children", None) or [])
        first = children[0] if children else None
        operator = getattr(first, "operator", "contains")
        return {
            "column": getattr(first, "column", None),
            "operator": operator,
            "value": getattr(first, "value", ""),
            "background": rule.background,
            "foreground": rule.foreground,
            "bold": bool(rule.bold),
            "target": rule.target,
            "enabled": bool(rule.enabled),
            # The grid evaluates the whole tree: a subgroup with AND / OR / NOT is
            # what makes a rule express something a single comparison cannot.
            "condition": _condition_payload(condition),
            "simple": len(children) == 1 and operator != "expression",
            # The desktop's visual formats: a colour scale, a data bar or an icon set.
            "visual": getattr(rule, "visual", "none") or "none",
            "minimum": str(getattr(rule, "minimum", "0")),
            "maximum": str(getattr(rule, "maximum", "100")),
            "bound_mode": getattr(rule, "bound_mode", "fixed") or "fixed",
            "middle_value": str(getattr(rule, "middle_value", "50")),
            "middle_mode": getattr(rule, "middle_mode", "percent") or "percent",
            "middle_color": getattr(rule, "middle_color", "#ffffbf"),
            "negative_color": getattr(rule, "negative_color", "#d64c4c"),
            "zero_based": bool(getattr(rule, "zero_based", False)),
            "icon_thresholds": [
                str(value) for value in (getattr(rule, "icon_thresholds", []) or [])
            ],
            "icon_threshold_mode": getattr(rule, "icon_threshold_mode", "percent") or "percent",
            "icon_colors": list(getattr(rule, "icon_colors", []) or []),
            "icon_set": getattr(rule, "icon_set", "circles") or "circles",
            "show_values": bool(getattr(rule, "show_values", True)),
            # The rest of the desktop's rule: the font, which parts apply, the statistic's options.
            "italic": bool(getattr(rule, "italic", False)),
            "underline": bool(getattr(rule, "underline", False)),
            "strikeout": bool(getattr(rule, "strikeout", False)),
            "font_family": str(getattr(rule, "font_family", "") or ""),
            "font_size": float(getattr(rule, "font_size", 0.0) or 0.0),
            "use_background": bool(getattr(rule, "use_background", True)),
            "use_foreground": bool(getattr(rule, "use_foreground", True)),
            "use_font": bool(getattr(rule, "use_font", True)),
            "stop_if_true": bool(getattr(rule, "stop_if_true", True)),
            "draw_axis": bool(getattr(rule, "draw_axis", True)),
            "axis_color": str(getattr(rule, "axis_color", "#777777") or "#777777"),
            "stat_percent": bool(getattr(rule, "stat_percent", False)),
            "stat_include_null": bool(getattr(rule, "stat_include_null", False)),
            "all_source_rows": bool(getattr(rule, "all_source_rows", False)),
            "statistic": getattr(rule, "statistic", "") or "",
            "stat_rank": str(getattr(rule, "stat_rank", "10") or "10"),
            "stat_ignore_case": bool(getattr(rule, "stat_ignore_case", False)),
            "value_column": getattr(rule, "value_column", None),
        }

    @_case_operation(grid_read=True)
    def rules(self, identifier: str, index: int, *, resolve: bool = True) -> dict:
        """The colour rules of this analysis, kept in its own views table.

        A rule that carries a statistic (the ten most frequent values, the ones above
        the average, the duplicates) is resolved here, once, into the values it
        selects: the grid then matches a value, not a query per row.
        """
        case = self._case_for(identifier, index)
        with case.lock:
            stored = case.view(self.RULES_VIEW)
        source = list(stored.format_rules) if stored else []
        if resolve and any(getattr(rule, "visual", "none") not in ("", "none") for rule in source):
            # A bound written as a percentage, a percentile or "the automatic one"
            # means nothing to a browser: the core resolves it over the analysis' own
            # rows, exactly as the desktop does before it paints a cell.
            from fireblade.core.visual_bounds import resolve_rules

            try:
                with case.lock, case.operation():
                    source = resolve_rules(case, View(), source)
            except (ValueError, OSError, ArithmeticError, TypeError):
                pass  # a bound that cannot be computed stays as written
        rules = []
        for rule in source:
            payload = self._rule_payload(rule)
            if resolve and payload["statistic"]:
                resolved = self._resolve_statistic(case, rule)
                if resolved is not None:
                    payload["resolved"] = resolved
            rules.append(payload)
        return {"rules": rules}

    # The desktop's visual formats, and how a numeric bound is read.
    VISUALS = ("none", "bar", "scale2", "scale3", "icon")
    BOUND_MODES = ("fixed", "auto", "percent", "percentile")
    # An icon threshold is read against the value or against the position in the scale.
    THRESHOLD_MODES = ("number", "percent", "percentile")

    STATISTICS = (
        "top",
        "bottom",
        "above_avg",
        "below_avg",
        "above_eq_avg",
        "below_eq_avg",
        "unique",
        "duplicate",
    )

    def _resolve_statistic(self, case, rule) -> dict | None:
        """What a statistic selects, computed once over the analysis' own rows."""
        statistic = getattr(rule, "statistic", "") or ""
        if statistic not in self.STATISTICS:
            return None
        column = getattr(rule, "value_column", None)
        if column is None:
            column = getattr(rule, "target", None)
        if column is None:
            # No target and no value column: the statistic speaks about the column
            # the condition itself reads.
            atoms = list(getattr(getattr(rule, "condition", None), "children", None) or [])
            column = getattr(atoms[0], "column", None) if atoms else None
        if not isinstance(column, int) or not 0 <= column < len(case.headers):
            return None
        try:
            rank = max(1, min(int(getattr(rule, "stat_rank", "10") or 10), 1000))
        except (TypeError, ValueError):
            rank = 10
        expression = case.column(column)
        with case.lock:
            try:
                if statistic in ("top", "bottom", "unique", "duplicate"):
                    having = {
                        "unique": " HAVING count(*) = 1",
                        "duplicate": " HAVING count(*) > 1",
                    }.get(statistic, "")
                    order = "count(*) DESC" if statistic in ("top", "duplicate") else "count(*) ASC"
                    rows = case.db.execute(
                        f"SELECT {expression} AS v, count(*) AS c FROM events "
                        f"GROUP BY 1{having} ORDER BY {order}, 1 LIMIT ?",
                        [rank],
                    ).fetchall()
                    values = ["" if value is None else str(value) for value, _count in rows]
                    return {"statistic": statistic, "values": values}
                rows = case.db.execute(
                    f"SELECT avg(v) FROM (SELECT TRY_CAST({expression} AS DOUBLE) v FROM events) "
                    "WHERE isfinite(v)"
                ).fetchone()
                average = rows[0] if rows else None
                if average is None or not math.isfinite(average):
                    return None
                compare = "ge" if statistic in ("above_avg", "above_eq_avg") else "le"
                return {
                    "statistic": statistic,
                    "threshold": float(average),
                    "compare": compare,
                    "strict": statistic in ("above_avg", "below_avg"),
                }
            except (OSError, ValueError, TypeError):
                return None

    # -- global colour rules ----------------------------------------------

    def _global_rules_path(self) -> Path:
        """The file the desktop keeps beside its profile, kept on the volume here."""
        return self._plugins_dir() / "global-rules.json"

    def _global_rules_flag_path(self) -> Path:
        return self._plugins_dir() / "global-rules.enabled.json"

    def _global_rules_book(self):
        """The book, and the store that read it: saving goes through the same one,
        so the store's own guard against overwriting a hand-edited file holds."""
        from fireblade.core.rule_store import RuleBook, RuleStore

        store = RuleStore(self._global_rules_path())
        if not self._global_rules_path().is_file():
            return RuleBook(), None, store
        try:
            return store.load(), None, store
        except (OSError, ValueError, KeyError) as exc:
            return RuleBook(), str(exc), store

    def _global_rules_enabled(self) -> bool:
        import json as _json

        flag = self._global_rules_flag_path()
        if flag.is_file():
            try:
                return bool(_json.loads(flag.read_text(encoding="utf-8")).get("enabled", True))
            except (OSError, ValueError, AttributeError):
                return True
        return True

    @_case_operation
    def global_rules(self, identifier: str | None = None, index: int | None = None) -> dict:
        """The rules that follow the analyst from one analysis to the next."""
        book, error, _store = self._global_rules_book()
        enabled = self._global_rules_enabled()
        applied, skipped, headers, effective = 0, [], [], []
        if identifier is not None and index is not None and book.rules:
            case = self._case_for(identifier, index)
            with case.lock:
                headers = list(case.headers)
            adapted, skipped = book.adapt(headers)
            applied = sum(1 for rule in adapted if rule.enabled)
            effective = [self._rule_payload(rule) for rule in adapted if rule.enabled]
        return {
            "path": str(self._global_rules_path()),
            "enabled": enabled,
            "stored": len(book.rules),
            "applied": applied,
            "rules": self._book_payload(book),
            "book_headers": list(book.headers),
            "effective": effective,
            "skipped": list(skipped),
            "error": error,
            "case_headers": headers,
        }

    @staticmethod
    def _book_payload(book) -> list:
        """The book as its editor needs it: named columns, in the book's own order."""
        rules = []
        for number, rule in enumerate(book.rules, 1):
            payload = Library._rule_payload(rule)
            column, target = payload.get("column"), payload.get("target")

            def name_of(value):
                return (
                    book.headers[value]
                    if isinstance(value, int) and 0 <= value < len(book.headers)
                    else None
                )

            payload["column_name"] = name_of(column)
            payload["target_name"] = name_of(target)
            payload["number"] = number
            rules.append(payload)
        return rules

    def save_global_rules(self, rules: list, headers: list | None = None) -> dict:
        """Replace the shared book; a column absent from an analysis skips that rule."""
        from fireblade.core.rule_store import RuleBook

        book, _error, store = self._global_rules_book()
        names = list(book.headers)
        for name in headers or []:
            if (
                isinstance(name, str)
                and name
                and name.casefold() not in {item.casefold() for item in names}
            ):
                names.append(name)
        cleaned = []

        def named(value):
            if not isinstance(value, str) or not value:
                return value
            position = next(
                (i for i, name in enumerate(names) if name.casefold() == value.casefold()), None
            )
            if position is None:
                position = len(names)
                names.append(value)
            return position

        for item in rules or []:
            column = named(item.get("column"))
            tree = item.get("condition")
            nested = isinstance(tree, dict) and "children" in tree
            if not (column is None and nested) and (
                type(column) is not int or not 0 <= column < len(names)
            ):
                raise ServiceError("A global rule must name a column of the rules book.")
            target = named(item.get("target"))
            cleaned.append(
                self._format_rule(item, column, target if isinstance(target, int) else None)
            )
        fresh = RuleBook(names, cleaned, dict(book.functions))
        store.save(fresh)
        return {"saved": len(fresh.rules), "path": str(self._global_rules_path())}

    def set_global_rules_enabled(self, enabled: bool) -> dict:
        import json as _json

        path = self._global_rules_flag_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_json.dumps({"enabled": bool(enabled)}), encoding="utf-8")
        return {"enabled": bool(enabled)}

    def global_rules_file(self) -> bytes:
        """The very file the desktop imports, so the two editions exchange it."""
        book, error, _store = self._global_rules_book()
        if error:
            raise ServiceError(f"The global rules are unreadable: {error}")
        return book.to_bytes()

    def import_global_rules(self, data: bytes) -> dict:
        from fireblade.core.rule_store import RuleBook, RuleStore

        book = RuleBook.from_bytes(data)
        RuleStore(self._global_rules_path()).replace(book)
        return {"imported": len(book.rules), "columns": len(book.headers)}

    def _format_rule(self, item: dict, column, target):
        """One rule of the window as the core's FormatRule: the colours, the visual format and the
        statistic travel with it, whether the rule is the analysis' own or the shared book's."""
        from fireblade.core.models import Filter, FilterGroup, FormatRule

        operator = item.get("operator", "contains")
        if operator not in OPERATORS:
            raise ServiceError(f"Unknown rule operator: {operator}")
        statistic = str(item.get("statistic") or "")
        if statistic and statistic not in self.STATISTICS:
            raise ServiceError(f"Unknown rule statistic: {statistic}")
        value_column = item.get("value_column")
        if value_column is not None and (not isinstance(value_column, int) or value_column < 0):
            raise ServiceError("Invalid statistic column.")
        visual = str(item.get("visual") or "none")
        if visual not in self.VISUALS:
            raise ServiceError(f"Unknown rule visual: {visual}")
        bound_mode = str(item.get("bound_mode") or "fixed")
        if bound_mode not in self.BOUND_MODES:
            raise ServiceError(f"Unknown bound mode: {bound_mode}")
        middle_mode = str(item.get("middle_mode") or "percent")
        if middle_mode not in self.BOUND_MODES:
            raise ServiceError(f"Unknown middle mode: {middle_mode}")
        threshold_mode = str(item.get("icon_threshold_mode") or "percent")
        if threshold_mode not in self.THRESHOLD_MODES:
            raise ServiceError(f"Unknown icon threshold mode: {threshold_mode}")
        # A tree wins over the flat fields: the desktop writes one, and a rule it wrote must come
        # back unchanged (the analysis rules and the shared book both go through here).
        tree = item.get("condition")
        if isinstance(tree, dict) and "children" in tree:
            from fireblade.core.models import condition_from_dict

            try:
                condition = condition_from_dict(tree)
            except (ValueError, TypeError) as exc:
                raise ServiceError(f"Invalid rule condition: {exc}") from exc
            if not isinstance(condition, FilterGroup):
                condition = FilterGroup("and", [condition])
        else:
            condition = FilterGroup("and", [Filter(column, operator, str(item.get("value", "")))])
        # A visual format and a statistic read one column: the rule's own, unless it names another.
        if (visual != "none" or statistic) and value_column is None and target is None:
            value_column = column
        # The core wants three to five icon colours and one image slot for each; a rule that names
        # none keeps the default set.
        colours = [str(value) for value in (item.get("icon_colors") or [])]
        icons = {"icon_colors": colours, "icon_images": [""] * len(colours)} if colours else {}
        return FormatRule(
            condition=condition,
            background=str(item.get("background") or "#fce2e2"),
            foreground=str(item.get("foreground") or "#202020"),
            bold=bool(item.get("bold")),
            target=target,
            enabled=bool(item.get("enabled", True)),
            statistic=statistic,
            stat_rank=str(item.get("stat_rank") or "10"),
            stat_ignore_case=bool(item.get("stat_ignore_case")),
            value_column=value_column,
            visual=visual,
            minimum=str(item.get("minimum") or "0"),
            maximum=str(item.get("maximum") or "100"),
            bound_mode=bound_mode,
            middle_value=str(item.get("middle_value") or "50"),
            middle_mode=middle_mode,
            middle_color=str(item.get("middle_color") or "#ffffbf"),
            negative_color=str(item.get("negative_color") or "#d64c4c"),
            zero_based=bool(item.get("zero_based")),
            icon_thresholds=[str(value) for value in (item.get("icon_thresholds") or [])],
            icon_threshold_mode=threshold_mode,
            icon_set=str(item.get("icon_set") or "circles"),
            show_values=bool(item.get("show_values", True)),
            italic=bool(item.get("italic")),
            underline=bool(item.get("underline")),
            strikeout=bool(item.get("strikeout")),
            font_family=str(item.get("font_family") or "")[:120],
            font_size=max(0.0, min(72.0, float(item.get("font_size") or 0.0))),
            use_background=item.get("use_background", True) is not False,
            use_foreground=item.get("use_foreground", True) is not False,
            use_font=item.get("use_font", True) is not False,
            stop_if_true=item.get("stop_if_true", True) is not False,
            draw_axis=item.get("draw_axis", True) is not False,
            axis_color=str(item.get("axis_color") or "#777777"),
            stat_percent=bool(item.get("stat_percent")),
            stat_include_null=bool(item.get("stat_include_null")),
            all_source_rows=bool(item.get("all_source_rows")),
            **icons,
        )

    @_case_operation
    def save_rules(
        self, identifier: str, index: int, rules: list, *, recorded_path: str | None = None
    ) -> dict:
        """Store the rules with the core's own FormatRule/FilterGroup objects."""
        if rules is not None and (
            not isinstance(rules, list) or any(not isinstance(item, dict) for item in rules)
        ):
            raise ServiceError("Colour rules must be a list of rule objects.")
        cleaned = []
        for item in rules or []:
            column = item.get("column")
            tree = item.get("condition")
            nested = isinstance(tree, dict) and "children" in tree
            if not (column is None and nested) and (type(column) is not int or column < 0):
                raise ServiceError("Invalid rule column.")
            cleaned.append(self._format_rule(item, column, item.get("target")))
        case = self._recorded_case(identifier, index, recorded_path)
        view = View(format_rules=cleaned)
        self._save_presentation_view(identifier, case, self.RULES_VIEW, view)
        return {"rules": rules, "saved": len(cleaned)}

    # -- process pivot -----------------------------------------------------

    @_case_operation
    def process_lineage(
        self, identifier: str, *, progress, analysis=None, recorded_path=None, **options
    ) -> dict:
        from fireblade.web import process_lineage

        if recorded_path is not None:
            self._assert_recorded_path(identifier, analysis, recorded_path)
        return process_lineage.build(
            self, identifier, progress=progress, analysis=analysis, **options
        )

    @_case_operation
    def pivot(self, identifier: str, index: int, row_id: int, *, recorded_path=None) -> dict:
        """What launched this process: the anchor the desktop derives from one row,
        then the events around it across the case.

        The anchor is read by column name, then by what the value looks like, and
        nothing is concluded: the rows come back, the reading stays the analyst's.
        """
        from fireblade.core.pivot import anchor_of

        case = self._recorded_case(identifier, index, recorded_path)
        with case.lock:
            rows = case.rows_by_ids([int(row_id)])
            headers = list(case.headers)
        values = None
        if rows:
            row = rows.get(int(row_id)) or next(iter(rows.values()))
            values = list(row[1:]) if len(row) == len(headers) + 1 else list(row)
        anchor = anchor_of(headers, values) if values else None
        # EvtxECmd also fills a generic Payload column: a JSON blob is not a
        # process, and searching it would return noise. The pivot is offered only
        # when the row really names one.
        if anchor and str(anchor.get("token", "")).lstrip().startswith(("{", "[")):
            anchor = None
        if not anchor and values:
            # EvtxECmd keeps the process in PayloadData1..6 rather than in a named
            # column: the first value that looks like an executable names it.
            for value in values:
                text = str(value or "")
                found = re.search(r"[A-Za-z]:\\[^\"<>|\r\n]{1,240}?\.exe", text) or re.search(
                    r"\b[\w.-]{1,80}\.exe\b", text, re.I
                )
                if not found:
                    continue
                raw = found.group(0)
                name = re.split(r"[\\/]", raw)[-1]
                moment = ""
                host = ""
                for index, column in enumerate(headers):
                    lowered = column.lower()
                    if not moment and lowered in ("timecreated", "timestamp", "date", "datetime"):
                        moment = str(values[index] or "")
                    if not host and lowered in ("computer", "computername", "hostname"):
                        host = str(values[index] or "")
                anchor = {
                    "token": name,
                    "host": host,
                    "parent": "",
                    "moment": moment,
                    "process": name,
                    "command": text[:400],
                }
                break
        if not anchor:
            raise ServiceError("This row names neither a process nor a command to look for.")
        matches = []
        for entry in self._analyses(self.library.read(identifier)):
            if not entry["found"]:
                continue
            other = self._case_for(identifier, entry["index"], entry)
            with other.lock:
                columns = list(other.headers)
                process_index = next(
                    (
                        i
                        for i, name in enumerate(columns)
                        if name.lower()
                        in (
                            "image",
                            "newprocessname",
                            "processname",
                            "parentprocessname",
                            "creatorprocessname",
                        )
                    ),
                    None,
                )
                search_view = View(search=anchor["token"])
                found = other.page(search_view, offset=0, limit=200)
                for row in found:
                    pieces = row[1:]
                    moment = (
                        str(pieces[process_index])
                        if process_index is not None and process_index < len(pieces)
                        else ""
                    )
                    matches.append(
                        {
                            "analysis": entry["label"],
                            "row_id": json_value(row[0]),
                            "cells": [json_value(value) for value in pieces],
                        }
                    )
        return {"anchor": anchor, "matches": matches[:200], "total": len(matches)}

    # -- derived columns ---------------------------------------------------

    @_case_operation
    def add_derived(self, identifier: str, index: int, definition: dict) -> dict:
        """Add a computed column the way the desktop does: a validated definition,
        compiled to SQL over the raw rows, stored in the analysis itself."""
        from fireblade.core.derived import validate_definition

        case = self._case_for(identifier, index)
        definition = dict(definition or {})
        if isinstance(definition.get("expression"), str):
            definition["expression"] = raw_expression(case, definition["expression"])
        if isinstance(definition.get("columns"), list):
            definition["columns"] = [
                raw_name(case, name) if isinstance(name, str) else name
                for name in definition["columns"]
            ]
        clean = validate_definition(definition)
        with case.lock:
            case.add_derived_columns([clean])
        self._search_cache.invalidate_case(identifier)
        self._invalidate_timelines(identifier)
        return {"columns": META_COLUMNS + column_labels(case), "added": clean.get("name")}

    def derived_options(self) -> dict:
        """What the derived-column window offers: the core's date formats and the time zones it
        knows by name (the dialog of the desktop reads the same two tables)."""
        from fireblade.core.derived import FORMATS
        from fireblade.core.windows_zones import WINDOWS_ZONES

        return {
            "formats": [
                {"code": code, "label": english.english_text(label)}
                for code, label in FORMATS.items()
            ],
            "zones": ["UTC", "Europe/Paris", *sorted(WINDOWS_ZONES)],
        }

    @_case_operation
    def derived_columns(self, identifier: str, index: int) -> dict:
        case = self._case_for(identifier, index)
        with case.lock:
            return {
                "derived": list(getattr(case, "derived", []) or []),
                "columns": META_COLUMNS + column_labels(case),
            }

    # -- import history ----------------------------------------------------

    def import_directory_tree(self, identifier, collections):
        from fireblade.web.import_tree import directory_tree

        if (
            not isinstance(collections, list)
            or not 1 <= len(collections) <= 1000
            or any(not isinstance(key, str) or not key or len(key) > 250 for key in collections)
        ):
            raise ServiceError("Choose one or more imports in this case.")
        folder = self.library.folder(identifier)
        trees = []
        for key in dict.fromkeys(collections):
            _, report = self._collection_report(folder, key)
            files = (
                entry
                for entry in report.get("files", [])
                if isinstance(entry, dict)
                and isinstance(entry.get("path"), str)
                and entry["path"]
                and not self._generated_import_file(entry)
            )
            trees.append({"nodes": directory_tree(report, files, self._archive_members)})
        return {"trees": trees}

    @staticmethod
    def _archive_members(item):
        for run in item.get("runs") or ():
            for key in ("catscale", "linux_logs"):
                yield from (run.get(key) or {}).get("members") or ()

    @staticmethod
    def _generated_import_file(item: dict) -> bool:
        # Older receipts already distinguish this derived inventory by its
        # family and work-directory path, but did not carry an explicit flag.
        return bool(
            item.get("generated")
            or (
                item.get("family") == "Files inventory"
                and "/results/inventory/" in str(item.get("path") or "").replace("\\", "/")
            )
        )

    @staticmethod
    def _import_output_info(item: dict) -> dict:
        analyses = {
            output["analysis"]
            for run in item.get("runs") or []
            for output in run.get("outputs") or []
            if output.get("analysis")
        }
        count = len(analyses)
        members = list(Library._archive_members(item))
        return {
            "output_count": count,
            "outputs": ("1 analysis" if count == 1 else f"{count} analyses") if count else "",
            "member_count": len(members),
        }

    def collection_members(
        self, identifier, collection, path, *, offset=0, limit=200, search="", unread=False
    ):
        """Page through virtual archive members; never treat their labels as disk paths."""
        _, report = self._collection_report(self.library.folder(identifier), collection)
        entry = next((item for item in report.get("files") or () if item.get("path") == path), None)
        if entry is None:
            raise ServiceError("This file is not in the collection report.")
        term = search.casefold().strip()
        counts = {}
        matches = []
        for member in self._archive_members(entry):
            status = member.get("status", "unknown")
            counts[status] = counts.get(status, 0) + 1
            if unread and status not in ("error", "skipped", "unsupported", "partial", "pending"):
                continue
            if (
                term
                and term
                not in " ".join(
                    str(member.get(key, "")) for key in ("path", "kind", "status", "reason")
                ).casefold()
            ):
                continue
            matches.append(member)
        offset = max(0, int(offset))
        limit = max(1, min(200, int(limit)))
        page = []
        for member in matches[offset : offset + limit]:
            item = {
                key: member[key]
                for key in (
                    "path",
                    "status",
                    "kind",
                    "rows",
                    "raw_rows",
                    "size",
                    "stored_size",
                    "sha256",
                )
                if key in member
            }
            item["reason"] = _english(member.get("reason") or member.get("note") or "")
            page.append(item)
        return {
            "members": page,
            "total": len(matches),
            "counts": counts,
            "offset": offset,
            "limit": limit,
        }

    def _collection_key(self, folder, directory):
        """A unique, case-local key for ordinary and disk collection receipts."""
        directory = Path(directory)
        try:
            absolute = directory.absolute()
            root = Path(folder).absolute()
            if not absolute.is_relative_to(root):
                root = next(
                    (
                        area
                        for area in self.import_storage.attached(root).values()
                        if absolute.is_relative_to(area)
                    ),
                    root,
                )
            relative = absolute.relative_to(root)
            if (
                directory.is_symlink()
                or directory.resolve().relative_to(root.resolve()) != relative
            ):
                return ""
        except (OSError, ValueError):
            return ""
        parts = relative.parts
        if len(parts) == 2 and parts[0] == "collections":
            return parts[1]
        if len(parts) == 2 and parts[0] == "Collectes":
            return "desktop-collection-" + parts[1]
        if len(parts) == 3 and parts[0] == "Disks" and parts[2] == "collection":
            return "disk-" + parts[1]
        if len(parts) == 3 and parts[0] == "Disques" and parts[2] == "collection":
            return "desktop-disk-" + parts[1]
        return ""

    def _local_receipt_directories(self, folder):
        """Host and Desktop's durable case-relative work directories."""
        for directory, pattern in (
            ("collections", "import-*"),
            ("collections", "table-*"),
            ("Disks", "*/collection"),
            ("Collectes", "*"),
            ("Disques", "*/collection"),
        ):
            for path in sorted((folder / directory).glob(pattern)):
                if self._collection_key(folder, path) and (path / "collection.json").is_file():
                    yield path
        for area in self.import_storage.attached(folder).values():
            for pattern in ("import-*", "table-*"):
                for path in sorted((area / "collections").glob(pattern)):
                    if self._collection_key(folder, path) and (path / "collection.json").is_file():
                        yield path

    def _collection_directory(self, folder, key):
        key = str(key)
        if not key or Path(key).name != key or key in (".", ".."):
            raise ServiceError("This collection is not in the case.")
        candidates = [folder / "collections" / key]
        if key.startswith("disk-"):
            candidates.append(folder / "Disks" / key.removeprefix("disk-") / "collection")
        if key.startswith("desktop-collection-"):
            candidates.append(folder / "Collectes" / key.removeprefix("desktop-collection-"))
        if key.startswith("desktop-disk-"):
            candidates.append(folder / "Disques" / key.removeprefix("desktop-disk-") / "collection")
        candidates.extend(
            area / "collections" / key for area in self.import_storage.attached(folder).values()
        )
        for directory in candidates:
            if (
                self._collection_key(folder, directory) == key
                and (directory / "collection.json").is_file()
            ):
                return directory
        # A registered import may still be in the catalogue while its drive is away.
        recorded = self.library.read(folder.name).get("collections", ())
        if any(
            item.get("name") == key and not (folder / item["path"]).is_relative_to(folder)
            for item in recorded
        ):
            try:
                self.import_storage.attached(folder, required=True)
            except (OSError, ValueError) as exc:
                raise ServiceError(str(exc)) from exc
        raise ServiceError("This collection is not in the case.")

    def _recorded_import_directories(self, folder):
        registered = self.library.read(folder.name).get("collections") or []
        directories = set(self._local_receipt_directories(folder))
        for entry in registered:
            candidate = Path(entry.get("path") or "")
            if not candidate.is_absolute():
                candidate = folder / candidate
            if self._collection_key(folder, candidate):
                directories.add(candidate)
        return directories

    def _recorded_import_reports(self, folder, selected="", *, include_legacy=True):
        """Case-local receipts only, before any presentation-only repairs."""
        directories = self._recorded_import_directories(folder)
        if selected:
            with suppress(ServiceError):
                directories.add(self._collection_directory(folder, selected))
        reports = []
        for directory in sorted(directories):
            if not self._collection_key(folder, directory):
                continue
            try:
                payload = json.loads((directory / "collection.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(payload, dict):
                reports.append((directory, payload))
        receipts = legacy_evtx_receipts(payload for _, payload in reports) if include_legacy else {}
        return reports, receipts

    def imports(
        self, identifier: str, *, reader_details: bool = False, inventory: bool = False
    ) -> dict:
        """Every import of the case, file by file, with its verdict and its reason.

        This is the desktop's Imports panel: an analyst who sees a folder half
        read must be able to say which file was not, and why.
        """
        folder = self.library.folder(identifier)
        collections = []
        running = self._running_imports()
        with self._lock:
            active_import = bool(self._activities.get(identifier)) or any(
                job.get("identifier") == identifier
                and not job.get("finished")
                and job.get("kind") in ("import", "disk", "memory")
                for job in self._jobs.values()
            )
        reports, receipts = self._recorded_import_reports(folder)
        for entry, data in reports:
            legacy_reviews = legacy_evtx_reviews(data, receipts)
            settle_empty_runs(data)
            files = []
            for item in data.get("files") or []:
                files.append(
                    {
                        # a member of an archive is named by the archive it came out of
                        "name": item.get("label") or Path(str(item.get("path", ""))).name,
                        "path": str(item.get("path", "")),
                        "status": str(item.get("status", "")),
                        # the reason is the engine's sentence, never the analyst's evidence
                        "reason": english.english_text(
                            str(item.get("reason") or item.get("error") or "")
                        ),
                        "tools": list(item.get("tools") or []),
                        **({"sheet": str(item["sheet"])} if item.get("sheet") else {}),
                        **({"generated": True} if self._generated_import_file(item) else {}),
                        **self._import_output_info(item),
                        **legacy_reviews.get(str(item.get("path", "")), {}),
                    }
                )
                if inventory:
                    files[-1].update(
                        sha256=item.get("sha256") or "", ignored=bool(item.get("ignored"))
                    )
                if reader_details:
                    # Qualification needs the independent reader dispositions,
                    # not just the aggregated status of a partially read file.
                    # Do not return the raw command line, logs or output paths.
                    files[-1].update(
                        sha256=str(item.get("sha256") or ""),
                        runs=[
                            {
                                "tool": str(run.get("tool") or ""),
                                "status": str(run.get("status") or ""),
                                "reason": english.english_text(str(run.get("reason") or ""))[:500],
                                "error": english.english_text(str(run.get("error") or ""))[:500],
                                "exit_error": english.english_text(
                                    str(run.get("exit_error") or "")
                                )[:500],
                                "warnings": [
                                    english.english_text(str(warning))[:500]
                                    for warning in (run.get("warnings") or [])[:100]
                                ],
                                "output_count": sum(
                                    bool(output.get("analysis"))
                                    for output in run.get("outputs") or []
                                ),
                            }
                            for run in item.get("runs") or []
                        ],
                    )
            counts = {}
            for item in files:
                counts[item["status"]] = counts.get(item["status"], 0) + 1
            active_job, question = running.get(str(entry), (None, None))
            append_pending = self._append_publication_pending(data)
            unfinished = not (entry / ".host-published.json").is_file()
            collections.append(
                {
                    "name": self._collection_key(folder, entry),
                    "status": str(data.get("status", "")),
                    "organization": data.get("organization", ""),
                    "source": str(data.get("source", "")),
                    "analyses": len(data.get("documents") or []),
                    "files": files,
                    "counts": counts,
                    "failed_files": sum(
                        item.get("status") == "error"
                        or any(run.get("status") == "error" for run in item.get("runs") or [])
                        for item in data.get("files") or []
                    ),
                    "publication_pending": bool(data.get("host_publication"))
                    and (append_pending or unfinished),
                    "publication_error": str((data.get("host_publication") or {}).get("error", "")),
                    "waiting_job": active_job if question else None,
                    "waiting_archive": question["archive"] if question else None,
                    "resumable": (
                        not active_import
                        and (
                            append_pending
                            or (isinstance(data.get("host_import"), dict) and unfinished)
                        )
                        and str(entry) not in running
                    ),
                }
            )
        return {"collections": collections}

    def _running_imports(self):
        with self._lock:
            return {
                job["output"]: (
                    job["id"],
                    job["archive_prompt"].pending() if job.get("archive_prompt") else None,
                )
                for job in self._jobs.values()
                if job.get("output") and job["status"] in ("running", "cancelling")
            }

    # -- import preview ----------------------------------------------------

    PREVIEW_BYTES = 256 * 1024
    PREVIEW_ROWS = 6
    # What the desktop's import dialog offers, and in the same order: the analyst
    # may override what the reader detects. `auto` and `None` keep the detection.
    CSV_ENCODINGS = ("auto", "utf-8", "utf-16", "utf-32", "cp1252", "latin-1")
    RETRY_ENCODINGS = (
        "utf-8",
        "utf-8-sig",
        "utf-16",
        "utf-16-le",
        "utf-16-be",
        "utf-32",
        "utf-32-le",
        "utf-32-be",
        "cp1252",
        "latin-1",
    )
    CSV_DELIMITERS = (",", "\t", ";", "|")

    @staticmethod
    def _decode_head(raw: bytes, encoding: str, *, truncated=False, errors="replace") -> str:
        """Decode the first block the way the import will read the file.

        A byte-order mark is stripped: the import's reader is handed UTF-8 without
        the BOM, so a header must not arrive as '\\ufeffTimestamp'. A truncated
        multi-byte character at the end of the block is a window boundary, not a
        corrupt file.
        """
        if raw.startswith(b"\xef\xbb\xbf") and encoding == "utf-8":
            encoding = "utf-8-sig"
        import codecs

        decoder = codecs.getincrementaldecoder(encoding)(errors=errors)
        return decoder.decode(raw, final=not truncated)

    @classmethod
    def _delimiter(
        cls, text: str, forced: str | None = None, *, truncated=False
    ) -> tuple[str, list[list[str]]]:
        """The delimiter that gives a consistent table, and its first records.

        The import sniffs the schema itself; the preview must not contradict it.
        Every candidate is parsed and the one that yields the most columns with
        the same count on the sample lines wins. A comma file is never read as
        one semicolon column.
        """
        best = None
        csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024 * 1024))
        candidates = (forced,) if forced in cls.CSV_DELIMITERS else cls.CSV_DELIMITERS
        for delimiter in candidates:
            records = []
            try:
                reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
                records.extend(reader)
            except csv.Error:
                if not truncated:
                    continue
                # A quoted field can be cut mid-record by the preview window.
                # The parser has yielded only the preceding complete records.
            else:
                if truncated and text and not text.endswith(("\r", "\n")) and records:
                    records.pop()
            # A physical blank line is not a record; an explicit delimiter or
            # quoted empty cell is, and must be visible in the same preview.
            records = [record for record in records if record]
            if not records:
                continue
            width = len(records[0])
            if width < 1:
                continue
            sample = records[1:8]
            consistent = sum(1 for record in sample if len(record) == width)
            # A consistent multi-column dialect must beat the trivial parsing
            # of every row as one cell. Otherwise retain a genuine one-column CSV.
            score = (consistent == len(sample), width, consistent)
            if best is None or score > best[0]:
                best = (score, delimiter, records)
        if best is None:
            return ",", []
        return best[1], best[2]

    def _preview_workbook(self, path: Path, size: int, sheet: str = "") -> dict:
        """The first rows of one sheet, read without importing anything."""
        names = self.excel_sheets(path)["sheets"]
        chosen = sheet or names[0]
        if chosen not in names:
            raise ServiceError(f"No sheet is named {sheet!r} in {path.name}.")
        records = []
        try:
            if path.suffix.lower() == ".xls":
                from fireblade.core.legacy_excel import sheet_rows

                with sheet_rows(path, chosen) as (rows, _count):
                    records = list(islice(rows, self.PREVIEW_ROWS + 1))
            else:
                from fireblade.core.spreadsheets import (
                    data_dimensions,
                    formatted_rows,
                    load_workbook,
                )

                workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
                try:
                    page = workbook[chosen]
                    width, height = data_dimensions(page, lambda: None)
                    if width:
                        records = list(
                            islice(formatted_rows(page, width, height), self.PREVIEW_ROWS + 1)
                        )
                finally:
                    workbook.close()
        except OperationCancelled:
            raise
        except Exception as exc:
            raise ServiceError(f"This workbook cannot be read: {exc}") from exc
        importable = bool(records and any(records[0]))
        columns = [
            {"index": position, "name": str(name), "role": "column"}
            for position, name in enumerate(records[0] if importable else [])
        ]
        return {
            "kind": "table",
            "name": path.name,
            "path": str(path),
            "size": size,
            "readers": ["native"],
            "profile": None,
            "columns": columns,
            "rows": records[1:] if importable else [],
            "importable": importable,
            "sheet": chosen,
            "sheets": names,
            "delimiter": ",",
            "encoding": "utf-8",
            "note": (
                (
                    f"Sheet {chosen!r} of a legacy workbook: stored formula results are read; "
                    "formulas are not evaluated, and styles and macros are not imported."
                    if path.suffix.casefold() == ".xls"
                    else f"Sheet {chosen!r} of a workbook: formulas are read as text, "
                    "and the styles and macros are not imported."
                )
                if importable
                else "The selected worksheet has no readable column header. Choose another sheet."
            ),
        }

    def preview_source(
        self,
        source: str | Path,
        delimiter: str | None = None,
        encoding: str | None = None,
        *,
        identifier: str | None = None,
        sheet: str = "",
        destination: str = "",
    ) -> dict:
        """What reading this file would produce, before anything is written.

        The desktop lets the analyst look at the columns and the recognised profile
        before confirming an import; the Host edition answers the same question over
        HTTP. The profile lookup is the core's own `detect_profile`, and the mapping
        is the one `profile_view` would apply, so the preview cannot drift from the
        import. Nothing is copied, hashed or written here.
        """
        from fireblade.core import generic_files, textreader
        from fireblade.core.archives import archive_kind, named_archive_kind
        from fireblade.core.collection import identify
        from fireblade.core.external_archives import KINDS, available

        def fallback_readers(item, prefix=None):
            kind = generic_files.classify(item, head=prefix)
            return ["Inventory"] if kind in ("pe", "binary") else ["Files"]

        if delimiter and delimiter not in self.CSV_DELIMITERS:
            raise ServiceError("Choose a supported CSV delimiter.")
        if encoding and encoding not in self.CSV_ENCODINGS:
            raise ServiceError("Choose a supported source encoding.")
        path = Path(source).expanduser().resolve()
        if not path.exists():
            raise ServiceError("The file to preview does not exist.")
        if path.is_dir():
            entries = []
            total = size = 0

            # Compare path components as pathlib does, while creating Path
            # objects only for the small, sorted preview sample.
            def sort_key(name):
                return os.path.normcase(name).split(os.sep)

            def regular_files():
                nonlocal total, size
                for item, file_size in _folder_files(path):
                    total += 1
                    size += file_size
                    yield item

            for name in heapq.nsmallest(200, regular_files(), key=sort_key):
                item = Path(name)
                try:
                    with item.open("rb") as stream:
                        prefix = stream.read(4096)
                except OSError:
                    prefix = None
                try:
                    tools = identify(item, prefix=prefix) if prefix is not None else []
                except (OSError, ValueError):
                    tools = []
                kind = archive_kind(item, prefix=prefix if prefix is not None else b"")
                if kind and kind != named_archive_kind(item):
                    tools = []
                elif not kind and not tools:
                    tools = fallback_readers(item, prefix) if prefix is not None else ["Inventory"]
                entries.append(
                    {
                        "name": str(item.relative_to(path)),
                        "readers": tools,
                        "kind": "archive" if kind else "file",
                        "archive_format": kind,
                    }
                )
            preview = {
                "kind": "folder",
                "name": path.name,
                "path": str(path),
                "files": entries,
                "count": total,
                "note": "Folders and nested archives are explored recursively. Protected ZIPs ask for a password during import.",
            }
            if identifier is not None:
                preview["space"] = self._estimate_import_space(
                    identifier, size, total, "folder", destination=destination
                )
            return preview

        size = path.stat().st_size
        if not size:
            raise ServiceError("This file is empty; there is no data to import.")
        kind = archive_kind(path)
        if path.suffix.lower() in self.EXCEL_SUFFIXES and not kind:
            # A workbook has no reader among the collectors: it is a table, and the
            # question the desktop asks is which sheet to read.
            return self._preview_workbook(path, size, sheet)
        try:
            tools = identify(path)
            if (
                not kind
                and tools == ["LinuxLogs"]
                and generic_files.tabular_log(path, size, delimiter=delimiter, encoding=encoding)
            ):
                tools = []
        except (OSError, ValueError) as exc:
            raise ServiceError(f"The file could not be identified: {exc}") from exc
        preview = {
            "kind": "unknown",
            "name": path.name,
            "path": str(path),
            "size": size,
            "readers": tools,
            "profile": None,
            "columns": [],
            "rows": [],
        }
        if kind:
            note = (
                f"Recognised archive/encryption format: {kind}. No reader is available; the original evidence will be retained and the unread archive reported."
                if kind in KINDS and not available(kind)
                else "The import explores this archive and nested archives, dispatches files to their readers, and asks for archive passwords when needed."
            )
            preview.update(
                kind="archive",
                archive_format=kind,
                readers=tools if kind == named_archive_kind(path) else [],
                note=note,
            )
            return preview
        if not tools and generic_files.classify(path) == "text":
            from itertools import islice

            table = textreader.text_table(
                path,
                headers=textreader.HOST_HEADERS,
                limit_bytes=self.PREVIEW_BYTES,
                limit_lines=textreader.LAYOUT_LINES,
                delimiter=delimiter,
                encoding=encoding if encoding in self.CSV_ENCODINGS else None,
                force_encoding=bool(encoding and encoding != "auto"),
                compact_plain=path.suffix.casefold() not in textreader.STRUCTURED_SUFFIXES,
                structured_first=True,
            )
            sample = list(table.rows)
            records = [row for row in sample if any(row[: table.field_count])]
            descriptions = {
                "delimited": "Delimited columns detected.",
                "fixed-width": "Aligned columns detected.",
                "w3c": "Columns from the W3C Fields directive.",
                "records": "Log or key/value fields detected.",
                "text": "Plain text.",
            }
            preview.update(
                kind="table",
                readers=["Files"],
                encoding=table.encoding,
                delimiter=table.delimiter or "",
                columns=[
                    {"index": i, "name": name, "role": "column"}
                    for i, name in enumerate(table.headers)
                ],
                rows=[
                    [str(cell)[:400] for cell in row]
                    for row in islice(records or sample, self.PREVIEW_ROWS)
                ],
                note=f"{descriptions[table.layout]} Each row keeps its original text and starting line number.",
            )
            return preview
        if not tools:
            readers = fallback_readers(path)
            preview.update(
                kind="inventory" if readers == ["Inventory"] else "artifact",
                readers=readers,
                note=(
                    "The file will be listed in the inventory with its measured size and fingerprint."
                    if readers == ["Inventory"]
                    else "The general file reader reads this format on import and writes its own columns."
                ),
            )
            return preview
        if tools != ["native"]:
            preview["kind"] = "artifact"
            preview["note"] = (
                "The reader runs on import and writes its own columns; "
                "there is no profile to confirm before it reads."
            )
            return preview

        from fireblade.core.csv_preamble import preamble_lines
        from fireblade.core.encodings import bom_encoding

        detected = bom_encoding(path)
        chosen = encoding if encoding and encoding != "auto" else detected
        with path.open("rb") as stream:
            raw = stream.read(self.PREVIEW_BYTES)
        truncated = size > len(raw)
        try:
            text = self._decode_head(raw, chosen, truncated=truncated, errors="strict")
            encoding_readable = True
        except UnicodeError:
            encoding_readable = False
            # Show the sample so the analyst can pick the correct encoding,
            # but never present replacement text as an importable reading.
            try:
                text = self._decode_head(raw, chosen, truncated=truncated)
            except UnicodeError:
                text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines(keepends=True)
        skip = 0
        try:
            skip = preamble_lines(io.StringIO(text))
        except (csv.Error, ValueError):
            skip = 0
        body = "".join(lines[skip:])
        delimiter, records = self._delimiter(body, delimiter, truncated=truncated)
        if not records:
            preview["kind"] = "table"
            preview["note"] = "The file carries no readable header."
            preview["importable"] = False
            return preview
        headers = [str(name).strip() for name in records[0]]
        rows = [
            [str(value)[:400] for value in record[: len(headers)]]
            for record in records[1 : 1 + self.PREVIEW_ROWS]
        ]
        from fireblade.core.profiles import detect_profile, profile_transformations, profile_view

        profile = detect_profile(headers)
        columns = [
            {"index": index, "name": name, "role": "column"} for index, name in enumerate(headers)
        ]
        mapping = {
            "order": list(headers),
            "timestamps": [],
            "booleans": [],
            "derived": [],
            "sort": None,
            "format_rules": 0,
            "matched": [],
            "missing": [],
        }
        if profile is not None:
            view, order = profile_view(profile, headers)
            in_file = {name.casefold() for name in headers}
            mapping["order"] = [headers[index] for index in order]
            mapping["timestamps"] = [headers[index] for index in view.timestamp_columns]
            mapping["booleans"] = [headers[index] for index in view.boolean_columns]
            mapping["sort"] = headers[view.sort_column] if view.sort_column is not None else None
            mapping["format_rules"] = len(view.format_rules)
            mapping["matched"] = [name for name in profile.signature if name.casefold() in in_file]
            mapping["missing"] = [
                name for name in profile.columns if name.casefold() not in in_file
            ]
            mapping["derived"] = [
                {
                    "name": item.get("name"),
                    "operation": item.get("operation"),
                    "columns": list(item.get("columns") or []),
                    "format": item.get("format", ""),
                }
                for item in profile_transformations(
                    profile, [h for h in headers if not h.startswith("Fireblade_")]
                )
            ]
            roles = {name.casefold(): "timestamp" for name in mapping["timestamps"]}
            roles.update({name.casefold(): "boolean" for name in mapping["booleans"]})
            for column in columns:
                column["role"] = roles.get(column["name"].casefold(), "column")
            preview["kind"] = "table"
            preview["profile"] = profile.name
            preview["note"] = (
                f"Recognised profile: {profile.name}. "
                "The same mapping the import will apply is shown below."
            )
        else:
            preview["kind"] = "table"
            preview["note"] = (
                "No declared profile matches these headers: the file is read as a "
                "plain table, with no timestamp or boolean mapping."
            )
        preview["delimiter"] = {"\t": "tab", ",": "comma", ";": "semicolon", "|": "pipe"}[delimiter]
        preview["encoding"] = chosen
        preview["encoding_detected"] = detected
        preview["importable"] = encoding_readable
        if not encoding_readable:
            # An unmarked file is read as UTF-8 and is never guessed at: the analyst says so. The
            # preview says what the import will do, rather than showing damaged letters in silence.
            diagnostic = (
                "Some bytes are not valid UTF-8 (shown as �): an import under this encoding "
                "is refused. Choose Windows-1252 or Latin-1 in the CSV options."
                if chosen in (None, "utf-8", "utf-8-sig", "auto")
                else "The sample contains bytes that cannot be decoded using this encoding: "
                "an import under this encoding is refused. Choose the source encoding."
            )
            preview["note"] = ((preview.get("note") or "") + " " + diagnostic).strip()
        preview["columns"] = columns
        preview["rows"] = rows
        preview["mapping"] = mapping
        return preview

    # -- global search -----------------------------------------------------

    def _search_key(self, record, entries, needle, limit, index, offset):
        return (search_identity(record, entries), needle, limit, index, offset)

    def _search_entries(self, record):
        return [
            dict(entry, closed=closed)
            for closed in (False, True)
            for entry in self._analyses(record, closed=closed)
        ]

    @_case_operation
    def _cached_case_search(self, identifier, text):
        record = self.library.read(identifier)
        entries = self._search_entries(record)
        return self._search_cache.get(self._search_key(record, entries, text, 8, None, 0))

    def cached_search(self, identifier, text, scope="case"):
        """Return a previous complete search only while its evidence still matches."""
        text = (text or "").strip()
        if not text:
            return None
        if scope == "case":
            return self._cached_case_search(identifier, text)
        if scope != "library":
            raise ServiceError("Unknown search scope.")
        cases = [item for item in self.cases()["cases"] if not item["storage_archive"]]
        cases.sort(key=lambda item: item["id"] != identifier)
        results = []
        unavailable = []
        for item in cases:
            try:
                found = self._cached_case_search(item["id"], text)
            except (ServiceError, OSError, ValueError, KeyError):
                return None
            if found is None:
                return None  # Run the normal search job; unaffected cases use their cache.
            unavailable.extend(dict(item, case=found["case"]) for item in found["unavailable"])
            if found["total"]:
                found["analyses"] = [row for row in found["analyses"] if row["count"]]
                results.append(found)
        return {
            "text": text,
            "total": sum(case["total"] for case in results),
            "cases": results,
            "skipped": [],
            "unavailable": unavailable,
            "searched": len(cases),
        }

    @_case_operation
    def search(
        self,
        identifier: str,
        text: str,
        limit: int = 50,
        progress=None,
        index: int | None = None,
        offset: int = 0,
        recorded_path: str | None = None,
    ) -> dict:
        """Search every analysis of the case, and say where the hits are."""
        needle = (text or "").strip()
        if not needle:
            raise ServiceError("Type some text to search for.")
        results = []
        total = 0
        case_record = self.library.read(identifier)
        all_entries = self._search_entries(case_record)
        offset = max(0, int(offset))
        if index is not None:
            all_entries = [
                item for item in all_entries if not item["closed"] and item["index"] == index
            ]
        if recorded_path is not None:
            all_entries = [item for item in all_entries if item["recorded_path"] == recorded_path]
        entries = [item for item in all_entries if item["found"]]
        if (index is not None or recorded_path is not None) and len(entries) != 1:
            raise ServiceError("This analysis is unavailable or has changed.")
        unavailable = [
            {key: item[key] for key in ("label", "recorded_path", "closed")}
            for item in all_entries
            if not item["found"]
        ]
        previews = 200
        limit = max(0, min(int(limit), 50))
        identity = (index, recorded_path) if recorded_path is not None else index
        key = self._search_key(case_record, all_entries, needle, limit, identity, offset)
        cached = self._search_cache.get(key)
        if cached is not None:
            return cached
        for position, entry in enumerate(entries, start=1):
            if progress:
                progress(f"Searching · analysis {position}/{len(entries)} — {entry['label']}")
            try:
                handle = (
                    closing(Case(entry["path"], settings=self._settings(), shared_read=True))
                    if entry["closed"] or progress is not None
                    else nullcontext(self._case_for(identifier, entry["index"], entry))
                )
                window = (
                    self._layout_copy(identifier, shared_reads=True)
                    if progress is not None
                    else nullcontext()
                )
                with window, handle as case, case.lock:
                    self._verify_source_fingerprint(case, entry["source_info"])
                    view = View(search=needle)
                    count = int(case.count(view))
                    rows = []
                    if count and limit and min(limit, max(0, count - offset)) <= previews:
                        headers = column_labels(case)
                        for row in case.page(view, offset=offset, limit=min(limit, previews)):
                            values = [json_value(value) for value in row[1:]]
                            matches = [
                                {"column": name, "value": str(value)[max(0, at - 64) : at + 180]}
                                for name, value in zip(headers, values)
                                if value is not None
                                and (at := str(value).lower().find(needle.lower())) >= 0
                            ][:4]
                            rows.append(
                                {
                                    "row_id": json_value(row[0]),
                                    "cells": [json_value(value) for value in row[1:]]
                                    if len(headers) <= 128
                                    else [],
                                    "matches": matches,
                                    "file": grid_review.provenance(case, values)["file"],
                                }
                            )
                        try:
                            references = grid_review.record_keys(
                                self,
                                self.library.folder(identifier),
                                case,
                                [row["row_id"] for row in rows],
                            )
                        except (OSError, KeyError, ValueError):
                            references = {}
                        for row in rows:
                            if reference := references.get(row["row_id"]):
                                row["reference"] = {"record": reference[0], "line": reference[1]}
            except (ServiceError, OSError, ValueError, KeyError, duckdb.Error) as exc:
                if index is not None or recorded_path is not None:
                    # A specifically requested source must itself be readable;
                    # do not substitute another grid or return an empty success.
                    raise ServiceError(str(exc)) from exc
                unavailable.append(
                    {
                        **{key: entry[key] for key in ("label", "recorded_path", "closed")},
                        "error": str(exc),
                    }
                )
                continue
            total += count
            previews -= len(rows)
            results.append(
                {
                    "index": None if entry["closed"] else entry["index"],
                    "closed": entry["closed"],
                    "closed_index": entry["index"] if entry["closed"] else None,
                    "path": entry["path"],
                    "label": entry["label"],
                    "recorded_path": entry["recorded_path"],
                    "count": count,
                    "rows": rows,
                }
            )
        result = {
            "text": needle,
            "total": total,
            "analyses": results,
            "case": identifier,
            "case_name": case_record.get("name", ""),
            "unavailable": unavailable,
        }
        # Opening an analysis can create/checkpoint its WAL. The case gate keeps the session
        # stable while searching; take the on-disk signature once more after all reads.
        key = self._search_key(case_record, all_entries, needle, limit, identity, offset)
        # The browser may retain pages from this exact result. A newly executed
        # search gets a new identity, including a derived-field invalidation that
        # has not yet checkpointed its DuckDB file.
        result["cache_id"] = uuid.uuid4().hex
        if not unavailable:
            self._search_cache.put(key, result)
        return result

    def search_library(self, identifier, text, progress):
        """Search readable cases in the library, with a separate lock per case."""
        cases = [item for item in self.cases()["cases"] if not item["storage_archive"]]
        cases.sort(key=lambda item: item["id"] != identifier)
        results, skipped, unavailable = [], [], []
        for position, item in enumerate(cases, 1):
            prefix = f"Case {position}/{len(cases)} · {item['name']}"
            progress(prefix)
            try:
                result = self.search(
                    item["id"],
                    text,
                    limit=8,
                    progress=lambda message, prefix=prefix: progress(f"{prefix} · {message}"),
                )
            except (ServiceError, OSError, ValueError, KeyError) as exc:
                skipped.append({"case": item["name"], "error": str(exc)})
                continue
            unavailable.extend(dict(entry, case=item["id"]) for entry in result["unavailable"])
            if result["total"]:
                result["analyses"] = [
                    analysis for analysis in result["analyses"] if analysis["count"]
                ]
                results.append(result)
        return {
            "text": text,
            "total": sum(case["total"] for case in results),
            "cases": results,
            "skipped": skipped,
            "unavailable": unavailable,
            "searched": len(cases),
        }

    @_case_operation
    def _register_result_grid(self, identifier, path, label):
        self.library.read(identifier)
        with self._lock:
            index = self._next_result_grid
            self._next_result_grid += 1
            self._result_grids[identifier, index] = {
                "recorded_path": str(path),
                "source": "",
                "source_info": {},
                "timestamps": [],
                "display_timezone": "UTC",
                "result_grid": True,
                "filter_history_scope": "timeline" if label == "Timeline events" else "search",
            }
            expired = []
            for key, fields in list(self._result_grids.items()):
                if len(self._result_grids) <= 12:
                    break
                gate = self._case_operations[key[0]]
                if not gate.acquire(blocking=False):
                    continue
                try:
                    handle = self._open.pop(key, None)
                    if handle is not None:
                        handle.close()
                    self._result_grids.pop(key)
                    expired.append(Path(fields["recorded_path"]).parent)
                finally:
                    gate.release()
        for folder in expired:
            shutil.rmtree(folder, ignore_errors=True)
        return {"index": index, "recorded_path": str(path), "label": label, "result_grid": True}

    def _make_result_grid(self, identifier, label, columns, records, *, shared_reads=False):
        from fireblade.web import result_grid

        folder = Path(tempfile.mkdtemp(prefix="result-grid-", dir=self._temporary_dir))
        try:
            with (
                self._layout_copy(identifier, shared_reads=True) if shared_reads else nullcontext()
            ):
                path = result_grid.write_grid(self, folder, columns, records)
            return self._register_result_grid(identifier, path, label)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    @_case_operation(grid_read=True)
    def result_grid_citation(self, identifier, index, row, recorded_path):
        from fireblade.web import result_grid

        fields = self._assert_recorded_path(identifier, index, recorded_path)
        if not fields or not fields.get("result_grid"):
            raise ServiceError("This result grid has expired. Open it again.")
        target = result_grid.citation(Path(fields["recorded_path"]).parent, row)
        if not target:
            raise ServiceError("The source record could not be located.")
        return target

    def search_result_grid(self, identifier, text, scope, selected=None):
        """Freeze the current matches in an ordinary analysis without editing the case."""
        self.library.read(identifier)
        text = text.strip()
        if not text:
            raise ServiceError("Type some text to search for.")
        response = self.cached_search(identifier, text, scope)
        if response is None:
            response = (
                self.search_library(identifier, text, lambda _: None)
                if scope == "library"
                else self.search(identifier, text, limit=8)
            )
        sources = []
        for group in response.get("cases", [response]):
            record = self.library.read(group["case"])
            matches = {
                (entry["recorded_path"], entry["closed"]): entry
                for entry in self._search_entries(record)
                if entry["found"]
            }
            for item in group["analyses"]:
                if selected and (group["case"], item["recorded_path"]) != selected:
                    continue
                if not item["count"]:
                    continue
                entry = matches.get((item["recorded_path"], item["closed"]))
                if entry is None:
                    raise ServiceError("The evidence changed. Refresh search.")
                sources.append((group, item, entry))

        def records():
            needle = text.lower()
            for group, item, entry in sources:
                source_case = group["case"]
                folder = self.library.folder(source_case)
                with closing(
                    Case(entry["path"], settings=self._settings(), shared_read=True)
                ) as case:
                    self._verify_source_fingerprint(case, entry["source_info"])
                    view = View(search=text)
                    if case.count(view) != item["count"]:
                        raise ServiceError("The evidence changed. Refresh search.")
                    headers = column_labels(case)
                    step = min(512, case.settings.page_size)
                    for offset in range(0, item["count"], step):
                        page = case.page(view, offset=offset, limit=step)
                        try:
                            references = grid_review.record_keys(
                                self, folder, case, [row[0] for row in page]
                            )
                        except (OSError, KeyError, ValueError):
                            references = {}
                        for row_id, *values in page:
                            found = []
                            for column, value in zip(headers, values):
                                if (
                                    value is not None
                                    and (position := str(value).lower().find(needle)) >= 0
                                ):
                                    found.append(
                                        (column, str(value)[max(0, position - 64) : position + 180])
                                    )
                                    if len(found) == 4:
                                        break
                            reference = references.get(row_id)
                            yield (
                                (
                                    group["case_name"],
                                    item["label"] + (" · closed" if item["closed"] else ""),
                                    row_id,
                                    grid_review.provenance(case, values)["file"],
                                    " · ".join(name for name, _ in found),
                                    "\n".join(value for _, value in found),
                                ),
                                {
                                    "case": source_case,
                                    "recorded_path": item["recorded_path"],
                                    "analysis": item["index"],
                                    "row": row_id,
                                    "fields": [name for name, _ in found],
                                    "reference": {"record": reference[0], "line": reference[1]}
                                    if reference
                                    else None,
                                },
                            )

        return self._make_result_grid(
            identifier,
            "All matches · overview" if not selected else "Matching records",
            ("Case", "Analysis", "Source row", "Source file", "Matching fields", "Matching values"),
            records(),
        )

    # -- actions and tracking ----------------------------------------------

    ACTION_COLUMNS = (
        "id",
        "title",
        "detail",
        "owner",
        "status",
        "priority",
        "type",
        "intervenant",
        "date",
        "due",
        "machine",
        "reference",
        "tags",
        "closed",
    )

    def actions_csv(self, identifier: str) -> str:
        """The action tracking as a spreadsheet, one row per action.

        The desktop exports the same columns; the order is the one the tracking
        panel shows, so a manager can open the file and read it without a legend.
        """
        from fireblade.core.case_workspace import load

        data = load(self.library.folder(identifier))
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow(self.ACTION_COLUMNS)
        for item in data.get("actions", []):
            row = []
            for key in self.ACTION_COLUMNS:
                value = item.get(key)
                if isinstance(value, (list, tuple)):
                    value = "; ".join(str(part) for part in value)
                row.append("" if value is None else str(value))
            writer.writerow(row)
        return buffer.getvalue()

    def workspace(self, identifier: str, *, actions_only: bool = False) -> dict:
        """The operational record of the case: actions, entities, noted indicators."""
        from fireblade.core.artifact_checklist import checklist
        from fireblade.core.case_workspace import load

        folder = self.library.folder(identifier)
        data = load(folder)
        payload = {
            "revision": data.get("revision"),
            "client": {"name": data["client"].get("name") or ""},
            "action_columns": list(self.ACTION_COLUMNS),
            "actions": [
                {key: item.get(key) for key in (*self.ACTION_COLUMNS, "observation")}
                for item in data.get("actions", [])
            ],
        }
        if actions_only:
            return payload
        return {
            **payload,
            "checklist": checklist(data),
            "entities": [
                {
                    key: item.get(key)
                    for key in ("id", "kind", "label", "hostname", "ip", "os", "notes", "tags")
                }
                for item in data.get("entities", [])
            ],
            "iocs": [
                {
                    key: item.get(key)
                    for key in ("id", "value", "kind", "label", "status", "source", "observations")
                }
                for item in data.get("iocs", [])
            ],
        }

    ENTITY_KINDS = ("machine", "account", "domain", "mailbox", "share")

    def add_entity(self, identifier: str, fields: dict) -> dict:
        """Declare a machine or an account in the case, as the desktop's dialog does.

        The graph and the report already read these entries; this is the way to fill
        them from the browser.
        """
        from fireblade.core.case_workspace import add_entity

        payload = dict(fields or {})
        kind = str(payload.pop("kind", "machine") or "machine")
        label = str(payload.pop("label", "") or "").strip()
        if kind not in self.ENTITY_KINDS:
            raise ServiceError(f"Unknown entity kind: {kind}")
        if not label:
            raise ServiceError("Give the machine or the account a name.")
        allowed = {
            key: payload.get(key)
            for key in ("hostname", "ip", "os", "notes", "tags")
            if payload.get(key) not in (None, "")
        }
        if isinstance(allowed.get("tags"), str):
            allowed["tags"] = [item.strip() for item in allowed["tags"].split(",") if item.strip()]
        entry = add_entity(self.library.folder(identifier), kind, label, **allowed)
        return dict(
            {
                key: entry.get(key)
                for key in ("id", "kind", "label", "hostname", "ip", "os", "notes", "tags")
            }
        )

    ENTITY_FIELDS = ("hostname", "ip", "os", "notes", "tags", "label", "kind")

    def edit_entity(self, identifier: str, entity_id: str, fields: dict) -> dict:
        """Change a machine or an account, the way its own dialog does."""
        from fireblade.core import case_workspace

        if not isinstance(fields, dict):
            raise ServiceError("The fields to change are missing.")
        values = {key: value for key, value in fields.items() if key in self.ENTITY_FIELDS}
        if not values:
            raise ServiceError("Nothing to change.")
        if "kind" in values and values["kind"] not in self.ENTITY_KINDS:
            raise ServiceError(f"Unknown entity kind: {values['kind']}")
        if "label" in values:
            values["label"] = str(values["label"] or "").strip()
            if not values["label"]:
                raise ServiceError("A machine or an account needs a name.")
        if "tags" in values and isinstance(values["tags"], str):
            values["tags"] = [tag.strip() for tag in values["tags"].split(",") if tag.strip()]
        folder = self.library.folder(identifier)

        def change(data):
            target = next((item for item in data["entities"] if item["id"] == entity_id), None)
            if target is None:
                raise ValueError("This machine no longer exists in the case.")
            target.update(values)

        case_workspace.mutate(folder, change)
        return {"id": entity_id, "changed": sorted(values)}

    def remove_entity(self, identifier: str, entity_id: str) -> dict:
        from fireblade.core import case_workspace

        folder = self.library.folder(identifier)

        def change(data):
            before = len(data["entities"])
            data["entities"][:] = [item for item in data["entities"] if item["id"] != entity_id]
            if len(data["entities"]) == before:
                raise ValueError("This machine no longer exists in the case.")

        case_workspace.mutate(folder, change)
        return {"removed": entity_id}

    def remove_action(self, identifier: str, action_id: str) -> dict:
        from fireblade.core import case_workspace

        case_workspace.remove_action(self.library.folder(identifier), action_id)
        return {"removed": action_id}

    def add_indicator(
        self,
        identifier: str,
        values,
        source: str = "",
        label: str = "",
        status: str = "new",
        tags=None,
    ) -> dict:
        """Track indicators in the case: one value, or a pasted list.

        A single value goes through `add_ioc`, which refuses a duplicate; a list goes
        through `add_iocs`, which skips what the case already holds so a re-import
        never loses what got in.
        """
        from fireblade.core.case_workspace import add_ioc, add_iocs

        folder = self.library.folder(identifier)
        if isinstance(values, str):
            values = [line.strip() for line in values.splitlines()]
        cleaned = [str(item).strip() for item in (values or []) if str(item).strip()]
        if not cleaned:
            raise ServiceError("Give at least one indicator.")
        if isinstance(tags, str):
            tags = [item.strip() for item in tags.split(",") if item.strip()]
        if len(cleaned) == 1:
            entry = add_ioc(
                folder,
                cleaned[0],
                label=label,
                source=source,
                status=status or "new",
                tags=tags or [],
            )
            return {"added": 1, "skipped": 0, "indicators": [entry]}
        result = add_iocs(
            folder, cleaned, source=source, label=label, status=status or "new", tags=tags or []
        )
        return {
            "added": int(result.get("added") or 0),
            "skipped": int(result.get("skipped") or 0),
            "indicators": list(result.get("indicators") or []),
        }

    def remove_indicator(self, identifier: str, ioc_id: str) -> dict:
        from fireblade.core.case_workspace import remove_ioc

        remove_ioc(self.library.folder(identifier), str(ioc_id))
        return {"removed": str(ioc_id)}

    def update_indicator_status(self, identifier: str, ioc_id: str, status: str) -> dict:
        from fireblade.core import case_workspace

        status = case_workspace._choice(status, "Indicator status", case_workspace.IOC_STATUSES)

        def change(data):
            entry = next((item for item in data["iocs"] if item["id"] == ioc_id), None)
            if entry is None:
                raise ValueError("This indicator is no longer tracked in this case.")
            entry["status"] = status

        case_workspace.mutate(self.library.folder(identifier), change)
        return {"id": ioc_id, "status": status}

    def add_action(self, identifier: str, fields: dict) -> dict:
        from fireblade.core.case_workspace import add_action

        title = (fields or {}).get("title", "")
        title = title.strip() if isinstance(title, str) else ""
        if not title:
            raise ServiceError("An action title is required.")
        allowed = {
            key: value
            for key, value in (fields or {}).items()
            if key
            in (
                "detail",
                "owner",
                "status",
                "priority",
                "type",
                "intervenant",
                "date",
                "due",
                "machine",
                "reference",
                "observation",
                "tags",
            )
            and value not in (None, "")
        }
        return add_action(self.library.folder(identifier), title, **allowed)

    def update_action(self, identifier: str, action_id: str, fields: dict) -> dict:
        from fireblade.core.case_workspace import update_action

        allowed = {
            key: value
            for key, value in (fields or {}).items()
            if key
            in (
                "title",
                "detail",
                "owner",
                "status",
                "priority",
                "type",
                "intervenant",
                "date",
                "due",
                "machine",
                "reference",
            )
            and value is not None
        }
        if not allowed:
            raise ServiceError("Nothing to change.")
        update_action(self.library.folder(identifier), action_id, **allowed)
        return self.workspace(identifier)

    # -- case lifecycle ----------------------------------------------------

    def create_case(
        self,
        name: str,
        description: str = "",
        environment: str = "unspecified",
        display_timezone: str = "UTC",
    ) -> dict:
        data = self.library.create(
            name, description, environment, display_timezone=display_timezone
        )
        return self._summary(data)

    def update_case(
        self,
        identifier: str,
        name: str | None = None,
        description: str | None = None,
        environment: str | None = None,
        status: str | None = None,
        display_timezone: str | None = None,
        hide_empty_columns: bool | None = None,
    ) -> dict:
        """Name, description, environment and status: the fields the desktop's dialog edits."""
        fields = {}
        for key, value in (
            ("name", name),
            ("description", description),
            ("environment", environment),
            ("status", status),
            ("display_timezone", display_timezone),
            ("hide_empty_columns", hide_empty_columns),
        ):
            if value is not None:
                fields[key] = value
        if not fields:
            raise ServiceError("Nothing to change.")
        data = self.library.update(identifier, **fields)
        summary = self._summary(data)
        if hide_empty_columns is not None:
            summary["empty_column_revision"] = data["empty_column_revision"]
        return summary

    @_case_operation
    def destroy(
        self,
        identifier: str,
        method: str = "dod3",
        operator: str = "",
        witness: str = "",
        reason: str = "",
        confirmation: str = "",
        attachments: list | None = None,
        certificate_folder: str = "",
        on_progress=None,
        template_token: str = "",
    ) -> dict:
        """Destroy the case the way the desktop does, and keep the certificate outside.

        The certificate goes to the folder the analyst named, when they named one: a
        document nobody can find is a document that was not written. The default is the
        library's own ``certificates`` folder.
        """
        from fireblade.core.case_destruction import destroy_case, outside_entries

        data = self.library.read(identifier)
        if (confirmation or "").strip() != data.get("name", ""):
            raise ServiceError("The confirmation must repeat the case name exactly.")
        self._require_idle_case(identifier)
        folder = self.library.folder(identifier)
        external = self.import_storage.attached(folder, required=True)
        if (certificate_folder or "").strip():
            certificates = Path(certificate_folder.strip()).expanduser()
            if not certificates.is_absolute():
                raise ServiceError("The certificate folder must be an absolute path on the server.")
            try:
                certificates.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ServiceError(f"The certificate folder cannot be created: {exc}") from exc
            resolved = certificates.resolve()
            if resolved == folder or folder in resolved.parents:
                raise ServiceError(
                    "The certificate must be written outside the case, "
                    "since that folder is what disappears."
                )
        else:
            certificates = self.root / "certificates"
            certificates.mkdir(parents=True, exist_ok=True)
        # The generator writes HTML unless the target ends in .pdf.
        certificate = certificates / (
            datetime.now(UTC).strftime("pv-%Y%m%d-%H%M%S-") + identifier + ".html"
        )
        from fireblade.web.export_templates import selected
        from fireblade.web.incident_documents import destruction_writer

        template = selected(folder, "destruction", template_token)
        write_word = destruction_writer(certificate, certificate, folder, template=template)
        from fireblade.core.destruction_certificate import verified_attachments

        attachments = verified_attachments(
            case_output_path(self.root, identifier, "annex"), attachments
        )
        self.close_case(identifier)
        # A portable package or an archive of this case is the case: it goes too.
        extras = [
            str(path) for path in (*outside_entries(self.root, identifier), *external.values())
        ]
        record = destroy_case(
            folder,
            method,
            operator=operator,
            witness=witness,
            reason=reason,
            certificate_path=certificate,
            case_name=data.get("name", ""),
            case_id=identifier,
            attachments=attachments,
            extras=extras,
            on_certificate=write_word,
            on_progress=on_progress,
        )
        if record.get("folder_removed"):
            self.import_storage.release(external.values())
        certificate_written = certificate.is_file() and not record.get("certificate_error")
        if certificate_written:
            _in_english(certificate)
        return {
            "id": record.get("id"),
            "method": record.get("method"),
            "files": len(record.get("files") or []),
            "outside": int(record.get("outside") or 0),
            "residue": extras,
            "certificate": str(certificate) if certificate_written else None,
            "journal": record.get("journal"),
            "certificate_error": record.get("certificate_error"),
            "operation_error": record.get("operation_error"),
            "folder_removed": record.get("folder_removed"),
            "remaining_folders": record.get("remaining_folders", []),
            "status": record.get("status"),
            "deleted_files": sum(bool(item.get("deleted")) for item in record["files"]),
            "verified_files": sum(
                bool(item.get("verified") and item.get("deleted")) for item in record["files"]
            ),
            "certificate_word": record.get("certificate_word"),
            "certificate_word_error": record.get("certificate_word_error"),
            "bytes": sum(int(item.get("size") or 0) for item in (record.get("files") or [])),
        }

    def residue(self, identifier: str) -> dict:
        """What this case left outside its folder, before anything is destroyed."""
        from fireblade.core.case_destruction import outside_entries

        self.library.read(identifier)
        external = self.import_storage.attached(self.library.folder(identifier), required=True)
        items = []
        for path in (*outside_entries(self.root, identifier), *external.values()):
            if path.is_dir():
                files = [item for item in path.rglob("*") if item.is_file()]
            else:
                files = [path]
            items.append(
                {
                    "name": path.name,
                    "folder": path.parent.name,
                    "files": len(files),
                    "bytes": sum(int(item.stat().st_size) for item in files),
                }
            )
        return {
            "id": identifier,
            "items": items,
            "files": sum(item["files"] for item in items),
            "bytes": sum(item["bytes"] for item in items),
        }

    # --- the session: the desktop's own file, written by the core module -----------
    @_case_operation
    def save_session(self, identifier: str, current: dict | None = None) -> dict:
        """Export the native session with the selected Host tab's live grid settings."""
        data = self.library.read(identifier)
        path = self.library.session_path(data)
        if not path or not path.is_file():
            raise ServiceError("This case has no session to save.")
        if path.stat().st_size > MAX_SESSION_BYTES:
            raise ServiceError("The session file is too large.")
        session = read_session_payload(path, max_bytes=MAX_SESSION_BYTES)
        documents = session["documents"]
        if current:
            index = current.get("analysis")
            if type(index) is not int or not 0 <= index < len(documents):
                raise ServiceError("This analysis does not exist in the case.")
            case = self._case_for(identifier, index)
            with case.lock:
                live = self._grid_view(case, current.get("view") or {})
            # Retain Desktop-only settings when updating the shared grid fields.
            exported = json.loads(live.to_json())
            fields = self._view_fields(live)
            desktop_names = {
                "sort": "sort_column",
                "interval": "group_intervals",
                "order": "group_order",
                "order_descending": "group_descending",
                "order_summary": "group_summary",
                "footer_mode": "group_footer_mode",
                "show_total": "show_total_footer",
            }
            view = documents[index].setdefault("view", {})
            for key in fields:
                field = desktop_names.get(key, key)
                view[field] = exported[field]
            documents[index]["web_display"] = self._display_fields(current.get("display") or {})
            session["active"] = index
        for doc in [*documents, *(session.get("closed") or [])]:
            if isinstance(doc.get("view"), dict):
                doc["view"] = compact_view(doc["view"])
        content = encoded_session_json(session)
        if len(content) > MAX_SESSION_BYTES:
            raise ServiceError("The session file is too large.")
        return {
            "name": f"{Path(data.get('name') or 'case').name}.fireblade-session",
            "documents": len(documents),
            "bytes": len(content),
            "content": base64.b64encode(content).decode("ascii"),
        }

    @_case_operation
    def open_session(self, identifier: str, content: str) -> dict:
        """Reopen registered analyses. The case supplies file paths and source metadata."""
        if not isinstance(content, str) or len(content) > ((MAX_SESSION_BYTES + 2) // 3) * 4:
            raise ServiceError("Invalid or oversized session file.")
        try:
            raw = base64.b64decode(content, validate=True)
            if len(raw) > MAX_SESSION_BYTES:
                raise ValueError
            session = json.loads(raw)
            docs, saved_closed = session["documents"], session.get("closed", [])
            selected = session.get("active", 0 if docs else -1)
            if (
                session.get("format") != "fireblade-session"
                or session.get("version") != 1
                or not isinstance(docs, list)
                or not isinstance(saved_closed, list)
                or type(selected) is not int
                or (not 0 <= selected < len(docs) if docs else selected != -1)
            ):
                raise ValueError
        except (KeyError, ValueError, TypeError, RecursionError) as exc:
            raise ServiceError("This is not a valid Kogarasu session file.") from exc

        data = self.library.read(identifier)
        folder = self.library.folder(identifier)
        opened, active, closed = self._session_snapshots(identifier, with_closed=True)
        known = {}
        for snapshot in [*opened, *closed]:
            path = Path(snapshot.path)
            known[path.as_posix()] = snapshot
            if path.is_relative_to(folder):
                known[path.relative_to(folder).as_posix()] = snapshot

        live_indices = {item.path: i for i, item in enumerate(opened)}
        restored, restored_closed, missing = {}, {}, []
        restore_id = uuid.uuid4().hex
        active_path = None
        try:
            for position, doc in enumerate(chain(docs, saved_closed)):
                recorded = doc["path"].replace("\\", "/")
                parts = Path(recorded).parts
                key = Path(recorded).as_posix()
                if identifier in parts and ".." not in parts:
                    key = Path(*parts[parts.index(identifier) + 1 :]).as_posix()
                original = known.get(key)
                if original is None:
                    missing.append(Path(recorded).name)
                    continue
                if original.path in restored or original.path in restored_closed:
                    raise ServiceError("The session lists the same analysis twice.")
                view = View.from_json(json.dumps(doc["view"]))
                # Validate changed view settings against the registered database
                # before any tab or column layout is replaced.
                if view != original.view:
                    index = live_indices.get(original.path)
                    handle = (
                        nullcontext(self._case_for(identifier, index))
                        if index is not None
                        else closing(Case(original.path, settings=self._settings()))
                    )
                    with handle as case, case.lock:
                        case.validate_view(view)
                    self._view_fields(view)
                layout = dict(original.web_display or {})
                if doc.get("web_display") is not None:
                    layout = self._display_fields(doc["web_display"])
                    layout["restore_id"] = restore_id
                layout["session_view"] = True
                outputs = restored if position < len(docs) else restored_closed
                outputs[original.path] = replace(
                    original,
                    view=view,
                    header_state=base64.b64decode(doc["header"], validate=True),
                    web_display=layout,
                )
                if position == selected:
                    active_path = original.path
        except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as exc:
            raise ServiceError("The session contains invalid analysis settings.") from exc
        if not restored and not restored_closed:
            raise ServiceError("None of the analyses in this session belong to this case.")
        tabs = list(restored.values()) + [
            restored_closed.get(item.path, item) for item in opened if item.path not in restored
        ]
        if restored:
            active_path = active_path or next(iter(restored))
            active = next(i for i, item in enumerate(tabs) if item.path == active_path)
        self.close_case(identifier)
        self.library.save(
            identifier,
            tabs,
            active,
            data.get("collections") or [],
            data.get("active_collection"),
            data["revision"],
            closed=[
                restored_closed.get(item.path, item) for item in closed if item.path not in restored
            ],
        )
        return {
            "added": len(restored),
            "missing": missing,
            "active": active,
            "documents": [
                {
                    "path": item.path,
                    "source": item.source_info,
                    "view": json.loads(item.view.to_json()),
                }
                for item in restored.values()
            ],
            "case": data["name"],
        }

    def store_destruction_attachments(self, identifier: str, sources) -> dict:
        """Photos for the certificate, copied beside the case before it is destroyed."""
        from fireblade.core.destruction_certificate import store_attachments

        # Beside the certificates, never inside the case: the case is about to be
        # wiped, and a photo that disappears with it is no annex at all.
        self.library.read(identifier)
        folder = case_output_path(self.root, identifier, "annex")
        try:
            stored = store_attachments(folder, list(sources or []))
        except ValueError as exc:
            raise ServiceError(str(exc)) from exc
        return {"attachments": stored, "count": len(stored)}

    @_case_operation
    def close_case(self, identifier: str) -> None:
        """Release every handle the service holds on one case."""
        self._release(identifier)

    # -- reports -----------------------------------------------------------

    @_case_operation
    def store_export_template(self, identifier, kind, filename, stream):
        from fireblade.web.export_templates import store

        folder = self.library.folder(identifier)
        data = self.library.read(identifier)
        if data.get("status") == "archived":
            raise ServiceError("Open an active case to import an Office template.")
        return store(folder, kind, filename, stream)

    @_case_operation
    def report(
        self,
        identifier: str,
        title: str,
        description: str = "",
        bookmarks_only: bool = True,
        limit: int = 2000,
        progress=None,
        respect_filters: bool = True,
        selected: dict | None = None,
        timeline: dict | None = None,
        live: dict | None = None,
    ) -> dict:
        """Build the investigation report with the desktop's own generator and its own options.

        Bookmarks are the default selection: a report is a set of explicit findings, not a dump
        of the grid. The options are the desktop dialog's: the filters each analysis saved, only
        the rows selected in the active grid, the timeline's chart, the findings limit — and the
        last coverage check, which the desktop's report carries when there is one.
        """
        import base64

        from fireblade.core.investigation_report import build_report, write_report

        if progress:
            progress("Report · reading the analyses")
        snapshots = self._view_snapshots(identifier, respect_filters, live)
        if not snapshots:
            raise ServiceError("This case holds no analysis.")
        options: dict = {
            "language": "en",
            "display_timezone": self.library.read(identifier)["display_timezone"],
            "bookmarks_only": bool(bookmarks_only),
            "respect_filters": bool(respect_filters),
            "limit": int(limit),
        }
        if selected:
            ids = list(selected.get("row_ids") or [])
            if any(type(value) is not int for value in ids):
                raise ServiceError("Selected row identifiers must be whole numbers.")
            if not ids:
                raise ServiceError("Select rows in the grid first.")
            entries = [
                item for item in self._analyses(self.library.read(identifier)) if item["found"]
            ]
            position = next(
                (i for i, item in enumerate(entries) if item["index"] == int(selected["index"])),
                None,
            )
            if position is None:
                raise ServiceError("The analysis of the selection is not open in the case.")
            if (
                selected.get("recorded_path") is not None
                and selected["recorded_path"] != entries[position]["recorded_path"]
            ):
                raise ServiceError("The source analysis changed. Refresh the selection.")
            snapshots = [snapshots[position]]
            options["row_ids"] = {str(snapshots[0].path): ids}
            options["bookmarks_only"] = False
        if timeline and timeline.get("png"):
            base64.b64decode(
                str(timeline["png"]), validate=True
            )  # refuse anything that is not an image payload
            options["timeline"] = {
                "png": str(timeline["png"]),
                "caption": str(timeline.get("caption") or ""),
            }
        try:
            saved_coverage = self._load_coverage(identifier)
        except (OSError, ValueError, KeyError):
            saved_coverage = None
        if saved_coverage is not None:
            options["coverage"] = saved_coverage
        options["collection_directories"] = [
            entry["path"]
            for entry in self.library.read(identifier).get("collections") or []
            if entry.get("path")
        ]
        self._release(identifier)
        reader = WorkspaceReader(snapshots)
        report = build_report(reader, title, description, **options)
        folder = self.library.folder(identifier)
        target = (
            folder
            / "reports"
            / (datetime.now(UTC).strftime("report-%Y%m%d-%H%M%S-") + uuid.uuid4().hex + ".html")
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        write_report(target, report, snapshots)
        return {
            "name": target.name,
            "records": report.get("records", 0),
            "errors": report.get("errors", []),
            "url": f"/api/cases/{identifier}/reports/{target.name}",
        }

    @_case_operation
    def report_pdf(self, identifier: str, name: str, progress=None, *, template_token="") -> dict:
        """The same report as a PDF: the container has no Qt, so it is written here.

        The HTML the desktop generated is the source: nothing is recomputed, so the
        two files can never disagree about what the report says.
        """
        from fireblade.web.export_templates import selected
        from fireblade.web.pdf import text_pdf

        source = self.report_file(identifier, name)
        if source.suffix.casefold() != ".html":
            raise ServiceError("Only a report written by this instance can be turned into a PDF.")
        target = source.with_name(f"{source.stem}-{uuid.uuid4().hex[:8]}.pdf")
        try:
            markup = source.read_text(encoding="utf-8", errors="replace")
            client = source.name.startswith("client-")
            subject = "Client report" if client else "Investigation report"
            template = selected(self.library.folder(identifier), "report", template_token)
            if template is not None or (
                client and ('data-section="' in markup or 'data-report-draft="true"' in markup)
            ):
                from lxml import html

                from fireblade.web import client_documents

                title = html.fromstring(markup).findtext("head/title") or subject
                client_documents.pdf(markup, title, target, template=template, subject=subject)
            else:
                text_pdf(markup, target, subject=subject)
        except (OSError, ValueError) as exc:
            target.unlink(missing_ok=True)
            raise ServiceError(f"The PDF could not be written: {exc}") from exc
        return {
            "name": target.name,
            "bytes": target.stat().st_size,
            "url": f"/api/cases/{identifier}/reports/{target.name}",
        }

    def _reviewed_client_preview(self, identifier, token):
        with self._lock:
            saved = self._client_previews.get(token) if isinstance(token, str) else None
            if saved is not None and saved[0] == identifier and saved[1] > clock.monotonic():
                return saved[2]
        raise ServiceError("This report preview expired. Generate it again before exporting.")

    @_case_operation
    def client_report(
        self,
        identifier: str,
        title: str = "",
        description: str = "",
        analyst: str = "",
        include_findings: bool = False,
        include_coverage: bool = False,
        pdf: bool = False,
        progress=None,
        *,
        redactions: list | None = None,
        preview: bool = False,
        preview_token: str = "",
        language: str = "en",
        format: str = "",
        template_token: str = "",
    ) -> dict:
        """Build or export a reviewed client report from the case's recorded evidence."""
        from fireblade.core import case_workspace
        from fireblade.web import case_information, client_documents, client_report_scope, tracking
        from fireblade.web.export_templates import selected
        from fireblade.web.report_redaction import redact

        output_format = format or ("pdf" if pdf else "html")
        if output_format not in ("html", "pdf", "docx", "odt"):
            raise ValueError("Choose HTML, PDF, DOCX or ODT for the report.")
        if preview_token:
            document = self._reviewed_client_preview(identifier, preview_token)
            if template_token and template_token != document["template_token"]:
                raise ServiceError("The template selection changed. Generate the preview again.")
            return self._write_client_report(identifier, document, output_format)

        if progress:
            progress("Client report · findings, actions, indicators")

        folder = self.library.folder(identifier)
        if preview:
            selected(folder, "report", template_token)
        data = self.library.read(identifier)
        prefix = "Rapport d’investigation" if language == "fr" else "Investigation report"
        clean = (title or "").strip() or f"{prefix} — {data.get('name') or identifier[:8]}"
        if preview:
            from fireblade.web.report_drafts import validate_title

            clean = validate_title(clean)
        workspace = case_workspace.load(folder)
        analyses = self._analyses(data)
        tracking.restore_observation_rows(folder, workspace)
        events = workspace.get("evidence_events", [])
        detector_sources = set()
        if any(event.get("verdict") == "confirmed" for event in events):
            detector_sources = client_report_scope.detector_records(
                folder, chain(analyses, self._analyses(data, closed=True))
            )
        findings = self.findings(identifier)[0] if include_findings else None
        information = case_information.details(self, identifier)
        selection = client_report_scope.select(
            workspace,
            events,
            chain(tracking.inventory(folder), workspace.get("disk_files", [])),
            documents=[entry for entry in analyses if entry["found"]],
            detector_sources=detector_sources,
            findings=findings,
            archives=information["archives"],
            language=language,
        )
        scope = selection["scope"]
        coverage = None
        if include_coverage:
            try:
                coverage = self._load_coverage(identifier)
                if language == "en":
                    coverage = english.data(coverage)
            except (OSError, ValueError, ServiceError):
                coverage = {"available": False}
        markup = client_documents.render_client_report(
            data.get("name") or identifier[:8],
            workspace,
            selection,
            language=language,
            title=clean,
            description=description,
            coverage=coverage,
            analyst=analyst,
            anonymous=bool(redactions),
            display_timezone=data.get("display_timezone", "UTC"),
            case_information=information,
        )
        markup, safe_title, replacements = redact(
            markup,
            clean,
            [] if redactions is None else redactions,
        )
        if preview:
            safe_title = validate_title(safe_title)
        result = {
            "html": markup,
            "title": safe_title,
            "scope": scope,
            "findings": scope["detector_groups"] or 0,
            "analyses": scope["analyses"],
            "actions": scope["actions_included"],
            "indicators": scope["indicators_included"],
            "replacements": replacements,
            "template_token": template_token,
        }
        if preview:
            token = uuid.uuid4().hex
            now = clock.monotonic()
            with self._lock:
                self._client_previews = {
                    key: entry for key, entry in self._client_previews.items() if entry[1] > now
                }
                if len(self._client_previews) >= 4:
                    del self._client_previews[next(iter(self._client_previews))]
                self._client_previews[token] = (identifier, now + 900, result)
            return {**result, "preview_token": token}
        return self._write_client_report(identifier, result, output_format)

    def _write_client_report(self, identifier, document, output_format):
        from fireblade.core import client_report
        from fireblade.web import client_documents
        from fireblade.web.export_templates import selected

        case_folder = self.library.folder(identifier)
        template = selected(case_folder, "report", document["template_token"])
        folder = case_folder / "reports"
        target = folder / (
            datetime.now(UTC).strftime("client-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8] + ".html"
        )
        folder.mkdir(parents=True, exist_ok=True)
        client_report.write(target, document, pdf=False)
        if output_format == "docx":
            target = target.with_suffix(".docx")
            target.write_bytes(
                client_documents.word(document["html"], document["title"], template=template)
            )
        elif output_format == "pdf":
            target = target.with_suffix(".pdf")
            client_documents.pdf(document["html"], document["title"], target, template=template)
        elif output_format == "odt":
            target = target.with_suffix(".odt")
            client_documents.odt(document["html"], document["title"], target, template=template)
        return {
            "name": target.name,
            "path": str(target),
            **{
                key: document[key]
                for key in (
                    "findings",
                    "analyses",
                    "actions",
                    "indicators",
                    "replacements",
                )
            },
            **({"scope": document["scope"]} if "scope" in document else {}),
            "url": f"/api/cases/{identifier}/reports/{target.name}",
        }

    def _finding_sources(self, folder: Path) -> tuple[bool, list]:
        """Resolve the current alert outputs of each collection against this case's files."""
        sources = []
        recorded = False
        for collection, receipt in self._recorded_import_reports(folder)[0]:
            detection = self._completed_detection(receipt)
            if detection is None:
                continue
            recorded = True
            outputs = detection.get("outputs") or ([{}] if detection.get("analysis") else [])
            for position, item in enumerate(outputs):
                analysis = item.get("analysis") if isinstance(item, dict) else None
                if position == 0 and not analysis:
                    analysis = detection.get("analysis")
                db = None
                if analysis:
                    name = Path(str(analysis).replace("\\", "/")).name
                    candidate = (collection / "analyses" / name).resolve()
                    if candidate.is_relative_to(collection.resolve()) and candidate.is_file():
                        db = candidate
                csv_paths = self._detection_csvs(collection, {"outputs": [item]})
                csv_path = csv_paths[0] if csv_paths else None
                if db or csv_path:
                    sources.append((db, csv_path, collection.name))
        return recorded, sources

    def _legacy_finding_entry(self, identifier: str, entries: list[dict]) -> dict | None:
        # Standalone or older imported alerts have no collection receipt.
        for entry in reversed(entries):
            if "hayabusa" in str(entry.get("source") or "").casefold():
                return entry
        with self._lock:
            for key in [item for item in self._open if item[0] == identifier]:
                with suppress(KeyError, OSError, ValueError):
                    self._open.pop(key).close()
        for entry in reversed(entries):
            if any(name.casefold() == "ruletitle" for name in self._headers_of(entry["path"])):
                return entry
        return None

    @staticmethod
    def _finding_identity(folder, path, info):
        source = Path(path).resolve()
        record = (
            source.relative_to(folder).as_posix()
            if source.is_relative_to(folder)
            else source.as_posix()
        )
        return json.dumps([record, info.get("sha256"), info.get("sheet")], ensure_ascii=True)

    @staticmethod
    def _group_finding_analysis(case: Case, *, source_identity="") -> tuple[list, int, str]:
        from fireblade.core.findings import group_alerts, group_alerts_sql

        with case.lock, case.operation():
            count = int(case.count(View()))
            try:
                groups, _ = group_alerts_sql(case, source_identity=source_identity)
                return groups, count, ""
            except (ValueError, KeyError, OSError) as exc:
                error = f"{type(exc).__name__}: {exc}"[:200]
                rows = []
                for offset in range(0, count, 2000):
                    for row in case.page(View(), offset=offset, limit=2000):
                        rows.append(dict(zip(("__row_id", *case.headers), row)))
                groups, _ = group_alerts(rows, source_identity=source_identity)
                for group in groups:
                    group.samples = [rows[index]["__row_id"] for index in group.samples]
                return groups, count, error

    @_case_operation
    def _read_findings(self, identifier: str) -> tuple[list, list, dict]:
        from fireblade.core.findings import INCIDENT_WINDOW_SECONDS, _incidents, group_alerts

        folder = self.library.folder(identifier)
        entries = [
            entry for entry in self._analyses(self.library.read(identifier)) if entry["found"]
        ]
        opened = {Path(entry["path"]).resolve(): entry for entry in entries}
        recorded, sources = self._finding_sources(folder)
        if not recorded:
            legacy = self._legacy_finding_entry(identifier, entries)
            if legacy:
                sources = [(Path(legacy["path"]).resolve(), None, "")]

        groups, origins, errors = [], [], []
        for db, csv_path, collection in sources:
            entry = opened.get(db)
            if entry is None and csv_path is not None:
                entry = next(
                    (entry for entry in entries if Path(entry["source"]).resolve() == csv_path),
                    None,
                )
            index = entry["index"] if entry else None
            label = entry["label"] if entry else f"Hayabusa alerts ({collection})"
            try:
                if entry:
                    case = self._case_for(identifier, index, entry)
                    found, count, error = self._group_finding_analysis(
                        case, source_identity=self._finding_identity(folder, case.path, case.info)
                    )
                elif db is not None:
                    with closing(Case(db, settings=self._settings(), read_only=True)) as case:
                        found, count, error = self._group_finding_analysis(
                            case,
                            source_identity=self._finding_identity(folder, case.path, case.info),
                        )
            except (duckdb.Error, ValueError, OSError, ServiceError) as exc:
                errors.append(f"{type(exc).__name__}: {exc}"[:200])
                index = entry = db = None
            if entry is None and db is None:
                if csv_path is None:
                    continue
                try:
                    with csv_path.open(
                        encoding="utf-8-sig", errors="replace", newline=""
                    ) as stream:
                        rows = list(csv.DictReader(stream))
                except (OSError, csv.Error) as exc:
                    errors.append(f"{type(exc).__name__}: {exc}"[:200])
                    continue
                label = f"{collection}/{csv_path.name}"
                found, _ = group_alerts(
                    rows, source_identity=self._finding_identity(folder, csv_path, {})
                )
                for group in found:
                    group.samples = [sample + 1 for sample in group.samples]
                count, error = len(rows), ""
            if error:
                errors.append(error)
            for group in found:
                group.analysis, group.source = index, label
                group.recorded_path = entry["recorded_path"] if entry else None
            groups.extend(found)
            origins.append((index, label, count))

        groups.sort(key=lambda group: (group.span(), -group.severity, group.title.casefold()))
        index, label, count = (
            origins[0]
            if len(origins) == 1
            else (
                None,
                f"Hayabusa alerts from {len(origins)} sources" if origins else "",
                sum(origin[2] for origin in origins),
            )
        )
        source = {
            "index": index,
            "label": label,
            "count": count,
            "receipts": recorded,
            "error": "; ".join(errors),
        }
        return groups, _incidents(groups, INCIDENT_WINDOW_SECONDS), source

    def findings(self, identifier: str) -> tuple[list, list]:
        """The grouped findings from the latest completed run of each collection."""
        groups, incidents, _source = self._read_findings(identifier)
        return groups, incidents

    def findings_view(self, identifier: str) -> dict:
        """The grouped findings with the analysis that owns each finding's rows."""
        groups, incidents, source = self._read_findings(identifier)
        return {
            "groups": [
                dict(
                    group.as_dict(),
                    analysis=group.analysis,
                    source=group.source,
                    recorded_path=group.recorded_path,
                )
                for group in groups
            ],
            "incidents": [item.as_dict() for item in incidents],
            "count": len(groups),
            "source": source["label"],
            "analysis": source["index"],
            "debug": {key: source[key] for key in ("index", "label", "count")},
            "error": source["error"],
        }

    def report_file(self, identifier: str, name: str) -> Path:
        if "/" in name or "\\" in name or name.startswith("."):
            raise ServiceError("Invalid report name.")
        path = self.library.folder(identifier) / "reports" / name
        if not path.is_file():
            raise ServiceError("Report not found.")
        return path

    # -- IOC hunting -------------------------------------------------------

    @_case_operation
    def ioc_scan(
        self,
        identifier: str,
        index: int | None,
        text: str,
        limit: int = 250000,
        all_analyses: bool = False,
        respect_filters: bool = False,
        include_subdomains: bool = True,
        declared_format: str | None = None,
        progress=None,
        live: dict | None = None,
        recorded_path: str | None = None,
    ) -> dict:
        """Hunt an indicator list over one analysis, or over the whole case: the desktop's own hunt.

        The core's `hunt` reads the analyses through a `WorkspaceReader` and writes a hunt store
        (indicators with their fields and rows counts, hits with their excerpt and source date)
        into the case's `IOC-hunts` folder, as the desktop does. An observation is never a
        verdict, and the evidence values are left untouched. `respect_filters` reads each
        analysis through the filter its view carries; `all_analyses` walks every analysis of the
        case instead of the one on screen.
        """
        from fireblade.core.ioc_hunt import parse_indicators
        from fireblade.core.ioc_results import hunt as core_hunt
        from fireblade.core.workspace_reader import WorkspaceReader

        batch = parse_indicators(text or "", format=declared_format)
        if not batch.indicators:
            detail = f" ({len(batch.rejected)} line(s) rejected)" if batch.rejected else ""
            raise ServiceError(f"No indicator was recognised in this text{detail}.")
        found = [item for item in self._analyses(self.library.read(identifier)) if item["found"]]
        snapshots = self._view_snapshots(identifier, respect_filters, live)
        if not all_analyses:
            wanted = [item["index"] for item in found]
            requested = 0 if index is None else index
            if type(requested) is not int or requested not in wanted:
                raise ServiceError("The selected analysis is unavailable.")
            position = wanted.index(requested)
            if recorded_path is not None and found[position]["recorded_path"] != recorded_path:
                raise ServiceError("The source analysis changed. Refresh the view before the hunt.")
            snapshots = snapshots[position : position + 1]
        if not snapshots:
            raise ServiceError("This case has no analysis to hunt in.")
        if not 1 <= int(limit) <= 5_000_000:
            raise ServiceError("The detail limit is between 1 and 5 000 000.")
        # The grid keeps the analyses it shows open, and DuckDB refuses a second connection with
        # another configuration: they are released first and reopen on the next request.
        self._release(identifier)
        reader = WorkspaceReader(snapshots)
        self._hunters[identifier] = reader
        try:
            store = core_hunt(
                reader,
                batch,
                self._hunt_root(identifier),
                include_subdomains=bool(include_subdomains),
                respect_filters=bool(respect_filters),
                hit_limit=int(limit),
                progress=progress or (lambda _text: None),
            )
        finally:
            self._hunters.pop(identifier, None)
        try:
            return self._hunt_payload(identifier, store, store.path.parent.name)
        finally:
            store.close()

    def ioc_list(self, text: str, declared_format: str | None = None) -> dict:
        """A list read as the desktop reads it: the normalised list for the box, and what was refused."""
        from fireblade.core.ioc_hunt import parse_indicators
        from fireblade.core.ioc_results import batch_text

        batch = parse_indicators(text or "", format=declared_format)
        return {
            "text": batch_text(batch),
            "valid": len(batch.indicators),
            "duplicates": batch.duplicates,
            "rejected": [
                {"line": item["line"], "reason": _english(item["reason"])}
                for item in batch.rejected[:10]
            ],
            "rejected_total": len(batch.rejected),
        }

    def _view_snapshots(self, identifier: str, respect_filters: bool, live: dict | None = None):
        """The analyses as snapshots, each carrying the filters its view saved (when they apply).

        What the grid shows now (``live``) replaces the saved view of the analysis on screen: the
        analyst asked about what they see, not about what was last stored.
        """
        shown = self._live_view(identifier, live) if respect_filters else None
        snapshots = []
        for entry in self._analyses(self.library.read(identifier)):
            if not entry["found"]:
                continue
            view = View()
            if respect_filters:
                stored = entry.get("view")
                if isinstance(stored, dict) and stored:
                    try:
                        view = View.from_json(json.dumps(stored))
                    except (ValueError, TypeError, KeyError):
                        view = View()
                if shown is not None and entry["index"] == int(live["index"]):
                    view = shown
            snapshots.append(
                AnalysisSnapshot(entry["path"], entry.get("source_info") or {}, view, b"")
            )
        return snapshots

    def ioc_stop(self, identifier: str) -> dict:
        """The desktop's Interrupt: the running hunt stops, what was kept before it stays."""
        reader = self._hunters.get(identifier)
        if reader is None:
            return {"stopped": False}
        reader.interrupt()
        return {"stopped": True}

    @_case_operation
    def _release(self, identifier: str) -> None:
        before = self._timeline_stamps_before(identifier)
        paths = set()
        with self._lock:
            for open_key in [item for item in self._open if item[0] == identifier]:
                try:
                    case = self._open.pop(open_key)
                    paths.add(str(case.path))
                    case.close()
                except Exception:
                    pass
        self._refresh_timeline_stamps(identifier, before, paths)
        self._invalidate_timelines(identifier)

    def _invalidate_timelines(self, identifier: str) -> None:
        with self._timeline_lock:
            for key in [item for item in self._timelines if item[0] == identifier]:
                try:
                    self._timelines.pop(key).close()
                except Exception:
                    pass

    def _hunt_root(self, identifier: str) -> Path:
        self.library.read(identifier)
        return self.library.folder(identifier) / "IOC-hunts"

    def _hunt_store(self, identifier: str, name: str):
        from fireblade.core.ioc_results import HuntStore

        if not re.fullmatch(r"[0-9a-f]{32}", name or ""):
            raise ServiceError("Invalid hunt name.")
        path = self._hunt_root(identifier) / name / "results.sqlite"
        if not path.is_file():
            raise ServiceError("Hunt not found.")
        return HuntStore(path)

    def _hunt_payload(
        self,
        identifier: str,
        store,
        name: str,
        offset: int = 0,
        ioc: int | None = None,
        groups=(),
        path=(),
    ) -> dict:
        """One hunt as the page reads it: the indicators with their counts and a page of details."""
        from fireblade.core.ioc_hunt import KINDS
        from fireblade.core.ioc_results import batch_text

        meta = dict(store.metadata)
        listing = store.indicators()
        page = store.page(max(0, int(offset)), ioc=ioc, groups=groups, path=path)
        sources = store.sources()
        entries = {
            str(Path(str(item["path"])).resolve()): item
            for item in self._analyses(self.library.read(identifier))
            if item["found"]
        }

        def analysis_of(path: str):
            entry = entries.get(str(Path(path).resolve()))
            return (entry["index"], entry["label"]) if entry else (None, "")

        hits = []
        for row in page["rows"]:
            index, label = analysis_of(row[14])
            hits.append(
                {
                    "id": row[0],
                    "ioc": row[1],
                    "source": row[2],
                    "analysis": index,
                    "analysis_label": label or Path(row[14]).name,
                    "row_id": json_value(row[3]),
                    "column": row[4],
                    "column_name": row[5],
                    "observed": row[6],
                    "excerpt": row[7],
                    "when": row[8],
                    "rule": english.english_text(row[9]),
                    "kind": row[10],
                    "indicator": row[11],
                    "original": row[12],
                }
            )
        by_kind: dict[str, int] = {}
        for row in listing:
            by_kind[row[1]] = by_kind.get(row[1], 0) + int(row[5] or 0)
        return {
            "hunt": name,
            "groups": page.get("groups"),
            "group_sources": {
                str(item["id"]): analysis_of(item["path"])[1] or Path(item["path"]).name
                for item in sources
            }
            if groups
            else {},
            "indicators": len(listing),
            "list": [
                {
                    "id": row[0],
                    "kind": row[1],
                    "kind_label": english.english_text(KINDS.get(row[1], row[1])),
                    "value": row[2],
                    "original": row[3],
                    "label": row[4],
                    "fields": row[5],
                    "rows": row[6],
                    "details": row[7],
                }
                for row in listing
            ],
            "scanned": meta.get("scanned_rows", 0),
            "matching_fields": meta.get("matching_fields", 0),
            "stored_hits": meta.get("stored_hits", 0),
            "status": meta.get("status", ""),
            "started": meta.get("started", ""),
            "truncated": bool(meta.get("truncated")),
            "rejected": meta.get("rejected", 0),
            "rejected_lines": [
                {
                    "line": item.get("line"),
                    "value": item.get("value", ""),
                    "reason": english.english_text(str(item.get("reason", ""))),
                }
                for item in store.batch().rejected
            ],
            "duplicates": meta.get("duplicates", 0),
            "respect_filters": bool(meta.get("respect_filters")),
            "include_subdomains": bool(meta.get("include_subdomains", True)),
            "hit_limit": meta.get("hit_limit"),
            "errors": [
                {"path": Path(item["path"]).name, "error": _english(item["error"])}
                for item in meta.get("errors") or []
            ],
            "count": page["count"],
            "offset": max(0, int(offset)),
            "page_size": store.PAGE_SIZE,
            "selected": ioc,
            "hits": hits,
            "by_kind": by_kind,
            "per_analysis": [
                {
                    "analysis": analysis_of(item["path"])[0],
                    "label": analysis_of(item["path"])[1] or Path(item["path"]).name,
                    "scanned": item["scanned"],
                    "total": item["total"],
                    "complete": item["complete"],
                    "error": _english(item["error"]) if item["error"] else "",
                }
                for item in sources
            ],
            "all_analyses": len(sources) > 1,
            "text": batch_text(store.batch()),
            "saved": name,
        }

    def hunts(self, identifier: str) -> dict:
        """The hunts saved with the case: the desktop's "Chasses enregistrées"."""
        from fireblade.core.ioc_results import discover_hunts

        found, errors = discover_hunts(self._hunt_root(identifier))
        summaries = []
        for item in found[:50]:
            name = Path(item["path"]).parent.name
            try:
                with closing(self._hunt_store(identifier, name)) as store:
                    with store.lock:
                        indicators = store.db.execute("SELECT count(*) FROM indicators").fetchone()[
                            0
                        ]
            except (ServiceError, OSError, ValueError) as exc:
                errors.append(str(exc))
                indicators = None
            summaries.append(
                {
                    "name": name,
                    "started": item.get("started", ""),
                    "status": item.get("status", ""),
                    "indicators": indicators,
                    "hits": item.get("stored_hits", 0),
                    "scanned": item.get("scanned_rows", 0),
                }
            )
        return {
            "hunts": summaries,
            "errors": [_english(item) for item in errors],
        }

    def hunt(
        self,
        identifier: str,
        name: str,
        offset: int = 0,
        ioc: int | None = None,
        groups=(),
        path=(),
    ) -> dict:
        """A saved hunt replayed from its store: no analysis is read again."""
        store = self._hunt_store(identifier, name)
        try:
            return self._hunt_payload(
                identifier, store, name, offset=offset, ioc=ioc, groups=groups, path=path
            )
        finally:
            store.close()

    @_case_operation
    def hunt_hit_source(self, identifier: str, name: str, hit_id: int) -> dict:
        """Locate a saved match in the current layout from its original evidence position."""
        with closing(self._hunt_store(identifier, name)) as store:
            hit = store.hit_source(hit_id)
        if hit is None:
            raise ServiceError("This match is no longer in the saved hunt.")
        row, recorded, info = hit
        folder = self.library.folder(identifier)
        path = (folder / recorded.replace("\\", "/")).resolve()
        source_hash = info.get("sha256")
        for entry in self._analyses(self.library.read(identifier)):
            if entry["found"] and Path(entry["path"]).resolve() == path:
                if source_hash and entry["source_info"].get("sha256") != source_hash:
                    raise ServiceError("The scanned analysis has changed. Run the hunt again.")
                return {
                    "analysis": entry["index"],
                    "row": row,
                    "recorded_path": entry["recorded_path"],
                }

        ranges = info.get("row_sources") or []
        if info.get("storage_format"):
            manifest = (folder / info["path"].replace("\\", "/")).resolve()
            if (
                not manifest.is_relative_to(folder)
                or not manifest.is_file()
                or manifest.stat().st_size > MAX_SESSION_BYTES
            ):
                raise ServiceError("The saved match's combined source references are unavailable.")
            ranges = json.loads(manifest.read_text(encoding="utf-8"))["sources"]
        if ranges:
            original = next(
                (
                    item
                    for item in ranges
                    if item["first_row"] <= row < item["first_row"] + item["rows"]
                ),
                None,
            )
            if original is None:
                raise ServiceError("The original record for this match could not be located.")
            recorded = original["path"]
            row -= original["first_row"] - 1
            path = (folder / recorded.replace("\\", "/")).resolve()
        member = grid_review.portable_aliases(folder).get(recorded)
        if member:
            candidate = (folder / member).resolve()
            if candidate.is_relative_to(folder) and candidate.is_file():
                path = candidate
        record = (
            path.relative_to(folder).as_posix() if path.is_relative_to(folder) else path.as_posix()
        )
        result = self.evidence_row(identifier, record, row)
        return {
            **result,
            "recorded_path": self._grid_session(identifier, result["analysis"])["recorded_path"],
            "reference": {"record": record, "line": row},
        }

    @_case_operation
    def hunt_export(self, identifier: str, name: str, summary: bool = False) -> tuple[Path, dict]:
        """The hunt as the desktop exports it: the details or the summary, with a verified receipt."""
        directory = Path(tempfile.mkdtemp(prefix="fbhunt-", dir=self._temporary_dir))
        target = directory / ("hunt-summary.csv" if summary else "hunt-details.csv")
        try:
            with closing(self._hunt_store(identifier, name)) as store:
                receipt = dict(store.export(target, summary=summary, receipt=True) or {})
            # Translate headers/verdicts only, streaming the entire file without
            # holding potentially millions of evidence rows in memory.
            translated = directory / "translated.csv"
            with (
                target.open(encoding="utf-8-sig", newline="") as source,
                translated.open("w", encoding="utf-8-sig", newline="") as out,
            ):
                reader = csv.reader(source)
                header = next(reader, None)
                if header is not None:
                    words = [i for i, field in enumerate(header) if field in ("État", "Méthode")]
                    writer = csv.writer(out, lineterminator="\r\n")
                    writer.writerow([_english(field) for field in header])
                    for row in reader:
                        for position in words:
                            if position < len(row):
                                row[position] = _english(row[position])
                        writer.writerow(row)
            if header is not None:
                translated.replace(target)
                with target.open("rb") as stream:
                    receipt["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
                receipt["translated"] = True
            else:
                translated.unlink()
            self._own_download(identifier, target)
            return target, receipt
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise

    # -- timeline ----------------------------------------------------------

    # -- coverage and diagnostics ------------------------------------------

    COVERAGE_PROFILES = ("observed", "windows", "linux", "linux_logs")

    def _coverage_path(self, identifier: str) -> Path:
        return self.library.folder(identifier) / "coverage-last.json"

    def _case_inventory_paths(self, folder: Path):
        directories = self._recorded_import_directories(folder)
        # Older portable cases number their collections and may have no registry entry.
        directories.update(path.parent for path in folder.glob("collections/*/collection.json"))
        return sorted(
            path
            for directory in directories
            if self._collection_key(folder, directory)
            and not (path := directory / "collection.json").is_symlink()
        )

    def _coverage_context(self, identifier: str) -> str:
        """Fingerprint the checked scope, including unavailable sources and receipt revisions."""
        data = self.library.read(identifier)
        folder = self.library.folder(identifier)
        entries = [
            dict(
                path=item["recorded_path"],
                closed=item["closed"],
                source=item["source_info"],
                timestamps=(item.get("view") or {}).get("timestamp_columns", []),
                analysis_stamp=file_identity(item["path"]) if item["found"] else None,
                wal_stamp=file_identity(item["path"] + ".wal") if item["found"] else None,
                source_stamp=file_identity(item["source"]) if item["source"] else None,
            )
            for item in self._search_entries(data)
        ]
        inventories = [
            (str(path), file_identity(path)) for path in self._case_inventory_paths(folder)
        ]
        material = json.dumps(
            [
                entries,
                inventories,
                sorted(self.import_storage.unavailable(folder).values()),
                timeline_views.saved_clocks(folder),
            ],
            sort_keys=True,
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def _load_coverage(self, identifier: str) -> dict:
        from fireblade.core import coverage as coverage_core

        report = coverage_core.load_report(self._coverage_path(identifier))
        # Old checks do not establish the Host scope either, and must be
        # refreshed instead of being presented as current.
        report["stale"] = report.get("host_context") != self._coverage_context(identifier)
        folder = self.library.folder(identifier)
        report["unavailable_destinations"] = sorted(
            self.import_storage.unavailable(folder).values()
        )
        return report

    @_case_operation
    def coverage(
        self,
        identifier: str,
        expected: str = "observed",
        expected_tools=None,
        verify_hashes: bool = False,
        deep_checks: bool = True,
    ) -> dict:
        """The desktop's "Vérification des imports et diagnostics", over this case.

        The same core audit the desktop runs: every analysis is reopened, its source
        re-measured, its readers and families collected, and what could not be
        attested is written down as a finding with its impact and the fix.
        """
        from fireblade.core import coverage as coverage_core
        from fireblade.core.workspace_reader import WorkspaceReader

        if not isinstance(expected, str) or expected not in coverage_core.EXPECTED:
            raise ServiceError(f"Unknown coverage profile: {expected}")
        snapshots = self._snapshots(identifier, include_closed=True, include_missing=True)
        if not snapshots:
            raise ServiceError("This case has no analysis to check yet.")
        collections = []
        folder = self.library.folder(identifier)
        for inventory in self._case_inventory_paths(folder):
            try:
                collections.append(json.loads(inventory.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                collections.append(None)  # The coverage audit reports an invalid inventory.
        # DuckDB refuses a second connection with another configuration: the grid keeps the
        # analyses it shows open, and the timeline keeps its index open, so both are closed
        # first (they reopen on the next request). Without it the audit reports an error on an
        # analysis that is perfectly readable.
        self._release(identifier)
        checked_context = self._coverage_context(identifier)
        reader = WorkspaceReader(snapshots)
        report = coverage_core.audit(
            reader,
            collections=collections,
            verify_hashes=bool(verify_hashes),
            expected=expected,
            expected_tools=list(expected_tools) if expected_tools else None,
            deep_checks=bool(deep_checks),
        )
        report["host_context"] = checked_context
        report["stale"] = checked_context != self._coverage_context(identifier)
        report["unavailable_destinations"] = sorted(
            self.import_storage.unavailable(folder).values()
        )
        saved = False
        try:
            coverage_core.save_report(self._coverage_path(identifier), report)
            saved = True
        except (OSError, ValueError):
            saved = False
        return {
            "report": self._name_findings(identifier, english.data(report)),
            "counts": report.get("counts") or {},
            "profiles": list(coverage_core.EXPECTED),
            "families": list(coverage_core.EXPECTED.get(expected) or []),
            "analyses": len(snapshots),
            "saved": saved,
        }

    def _name_findings(self, identifier: str, report: dict) -> dict:
        """The findings of a coverage report, each with the name its analysis has on screen:
        the audit knows an analysis by the file that holds it, which means nothing to read."""
        try:
            names = {
                str(Path(entry["path"]).resolve()): entry["label"]
                for entry in self._analyses(self.library.read(identifier))
            }
        except (ServiceError, ValueError, OSError, KeyError):
            return report
        for item in report.get("findings") or []:
            try:
                label = names.get(str(Path(str(item.get("path", ""))).resolve()))
            except (OSError, ValueError):
                label = None
            if label:
                item["label"] = label
        return report

    @_case_operation
    def coverage_report(self, identifier: str, *, missing_ok=False) -> dict:
        """The last check kept with the case, for reading without running one again."""
        from fireblade.core import coverage as coverage_core

        self.library.read(identifier)
        path = self._coverage_path(identifier)
        if not path.exists():
            if missing_ok:
                return {"report": None, "kept": False}
            raise ServiceError("No coverage check has been kept for this case yet.")
        report = self._load_coverage(identifier)
        return {
            "report": self._name_findings(identifier, english.data(report)),
            "counts": report.get("counts") or {},
            "profiles": list(coverage_core.EXPECTED),
            "saved": True,
        }

    @_case_operation
    def coverage_export(self, identifier: str, as_csv: bool = False, created=None) -> bytes:
        from fireblade.core import coverage as coverage_core

        path = self._coverage_path(identifier)
        if not path.is_file():
            raise ServiceError("Run the coverage check before exporting its report.")
        report = self._load_coverage(identifier)
        if created is not None and report.get("created") != created:
            raise ServiceError("The saved check changed. Refresh the coverage panel.")
        if as_csv and report["stale"]:
            raise ServiceError(
                "This coverage check is out of date. Run it again before exporting the CSV."
            )
        report = english.data(report)
        with tempfile.TemporaryDirectory(prefix="fbcoverage-") as directory:
            target = Path(directory) / ("coverage.csv" if as_csv else "coverage.json")
            coverage_core.export_report(target, report)
            if as_csv:
                _rename_csv_header(target, COVERAGE_HEADER)
            return target.read_bytes()

    @_case_operation
    def _live_view(self, identifier: str, live: dict | None) -> View | None:
        """The filters the analyst has on screen, as the core's View.

        The Host client keeps the search, the column filters and the advanced filter in the page,
        not in the stored session, so "respect the filter" must be told what they are. They
        are those of the analysis the grid is showing: the other analyses have none to respect.
        """
        if not isinstance(live, dict) or live.get("index") is None:
            return None
        from fireblade.core.models import condition_from_dict

        case = self._recorded_case(identifier, int(live["index"]), live.get("recorded_path"))
        view = View(search=str(live.get("search") or ""), filters=[])
        view.bookmarks_only = bool(live.get("bookmarks_only"))
        for item in live.get("filters") or []:
            operator = str(item.get("operator"))
            column = int(item.get("column"))
            if operator not in OPERATORS or not 0 <= column < len(case.headers):
                raise ServiceError("A filter on screen does not fit this analysis.")
            view.filters.append(Filter(column, operator, str(item.get("value", ""))))
        if live.get("expression"):
            view.expression = condition_from_dict(_raw_condition(case, live["expression"]))
        return view

    def _snapshots(
        self,
        identifier: str,
        shown: View | None = None,
        shown_index: int | None = None,
        *,
        include_closed=False,
        include_missing=False,
    ):
        """The case's analyses as snapshots, with the source record the timeline needs.

        `shown` is the view of the analysis the grid is showing, `shown_index`.
        """
        data = self.library.read(identifier)
        snapshots = []
        entries = self._search_entries(data) if include_closed else self._analyses(data)
        for entry in entries:
            if not entry["found"] and not include_missing:
                continue
            view = shown if shown is not None and entry["index"] == shown_index else View()
            if not view.timestamp_columns:
                # A profile declares which fields carry time independently of its grid filters.
                view.timestamp_columns = list(
                    (entry.get("view") or {}).get("timestamp_columns") or []
                )
            path = entry["path"]
            if not entry["found"]:
                candidate = Path(entry["recorded_path"].replace("\\", "/"))
                path = str(
                    candidate
                    if candidate.is_absolute()
                    else self.library.folder(identifier) / candidate
                )
            snapshots.append(AnalysisSnapshot(path, entry.get("source_info") or {}, view, b""))
        return snapshots

    def _headers_of(self, path) -> list[str]:
        """The columns of an analysis, for the date selector."""
        return self._header_names(path)[0]

    def _header_names(self, path) -> tuple[list[str], list[str]]:
        """The stored column names of an analysis and the names the analyst reads.

        One opening of the file for both: the timeline asks for them once per source.
        """
        if not path or not Path(str(path)).is_file():
            return [], []
        try:
            case = Case(Path(str(path)), settings=self._settings(), shared_read=True)
        except (OSError, ValueError):
            return [], []
        try:
            return list(case.headers), column_labels(case)
        finally:
            try:
                case.close()
            except Exception:
                pass

    def _timeline_source(self, item: dict, choice, analysis_index: int) -> dict:
        """One source of the timeline, with the columns its date can be read from."""
        from fireblade.core.timeline import split_date_time

        headers, labels = self._header_names(item.get("path"))
        shown = dict(zip(headers, labels))
        source = {
            key: item.get(key)
            for key in (
                "id",
                "name",
                "original",
                "rows",
                "dated",
                "undated",
                "naive",
                "timezone",
                "date_order",
                "column",
                "column_name",
                "combined",
                "clock_fields",
                "clock_counts",
                "empty_dates",
                "invalid_dates",
                "invalid_examples",
                "example",
                "error",
            )
        }
        if "/results/organisation-" in str(item.get("original") or item.get("path") or "").replace(
            "\\", "/"
        ):
            # A family Kogarasu organised is named in the core's language; a file the analyst
            # brought is evidence and keeps its name.
            name = str(source.get("name") or "")
            stem, dot, extension = name.rpartition(".")
            source["name"] = (english.english_text(stem) + dot + extension) if dot else name
        source.update(
            analysis_index=analysis_index,
            headers=headers,
            labels=labels,
            column_label=shown.get(item.get("column_name") or "", item.get("column_name")),
            split=bool(headers and split_date_time(headers)),
            chosen=choice.get("column", "auto") if isinstance(choice, dict) else choice,
            date_help=grid_review.date_help(headers),
        )
        return source

    def _split_available(self, path) -> bool:
        from fireblade.core.timeline import split_date_time

        headers = self._headers_of(path)
        return bool(headers and split_date_time(headers))

    def _date_options(
        self, analyses: dict, dates: dict
    ) -> tuple[dict[str, object], dict[str, str], dict[str, str]]:
        """Turn the analyst's choices into the core's per-analysis specification."""
        from fireblade.core.timeline import DATE_TIME
        from fireblade.core.timestamps import source_timezone

        if not isinstance(dates, dict):
            raise ServiceError("The date options must be an object.")
        options: dict[str, object] = {}
        zones: dict[str, str] = {}
        orders: dict[str, str] = {}
        for key, value in dates.items():
            try:
                index = int(key)
            except (TypeError, ValueError) as exc:
                raise ServiceError("A date option names no analysis.") from exc
            if index not in analyses:
                raise ServiceError("A date option names an analysis outside the case.")
            path = analyses[index]["path"]
            if not path:
                continue
            if isinstance(value, dict):
                zone = source_timezone(value.get("timezone", "UTC"))
                if zone != "UTC":
                    zones[path] = zone
                order = value.get("date_order", "auto")
                if order not in ("auto", "dmy", "mdy"):
                    raise ServiceError("Choose automatic, day/month/year or month/day/year.")
                orders[path] = order
                value = value.get("column", "auto")
            if value in ("auto", "", None):
                continue
            if value == "none":
                options[path] = None
            elif value == "split":
                options[path] = DATE_TIME
            else:
                # A column name, resolved against that analysis: the core reads an
                # index, and a wrong one would silently make every row undated.
                headers = self._headers_of(path)
                match = next(
                    (
                        position
                        for position, name in enumerate(headers)
                        if name.casefold() == str(value).casefold()
                    ),
                    None,
                )
                if match is None:
                    raise ServiceError(f"No column named {value} in that analysis.")
                options[path] = match
        return options, zones, orders

    @_case_operation
    def timeline_result_grid(self, identifier, options):
        from fireblade.core.timeline import utc_label

        start, end = options.get("start"), options.get("end")
        if start is not None and end is not None and int(start) > int(end):
            raise ServiceError("The timeline window starts after its end.")
        filters = {
            "include_undated": bool(options.get("include_undated")),
            "grouping": self._timeline_grouping(
                options.get("groups") or [], options.get("group_path") or []
            ),
            "column_filters": timeline_column_options(
                options.get("column_filters"), options.get("sort", "date")
            ),
        }
        if options.get("sources") is not None:
            filters["sources"] = [int(item) for item in options["sources"]]
        if options.get("text"):
            filters.update(
                text=options["text"],
                kind=options.get("kind") or "text",
                exact=bool(options.get("exact")),
            )
        if options.get("bookmarks"):
            filters["bookmarks"] = True
        if start is not None:
            filters["start"] = int(start)
        if end is not None:
            filters["end"] = int(end)

        with self._timeline_lock:
            store = self._timeline_store(
                identifier,
                options.get("dates"),
                respect_filters=bool(options.get("respect_filters")),
                live=options.get("live"),
                progress=getattr(self._local, "task_progress", None),
            )
            where, args = store.where(**filters)
            order, bindings = store._order(
                options.get("sort", "date"), bool(options.get("descending"))
            )
            sources = {source["id"]: source for source in store.host_sources}

            def records():
                with store.lock:
                    rows = store.db.execute(
                        "SELECT source,row_id,time_ns,source_time,summary,note,clock_field,"
                        "clock_status,clock_zone,clock_offset FROM events" + where + order,
                        [*args, *bindings],
                    )
                    while batch := rows.fetchmany(512):
                        for (
                            source_id,
                            row,
                            ns,
                            original,
                            summary,
                            note,
                            field,
                            status,
                            zone,
                            offset,
                        ) in batch:
                            source = sources[source_id]
                            yield (
                                (
                                    utc_label(ns),
                                    source["name"],
                                    row,
                                    summary,
                                    note,
                                    original,
                                    field,
                                    status,
                                    zone,
                                    offset,
                                ),
                                {
                                    "case": identifier,
                                    "analysis": source["analysis_index"],
                                    "recorded_path": source["recorded_path"],
                                    "row": row + source["row_offset"],
                                },
                            )

            return self._make_result_grid(
                identifier,
                "Timeline events",
                (
                    "Date UTC",
                    "Analysis",
                    "Source row",
                    "Summary",
                    "Note",
                    "Source time",
                    "Date field",
                    "Clock status",
                    "Clock zone",
                    "UTC offset (seconds)",
                ),
                records(),
                shared_reads=True,
            )

    @_case_operation
    def timeline(self, *args, **kwargs) -> dict:
        """Counts the case's rows over time (see `_timeline`), one request at a time."""
        with self._timeline_lock:
            return self._timeline(*args, **kwargs)

    def _timeline(
        self,
        identifier: str,
        start: int | None = None,
        end: int | None = None,
        offset: int = 0,
        text: str = "",
        kind: str = "text",
        exact: bool = False,
        bookmarks: bool = False,
        dates: dict | None = None,
        include_undated: bool = False,
        respect_filters: bool = False,
        progress=None,
        live: dict | None = None,
        sources: list[int] | None = None,
        rebuild: bool = False,
        groups: list[str] | None = None,
        group_path: list[str | None] | None = None,
        bins: int = 120,
        column_filters: dict | None = None,
        sort: str = "date",
        descending: bool = False,
        rows_only: bool = False,
        reuse_only: bool = False,
        analysis_scope: tuple[int, str] | None = None,
    ) -> dict:
        """Counts the case's rows over time with the desktop's own TimelineStore.

        `dates` says how each analysis is read: `{"<index>": "none" | "split" |
        "<column name>"}`. An analysis it does not name keeps the detection, which
        is what the desktop does when the analyst has not chosen a column.
        """
        column_filters = timeline_column_options(column_filters, sort)
        if start is not None and end is not None and int(start) > int(end):
            raise ServiceError("The timeline window starts after its end.")
        store = self._timeline_store(
            identifier,
            dates,
            respect_filters=respect_filters,
            progress=progress,
            live=live,
            rebuild=rebuild,
            reuse_only=reuse_only,
            analysis_scope=analysis_scope,
        )
        if store is None:
            return {"needs_build": True}
        groups, group_path = groups or [], group_path or []
        filters = {
            "include_undated": bool(include_undated),
            "grouping": self._timeline_grouping(groups, group_path),
            "column_filters": column_filters,
        }
        if sources is not None:
            filters["sources"] = [int(item) for item in sources]
        if text:
            filters.update(text=text, kind=kind, exact=bool(exact))
        if bookmarks:
            filters["bookmarks"] = True
        # The page and the extent follow the window the analyst is looking at; the
        # histogram gets the window as its own bounds, not as a filter.
        windowed = dict(filters)
        if start is not None:
            filters["start"] = int(start)
        if end is not None:
            filters["end"] = int(end)
        page = (
            store.grouped(groups[len(group_path)], offset, **filters)
            if len(group_path) < len(groups)
            else store.page(offset, sort=sort, descending=descending, clock_details=True, **filters)
        )
        payload = {
            "sources": store.host_sources,
            "count": int(page["count"]),
            "groups": page.get("groups"),
            "page_size": store.PAGE_SIZE,
            "offset": int(offset),
            "rows": [
                [
                    int(row[0]),
                    int(row[1]),
                    int(row[2]) if row[2] is not None else None,
                    row[3],
                    row[4],
                    row[5] or "",
                    bool(row[6]),
                    bool(row[7]),
                    row[8],
                    str(row[2]) if row[2] is not None else None,
                    row[9],
                    row[10],
                    row[11],
                ]
                for row in page["rows"]
            ],
        }
        if rows_only:
            return payload
        low, high, total, dated = store.extent(**filters)
        payload["extent"] = {
            "start": low,
            "end": high,
            "ns": [str(value) if value is not None else None for value in (low, high)],
            "rows": int(total),
            "dated": int(dated),
        }
        if low is not None and high is not None:
            window_start = int(start if start is not None else low)
            window_end = int(end if end is not None else high)
            histogram = store.histogram(window_start, window_end, bins, **windowed)
            payload["histogram"] = {
                "start": histogram["start"],
                "end": histogram["end"],
                "width": histogram["width"],
                "ns": [str(histogram[key]) for key in ("start", "end", "width")],
                "bins": histogram["bins"],
                "rows": [[int(a), int(b), int(c), int(d)] for a, b, c, d in histogram["rows"]],
            }
            payload["window"] = {
                "start": window_start,
                "end": window_end,
                "ns": [str(window_start), str(window_end)],
            }
        return payload

    def _timeline_store(
        self,
        identifier: str,
        dates: dict | None = None,
        respect_filters: bool = False,
        progress=None,
        live: dict | None = None,
        rebuild: bool = False,
        reuse_only: bool = False,
        analysis_scope: tuple[int, str] | None = None,
    ):
        """The built index for this case and these date readings, cached (``rebuild`` reads it again)."""
        if dates is not None and not isinstance(dates, dict):
            raise ServiceError("The date options must be an object.")
        data = self.library.read(identifier)
        folder = self.library.folder(identifier)
        saved = timeline_views.saved_clocks(folder)
        choices = json.dumps([saved, dates or {}], sort_keys=True)
        key = (
            identifier,
            data["revision"],
            choices,
            bool(respect_filters),
            json.dumps(live, sort_keys=True) if respect_filters and live else "",
            analysis_scope,
        )
        store = None if rebuild else self._timelines.get(key)
        if store and store.host_stamps == timeline_views.file_stamps(store.host_files):
            return store
        entries = self._timeline_entries(data, active_grids=bool(dates))
        if analysis_scope is not None:
            entries = [
                entry
                for entry in entries
                if (entry["index"], entry["recorded_path"]) == analysis_scope
            ]
            if not entries:
                raise ServiceError(
                    "The source analysis changed. Refresh the grid before opening its timeline."
                )
        if not entries:
            raise ServiceError("This case holds no analysis.")
        cache = (
            folder / "timeline-index.duckdb"
            if analysis_scope is None and not dates and not respect_filters
            else None
        )
        if cache is not None and (
            cache.is_symlink() or cache.with_suffix(".duckdb.wal").is_symlink()
        ):
            cache = None
        if cache is not None and not rebuild:
            store = self._reuse_timeline_index(
                key, entries, cache, data.get("display_timezone", "UTC")
            )
            if store is not None:
                return store
        if reuse_only:
            return None
        chosen = {}
        for number, entry in enumerate(entries):
            stored = saved.get(
                entry["clock_path"],
                saved.get(timeline_views.clock_path(folder, entry["grid_path"]), "auto"),
            )
            value = (dates or {}).get(str(entry["index"]), stored)
            if isinstance(value, str) and isinstance(stored, dict):
                value = dict(stored, column=value)
            if value != "auto":
                chosen[str(number)] = value
        if dates:
            # Legacy requests name an active grid by its session index.
            self._date_options({entry["index"]: entry for entry in entries}, dates)
        options, zones, orders = self._date_options(dict(enumerate(entries)), chosen)
        shown = self._live_view(identifier, live) if respect_filters else None
        shown_index = int(live["index"]) if shown is not None else None
        snapshots = [
            AnalysisSnapshot(
                entry["path"],
                entry["source_info"],
                timeline_views.view_for(
                    entry,
                    respect_filters and entry["grid_path"] == entry["path"],
                    shown,
                    shown_index,
                ),
                b"",
            )
            for entry in entries
        ]
        if cache is not None:
            try:
                store = TimelineStore(folder)
            except (OSError, duckdb.IOException):
                cache = None
        if cache is None:
            store = TimelineStore(self._timeline_dir)
        try:
            reader = WorkspaceReader(
                snapshots, settings=replace(self._settings(), threads=1), shared_read=True
            )
            # The timeline writes a private index. Ordinary grid reads can keep
            # using the published session while the case gate excludes writers.
            with self._layout_copy(identifier, shared_reads=True):
                store.build(
                    reader,
                    columns=options,
                    timezones=zones,
                    date_orders=orders,
                    respect_filters=bool(respect_filters),
                    progress=progress or (lambda _text: None),
                )
            store.set_display_timezone(data.get("display_timezone", "UTC"))
            # Merged grids can contain notes made since the original file analyses
            # were written. Reflect the active bookmark ledger on a cold build.
            merged = {}
            for i, entry in enumerate(entries):
                if entry["path"] != entry["grid_path"]:
                    merged.setdefault(entry["grid_path"], {})[i] = entry
            for path, members in merged.items():
                with closing(Case(path, settings=self._settings(), shared_read=True)) as grid:
                    if respect_filters:
                        entry = next(iter(members.values()))
                        view = timeline_views.view_for(
                            dict(entry, view=entry["grid_view"]), True, shown, shown_index
                        )
                        timeline_views.filter_family(store, grid, members, view)
                    notes = grid.bookmarks()
                for i, entry in members.items():
                    source = store.sources[i]
                    existing = dict(
                        store.db.execute(
                            "SELECT row_id,NULL FROM events WHERE source=? AND bookmarked",
                            [source["id"]],
                        ).fetchall()
                    )
                    offset = entry["row_offset"]
                    existing.update(
                        {
                            row - offset: note
                            for row, note in notes.items()
                            if offset < row <= offset + entry["source_info"]["rows"]
                        }
                    )
                    store.update_bookmarks(entry["path"], existing)
            store.host_sources = [
                self._timeline_source(source, chosen.get(str(i), "auto"), entries[i]["index"])
                for i, source in enumerate(store.sources)
            ]
            self._bind_timeline(store, entries)
            store.host_stamps = timeline_views.file_stamps(store.host_files)
            store.display_labels = [
                source["name"] or str(source["id"]) for source in store.host_sources
            ]
            store.host_cache = cache
            store.host_choices = choices
            if cache is not None:
                timeline_views.save_index(store)
            for old, previous in list(self._timelines.items()):
                if (
                    old[0] == identifier
                    and (old[-1] is None) == (analysis_scope is None)
                    and bool(previous.host_cache) == bool(cache)
                ):
                    self._timelines.pop(old).close()
            if cache is not None:
                # Recover any WAL left by an interrupted Host before replacing its index.
                if cache.with_suffix(".duckdb.wal").exists():
                    try:
                        with closing(TimelineStore(existing=cache)):
                            pass
                    except (duckdb.Error, OSError):
                        store.host_cache = None
                if store.host_cache is not None:
                    store.publish(cache)
                    store.set_display_timezone(data.get("display_timezone", "UTC"))
        except BaseException:
            store.close()
            raise
        self._timelines[key] = store
        return store

    def _reuse_timeline_index(self, key, entries, cache, zone):
        identifier, _, choices, *_ = key
        paths = {entry["path"]: entry for entry in entries}
        files = tuple(
            sorted({entry[field] for entry in entries for field in ("path", "grid_path")})
        )
        identity = {timeline_views.input_identity(entry) for entry in entries}
        stamps = timeline_views.file_stamps(files)
        current = next(
            (
                (old, store)
                for old, store in self._timelines.items()
                if old[0] == identifier and store.host_cache == cache
            ),
            None,
        )
        if current:
            old, store = current
            if (
                store.host_choices != choices
                or store.host_identity != identity
                or store.host_files != files
                or store.host_stamps != stamps
            ):
                return None
            self._timelines.pop(old)
        elif cache.is_file():
            store = None
            try:
                store = TimelineStore(existing=cache)
                if not timeline_views.load_index(store, entries, choices):
                    store.close()
                    return None
            except (duckdb.Error, OSError, ValueError, TypeError, KeyError):
                if store is not None:
                    store.close()
                return None
        else:
            return None
        self._bind_timeline(store, [paths[source["path"]] for source in store.sources])
        store.host_stamps = stamps
        store.host_cache = cache
        store.display_labels = [
            source["name"] or str(source["id"]) for source in store.host_sources
        ]
        store.set_display_timezone(zone)
        self._timelines[key] = store
        return store

    def _timeline_entries(self, data, *, active_grids=False):
        return timeline_views.source_entries(
            data, self.library.folder(data["id"]), self._analyses(data), active_grids=active_grids
        )

    @staticmethod
    def _bind_timeline(store, entries):
        for host, entry in zip(store.host_sources, entries, strict=True):
            host.update(
                analysis_index=entry["index"],
                recorded_path=entry["recorded_path"],
                clock_path=entry["clock_path"],
                row_offset=entry["row_offset"],
                source_rows=entry["source_info"].get("rows"),
            )
        store.host_files = tuple(
            sorted({entry[field] for entry in entries for field in ("path", "grid_path")})
        )
        store.host_identity = {timeline_views.input_identity(entry) for entry in entries}

    @_case_operation
    def set_source_clock(self, identifier, payload):
        from fireblade.core import case_workspace
        from fireblade.core.timestamps import source_timezone

        reference = payload.get("recorded_path")
        data = self.library.read(identifier)
        # Filtered timelines use the active grid's fields. The ordinary timeline
        # can also choose individual source files while their family is merged.
        entries = self._timeline_entries(data) + self._timeline_entries(data, active_grids=True)
        entry = next((entry for entry in entries if entry["clock_path"] == reference), None)
        if entry is None and payload.get("migrate"):
            entry = next((e for e in reversed(entries) if e["recorded_path"] == reference), None)
            if entry is None:
                return {}
            reference = entry["clock_path"]
        if entry is None:
            raise ServiceError("This clock no longer belongs to an open evidence source.")
        choice = {
            "column": payload.get("column", "auto"),
            "timezone": source_timezone(payload.get("timezone", "UTC")),
        }
        if payload.get("date_order", "auto") != "auto":
            choice["date_order"] = payload["date_order"]
        self._date_options({0: entry}, {"0": choice})

        def save(workspace):
            clocks = workspace.setdefault("timeline_clocks", {})
            if payload.get("migrate") and reference in clocks:
                return
            if choice == {"column": "auto", "timezone": "UTC"}:
                clocks.pop(reference, None)
            else:
                clocks[reference] = choice

        case_workspace.mutate(self.library.folder(identifier), save)
        return choice

    @staticmethod
    def _timeline_grouping(groups, path):
        if (
            not isinstance(groups, list)
            or any(not isinstance(key, str) or key not in TIMELINE_GROUPS for key in groups)
            or len(set(groups)) != len(groups)
            or not isinstance(path, list)
            or len(path) > len(groups)
            or any(value is not None and not isinstance(value, str) for value in path)
        ):
            raise ServiceError("Invalid timeline grouping.")
        return list(zip(groups, path))

    @_case_operation
    def timeline_source_row(
        self, identifier: str, index: int, row_id: int, *, recorded_path: str | None = None
    ) -> dict:
        """The row a timeline entry came from, read in its own analysis."""
        case = self._recorded_case(identifier, index, recorded_path)
        entry = next(
            (
                item
                for item in self._analyses(self.library.read(identifier))
                if item["index"] == index
            ),
            {},
        )
        return self._source_row_payload(identifier, index, row_id, case, entry.get("label"))

    def _source_row_payload(self, identifier, index, row_id, case, label):
        with case.lock, case.operation():
            row = case.rows_by_ids([int(row_id)]).get(int(row_id))
            headers = list(case.headers)
        if row is None:
            raise ServiceError("This row is no longer in the analysis.")
        values = [json_value(value) for value in row[1:]]
        return {
            "analysis": index,
            "recorded_path": getattr(case, "review_recorded_path", None),
            "closed": getattr(case, "review_closed_index", None) is not None,
            "closed_index": getattr(case, "review_closed_index", None),
            "label": label or f"analysis {index}",
            "row_id": json_value(row[0]),
            "columns": headers,
            "values": values,
            "provenance": grid_review.provenance(case, values),
            "reference": self._evidence_reference(identifier, case, int(row_id)),
            "date_help": grid_review.date_help(headers),
            "date_conversions": [
                {
                    key: definition[key]
                    for key in ("name", "columns", "format", "timezone", "timezone_column")
                    if key in definition
                }
                for definition in case.derived
                if definition["operation"] == "timestamp"
            ],
        }

    @_case_operation
    def timeline_export(self, *args, **kwargs) -> tuple[bytes, dict]:
        """The timeline as a verified CSV (see `_timeline_export`), one request at a time."""
        with self._timeline_lock:
            return self._timeline_export(*args, **kwargs)

    def _timeline_export(
        self,
        identifier: str,
        start: int | None = None,
        end: int | None = None,
        text: str = "",
        kind: str = "text",
        exact: bool = False,
        bookmarks: bool = False,
        dates: dict | None = None,
        include_undated: bool = False,
        respect_filters: bool = False,
        live: dict | None = None,
        sources: list[int] | None = None,
        groups: list[str] | None = None,
        group_path: list[str | None] | None = None,
        column_filters: dict | None = None,
        sort: str = "date",
        descending: bool = False,
        return_path: bool = False,
    ) -> tuple[bytes | Path, dict]:
        """The timeline as the desktop exports it: verified rows, and a receipt.

        `TimelineStore.export_csv` writes the file, counts what it wrote and returns
        the SHA-256 of the content; a short write raises instead of returning.
        """
        column_filters = timeline_column_options(column_filters, sort)
        if start is not None and end is not None and int(start) > int(end):
            raise ServiceError("The timeline window starts after its end.")
        store = self._timeline_store(identifier, dates, respect_filters=respect_filters, live=live)
        filters = {
            "include_undated": bool(include_undated),
            "grouping": self._timeline_grouping(groups or [], group_path or []),
            "column_filters": column_filters,
        }
        if sources is not None:
            filters["sources"] = [int(item) for item in sources]
        if text:
            filters.update(text=text, kind=kind, exact=bool(exact))
        if bookmarks:
            filters["bookmarks"] = True
        if start is not None:
            filters["start"] = int(start)
        if end is not None:
            filters["end"] = int(end)
        folder = Path(tempfile.mkdtemp(prefix="fbtimeline-", dir=self._temporary_dir))
        target = folder / "timeline.csv"
        keep = False
        try:
            receipt = store.export_csv(
                target,
                receipt=True,
                header_labels=TIMELINE_HEADER,
                sort=sort,
                descending=descending,
                **filters,
            )
            if return_path:
                self._own_download(identifier, target)
                keep = True
                return target, english.data(receipt)
            return target.read_bytes(), english.data(receipt)
        finally:
            if not keep:
                shutil.rmtree(folder, ignore_errors=True)

    # -- importing ---------------------------------------------------------

    def _unavailable_collections(self, folder, data):
        unavailable = self.import_storage.unavailable(folder)
        if not unavailable:
            return {}
        return {
            path: unavailable[path.parent]
            for entry in data.get("collections") or ()
            if (path := folder / entry["path"]).parent in unavailable
        }

    @staticmethod
    def _unavailable_analysis(path, collections):
        if path.parent.name == "analyses" and path.suffix.casefold() in (".timeline", ".duckdb"):
            return collections.get(path.parent.parent, "")
        return ""

    def _read_case_session(self, folder, data, *, with_closed=False):
        unavailable = self._unavailable_collections(folder, data)
        result = read_session(
            folder / data["session"],
            with_closed=with_closed,
            retain_unavailable=(lambda target: self._unavailable_analysis(target, unavailable))
            if unavailable
            else None,
        )
        if not session_counts_match(data, result[0], result[2] if with_closed else None):
            raise ServiceError("The case session is incomplete. Restore it before continuing.")
        return result

    @_case_operation
    def _merge_session(
        self,
        identifier: str,
        session_path: Path,
        collections=None,
        active_collection=None,
        drop_under: Path | None = None,
        drop_paths=(),
        auto_profiles: bool = False,
        publishing=None,
        incoming_payload=None,
    ) -> tuple[int, int]:
        """Add a collection's documents to the case session; return (first index, count).

        `InvestigationLibrary.save` writes the list it is given: appending is the
        caller's job. Every import and every detection goes through here, so a
        second import or a run after an import never drops what was already open.
        """
        self._require_live_case(identifier, allow_shutting_down=True)
        data = self.library.read(identifier)
        folder = self.library.folder(identifier)
        earlier: list = []
        earlier_closed: list = []
        previous = data.get("session")
        if previous:
            try:
                earlier, _earlier_active, earlier_closed = self._read_case_session(
                    folder, data, with_closed=True
                )
            except (OSError, ValueError) as exc:
                raise ServiceError(
                    "The existing case session cannot be read. Restore its analyses before "
                    "adding another import. The original session has been kept."
                ) from exc
        incoming, active = ([], -1)
        if Path(session_path).is_file():
            if incoming_payload is None:
                incoming, active = read_session(Path(session_path))
            else:
                # Both dictionaries are owned by this publication and remain
                # read-only until the session is committed.
                incoming, active = snapshots_from_payload(
                    session_path, incoming_payload, copy_values=False
                )
        removed = False
        if (drop_under is not None or drop_paths) and incoming:
            original_count = len(earlier) + len(earlier_closed)
            # read_session/snapshots_from_payload already resolved and checked
            # all paths. Re-resolving the same 10k paths here needlessly walks
            # every parent directory, often several times per switch.
            incoming_paths = {item.path for item in incoming}
            boundary = drop_under.resolve() if drop_under is not None else None
            dropped = set(drop_paths)

            def keep(item):
                return item.path in incoming_paths or (
                    item.path not in dropped
                    and (boundary is None or not Path(item.path).is_relative_to(boundary))
                )

            earlier = [item for item in earlier if keep(item)]
            earlier_closed = [item for item in earlier_closed if keep(item)]
            removed = len(earlier) + len(earlier_closed) != original_count
        if not incoming:
            if collections is not None:
                self.library.record_collections(identifier, collections, data["revision"])
            return len(earlier), 0
        # A collection's session names every document it ever produced, so a second
        # run of the same collection would add the same analyses again. The path is
        # the identity of an analysis file.
        known = {item.path for item in chain(earlier, earlier_closed)}
        fresh = [
            (position, item) for position, item in enumerate(incoming) if item.path not in known
        ]
        if not fresh and not removed:
            if collections is not None:
                self.library.record_collections(identifier, collections, data["revision"])
            return len(earlier), 0
        combined = list(earlier) + [item for _position, item in fresh]
        new_active = next(
            (
                len(earlier) + number
                for number, (position, _item) in enumerate(fresh)
                if position == active
            ),
            len(combined) - 1,
        )
        active_index = new_active if 0 <= new_active < len(combined) else len(combined) - 1
        known = (
            [entry for entry in (data.get("collections") or []) if isinstance(entry, dict)]
            if collections is None
            else collections
        )
        # Indexes shift: no cached handle may survive the rewrite.
        self.close_case(identifier)
        if auto_profiles:
            prepared = {
                doc["path"]
                for doc in (incoming_payload or {}).get("documents", [])
                if doc.get("host_profile_prepared")
            }
            combined[len(earlier) :] = self._profile_imports(
                combined[len(earlier) :], publishing, prepared=prepared
            )
        if publishing:
            publishing(0.85)
        # The closed analyses belong to the case too: an import must not drop them.
        self.library.save(
            identifier,
            combined,
            active_index,
            known,
            active_collection if active_collection is not None else data.get("active_collection"),
            data.get("revision"),
            closed=earlier_closed,
        )
        return len(earlier), len(fresh)

    def _profile_imports(self, snapshots, publishing=None, *, prepared=()):
        """Use verified import headers and publish all presentation changes in one save."""
        from duckdb import Error as DuckDBError

        plans = {}
        for index, snapshot in enumerate(snapshots):
            if publishing and (index % 64 == 0 or index + 1 == len(snapshots)):
                publishing(0.2 + 0.6 * index / len(snapshots))
            if job_cancelled():
                break
            if snapshot.path in prepared:
                continue
            headers = tuple(snapshot.source_info.get("headers") or ())
            try:
                plan = self._automatic_profile_plan(headers, plans)
                if plan is not None:
                    profile, definitions, detected, planned_headers = plan
                    snapshots[index], _result = self._profile_snapshot(
                        snapshot, profile, headers, plan=(definitions, detected, planned_headers)
                    )
            except OperationCancelled:
                break
            except (ServiceError, ValueError, OSError, KeyError, DuckDBError):
                continue
        return snapshots

    @staticmethod
    def _automatic_profile_plan(headers, plans):
        """Resolve and compile one presentation plan per distinct import schema."""
        from fireblade.core.profiles import detect_profile, profile_transformations, profile_view

        if headers not in plans:
            profile = detect_profile(headers)
            plan = None
            if profile is not None:
                definitions = profile_transformations(profile, headers)
                planned_headers = (*headers, *(definition["name"] for definition in definitions))
                detected, _order = profile_view(profile, planned_headers)
                plan = profile, definitions, detected, planned_headers
            plans[headers] = plan
        return plans[headers]

    def _prepare_import_analyses(self, collection):
        """Prepare presentation and empty-note metadata on the original writer.

        A folder parser has already opened and verified each new database. Do
        not close thousands of them just to reopen every recognized schema
        during publication. These callbacks are local to this import and are
        safe when parser workers finish in parallel.
        """
        from fireblade.core.collection_annotations import remember_empty_annotations

        automatic = (
            collection.report.get("organization") == "files" and self.preferences_auto_profiles()
        )
        plans, pending = {}, {}
        lock = threading.Lock()

        def prepare(case, document):
            try:
                if automatic and not job_cancelled():
                    headers = tuple(document["source"].get("headers") or ())
                    with lock:
                        plan = self._automatic_profile_plan(headers, plans)
                    if plan is not None:
                        profile, definitions, detected, planned_headers = plan
                        snapshot = AnalysisSnapshot(
                            path=document["path"],
                            source_info=document["source"],
                            view=View.from_dict(document["view"]),
                            header_state=b"",
                        )
                        snapshot, _result = self._profile_snapshot(
                            snapshot,
                            profile,
                            headers,
                            case=case,
                            plan=(definitions, detected, planned_headers),
                        )
                        document["view"] = asdict(snapshot.view)
                    document["host_profile_prepared"] = True
            except Exception:  # noqa: BLE001 — optional presentation must not abort acquisition
                # Presentation is advisory, not evidence acquisition. The
                # publication fallback may still attempt this analysis later.
                pass
            if document.get("verification", {}).get("status") == "ok":
                try:
                    file = case.path.stat()
                    keys = tuple(("derived", item["name"]) for item in case.derived)
                    with lock:
                        pending[document["path"]] = keys, (file.st_dev, file.st_ino)
                except (OSError, ValueError, KeyError, TypeError):
                    pass

        def committed(document):
            try:
                with lock:
                    value = pending.pop(document["path"], None)
                if value is not None:
                    keys, identity = value
                    remember_empty_annotations(document["path"], keys, identity=identity)
            except Exception:  # noqa: BLE001 — never fail a verified grid for a cache
                pass

        collection.prepare_analysis = prepare
        collection.analysis_committed = committed

    @staticmethod
    def _session_metadata_bytes(documents):
        return collection_session_bytes(documents)

    def _fit_session_limit(self, output: Path, pack, progress=None, *, report=None) -> str:
        """Only oversized metadata triggers automatic grouping; analysis counts are unrestricted."""
        from fireblade.core.collection import Collection
        from fireblade.core.collection_organization import organize

        if report is None:
            report = json.loads((output / "collection.json").read_text(encoding="utf-8"))
        if (
            report.get("organization") != "files"
            or self._session_metadata_bytes(report.get("documents") or []) <= MAX_SESSION_BYTES
        ):
            return ""
        # Ordinary collections already fit. Only construct the importer and
        # revisit its inventory if a compact layout is actually required.
        collection = Collection.reopen(output, pack, self._import_settings(), report=report)
        raw = list(report["documents"])
        for mode in ("schemas", "artifacts", "combined"):
            report["documents"] = list(raw)
            report["raw_documents"] = raw
            report["organization"] = mode
            organize(collection)
            if self._session_metadata_bytes(report["documents"]) <= MAX_SESSION_BYTES:
                collection.save()
                return f"The per-file session metadata exceeds its memory budget; laid out by {mode} ({len(report['documents'])} grids). The layout selector changes it."
        raise ServiceError(
            "The session metadata exceeds its memory budget even after grouping. Import smaller parts."
        )

    def _publish_layout(self, identifier, collection, previous=None, replaced=()):
        """Publish both sessions. A saved intent can be replayed after process interruption."""
        report = collection.report
        if previous is not None:
            # A package relocates recorded "path" fields, including these former grid IDs.
            report["pending_layout"] = [{"path": path} for path in sorted(replaced)]
        if "pending_layout" not in report:
            return False
        try:
            # Also rewrite the collection session on replay: the process may have stopped
            # between saving collection.json and writing collection.fireblade-session.
            collection.save()
            self._merge_session(
                identifier,
                collection.output / "collection.fireblade-session",
                drop_paths={item["path"] for item in report["pending_layout"]},
                incoming_payload=self._collection_session_payload(report),
            )
        except Exception:
            if previous is not None:
                collection.report = previous
                collection.save()
            raise
        # If clearing the intent fails, the case session already holds these paths.
        # _merge_session recognises them on retry and preserves their saved views.
        del report["pending_layout"]
        atomic_json(collection.output / "collection.json", report)
        return True

    @_case_operation
    def reorganize(self, identifier: str, mode: str, progress=None) -> dict:
        """Lay the analyses of every import of the case out again: one grid per file, one per
        artifact family, or one for everything. The files are not read again: each collection
        keeps the grids it first made, and the new layout is built from them."""
        from fireblade.core.collection import Collection
        from fireblade.core.collection_annotations import capture, restore
        from fireblade.core.collection_organization import organize
        from fireblade.web.layout_cache import LayoutCache, settle_raw_wals

        if mode not in ("files", "artifacts", "combined"):
            raise ServiceError(f"Unknown layout: {mode}")
        self._require_idle_case(identifier, imports_only=True)
        folder = self.library.folder(identifier)
        pack = ToolPack(Path(self.tools_root or tempfile.gettempdir()))
        entries = [
            (entry, receipt)
            for entry, receipt in self._recorded_import_reports(folder, include_legacy=False)[0]
            if receipt.get("kind") != "worksheet" and not receipt.get("disk")
        ]
        if progress:
            progress("Preparing layout · large cases may take several minutes", percent=None)
        if mode == "files":
            documents = []
            for position, (_entry, report) in enumerate(entries):
                if progress:
                    progress(
                        f"Checking layout metadata · {position + 1}/{len(entries)} collections",
                        percent=None,
                    )
                documents.extend(report.get("raw_documents") or report.get("documents") or [])
            if self._session_metadata_bytes(documents) > MAX_SESSION_BYTES:
                raise ServiceError(
                    "The per-file layout's metadata exceeds its memory budget. Choose artifact families or import smaller parts."
                )
        self.close_case(identifier)  # DuckDB refuses a second connection with another configuration
        changed = 0
        notices = []
        running = self._running_imports()
        entries = [(entry, report) for entry, report in entries if str(entry) not in running]
        grids = rows = 0
        for position, (entry, loaded_report) in enumerate(entries):
            preview = getattr(progress, "layout_preview", None) if mode == "combined" else None
            if preview:
                preview(None)
            collection = Collection.reopen(
                entry, pack, self._import_settings(), report=loaded_report
            )
            report = collection.report
            recovered = self._publish_layout(identifier, collection)
            raw = report.get("raw_documents") or report["documents"]
            rows += sum(int(doc["source"].get("rows") or 0) for doc in raw)

            def update(text, fraction, position=position, rows=rows):
                if progress:
                    progress(
                        text,
                        percent=round(min(99, 100 * (position + fraction) / len(entries)), 1),
                        total=len(entries),
                        done=position + int(fraction == 1),
                        rows=rows,
                        unit="collections",
                    )

            update(f"Reading {len(raw)} source grids · {entry.name}", 0.03)
            _settled, unresolved = settle_raw_wals(
                collection,
                raw,
                progress=lambda done, total: update(
                    f"Checkpointing owned analysis journals · {done}/{total}", 0.03
                ),
            )
            if unresolved:
                notices.append(
                    f"{entry.name}: {unresolved} raw analysis journal(s) could not be "
                    "checkpointed; layout caching is disabled for this collection."
                )
            cache = LayoutCache(collection, raw)
            if unresolved:
                cache.input_key = None
            cache.remember_current()
            legacy_split = any(
                "laid out as" in note for note in report.get("organization_notes") or []
            )
            if (
                report.get("organization") == mode
                and not report.get("split_grids")
                and not report.get("organization_failures")
                and not legacy_split
            ) or not raw:
                grids += len(report["documents"])
                changed += int(recovered)
                update("Collection already laid out", 1)
                continue
            with self._layout_copy(identifier):
                annotations = capture(
                    collection,
                    progress=lambda done, total: update(
                        f"Checking annotations · {done}/{total} grids",
                        0.04 + 0.16 * done / max(1, total),
                    ),
                )
            if job_cancelled():
                raise OperationCancelled()
            update("Annotations captured", 0.20)
            previous = report.copy()
            previous_paths = {doc["path"] for doc in report["documents"]}
            report["raw_documents"] = raw
            report["documents"] = list(raw)
            report["organization"] = mode
            report.pop("split_grids", None)
            report.pop("organization_notes", None)
            report.pop("organization_failures", None)
            cached = cache.load(mode)
            if cached is not None:
                report["documents"] = cached["documents"]
                if cached["notes"]:
                    report["organization_notes"] = cached["notes"]
                update("Reusing verified layout", 0.85)
            elif mode != "files":

                def layout_update(text, collection=collection, update=update):
                    fraction = collection.progress_state.snapshot()["organization_fraction"]
                    update(english.english_text(str(text)), 0.20 + 0.65 * fraction)

                collection.emit_text = layout_update
                if preview:

                    def publish(sample, publish_preview=preview, number=position + 1):
                        publish_preview(
                            dict(sample, collection=number, collections=len(entries))
                            if sample is not None
                            else None
                        )

                    collection.on_layout_preview = publish
                if mode == "combined" and previous.get("organization") == "artifacts":
                    collection.compact_families = previous.get("documents", ())
                try:
                    with self._layout_copy(identifier):
                        organize(collection, keep_originals_on_memory_limit=False)
                except duckdb.OutOfMemoryException as exc:
                    raise ServiceError(
                        "There was not enough memory to build the requested grid. "
                        "This collection kept its previous layout."
                    ) from exc
            update(f"Restoring annotations · {len(report['documents'])} grids", 0.88)
            restore(
                collection,
                annotations,
                force=cached is not None,
                progress=lambda done, total: update(
                    f"Restoring annotations · {done}/{total} grids",
                    0.88 + 0.07 * done / max(1, total),
                ),
            )
            update("Saving the case session", 0.95)
            if job_cancelled():
                raise OperationCancelled()
            self._publish_layout(identifier, collection, previous, previous_paths)
            if not unresolved:
                LayoutCache(collection, raw).remember_current(new_layout=cached is None)
            notices.extend(report.get("organization_notes") or [])
            changed += 1
            grids += len(report["documents"])
            update("Collection saved", 1)
        return {
            "layout": mode,
            "collections": changed,
            "grids": grids,
            "rows": rows,
            "notices": list(dict.fromkeys(notices)),
        }

    @_case_operation
    def merged_sources(self, identifier, index):
        item = next(
            (item for item in self.case(identifier)["analyses"] if item["index"] == index), None
        )
        if not item:
            raise ServiceError("The analysis is no longer open.")
        collection = item["collection"]["key"]
        if not collection:
            raise ServiceError("The collection manifest is unavailable.")
        folder = self._collection_directory(self.library.folder(identifier), collection)
        report = json.loads((folder / "collection.json").read_text(encoding="utf-8"))
        document = next(
            (doc for doc in report["documents"] if doc["path"] == item["recorded_path"]), None
        )
        if not document:
            raise ServiceError("The grid does not appear in its collection manifest.")
        return {"sources": family_layout.sources(report, document), "label": item["label"]}

    @_case_operation
    def set_family_split(self, identifier, target, split, progress=None):
        # The layout publisher closes grid handles and advances the session revision.
        # Hold only a verified, unfiltered original-source index across that operation.
        self._require_idle_case(identifier, imports_only=True)
        with self._timeline_lock:
            data = self.library.read(identifier)
            kept = {}
            for key, store in list(self._timelines.items()):
                if (
                    key[:2] == (identifier, data["revision"])
                    and not key[3]
                    and key[-1] is None
                    and not json.loads(key[2])[1]
                    and store.host_stamps == timeline_views.file_stamps(store.host_files)
                ):
                    kept[key] = self._timelines.pop(key)
            try:
                result = self._set_family_split(identifier, target, split, progress)
                if kept:
                    current = self.library.read(identifier)
                    entries = self._timeline_entries(current)
                    identity = {timeline_views.input_identity(entry) for entry in entries}
                    for key, store in list(kept.items()):
                        if store.host_identity == identity and len(identity) == len(entries) == len(
                            store.sources
                        ):
                            by_path = {entry["path"]: entry for entry in entries}
                            if len(by_path) != len(entries):
                                continue
                            self._bind_timeline(
                                store, [by_path[source["path"]] for source in store.sources]
                            )
                            store.host_stamps = timeline_views.file_stamps(store.host_files)
                            if store.host_cache is not None:
                                timeline_views.save_index(store)
                            self._timelines[(identifier, current["revision"], *key[2:])] = kept.pop(
                                key
                            )
                return result
            finally:
                for store in kept.values():
                    store.close()

    def _set_family_split(self, identifier, target, split, progress):
        from fireblade.core.collection_annotations import capture, restore, source_ranges

        if not isinstance(target, dict) or type(split) is not bool:
            raise ServiceError("Choose a family and its layout.")
        case = self.library.read(identifier)
        entry = next(
            (
                Path(rec["path"])
                for rec in case.get("collections") or []
                if Path(rec["path"]).name == target.get("collection")
            ),
            None,
        )
        if entry is None or str(entry) in self._running_imports():
            raise ServiceError("The collection is unavailable.")
        collection = Collection.reopen(
            entry, ToolPack(Path(self.tools_root or tempfile.gettempdir()))
        )
        report = collection.report
        self._publish_layout(identifier, collection)
        current = report["documents"]
        separated = {doc["path"]: doc for doc in report.get("split_grids", [])}
        key = target.get("grid")
        merged = separated.get(key) or next((doc for doc in current if doc["path"] == key), None)
        raw = family_layout.raw_documents(report)
        if report["organization"] != "artifacts" or not merged or key in raw:
            raise ServiceError("This family grid is no longer available.")
        refs = source_ranges(report, merged, raw)
        if len(refs) < 2:
            raise ServiceError("This grid has a single source.")
        members = [raw[ref["path"]] for ref in refs]
        before, after = ([merged], members) if split else (members, [merged])
        rows = sum(ref["rows"] for ref in refs)
        if split != (key in separated):
            removed = {doc["path"] for doc in before}
            new = []
            for doc in current:
                if doc["path"] in removed:
                    if doc["path"] == before[0]["path"]:
                        new.extend(after)
                else:
                    new.append(doc)
            if self._session_metadata_bytes(new) > MAX_SESSION_BYTES:
                raise ServiceError("The per-file layout exceeds the metadata memory budget.")
            if progress:
                progress(
                    "Reading family annotations",
                    percent=10,
                    done=0,
                    total=len(members),
                    rows=rows,
                    unit="source grids",
                )
            self.close_case(identifier)
            annotations = capture(collection, before)
            if split:
                separated[key] = merged
            else:
                del separated[key]
            previous = report.copy()
            report.update(documents=new, split_grids=list(separated.values()))
            restore(collection, annotations, after)
            if progress:
                progress(
                    "Saving the family layout",
                    percent=85,
                    done=len(members),
                    total=len(members),
                    rows=rows,
                    unit="source grids",
                )
            self._publish_layout(identifier, collection, previous, removed)
        return {"collections": 1, "grids": len(after), "rows": rows, "first_path": after[0]["path"]}

    EXCEL_SUFFIXES = (".xlsx", ".xlsm", ".xls")

    @classmethod
    def _is_workbook(cls, source) -> bool:
        from fireblade.core.archives import archive_kind

        path = Path(source).expanduser()
        return (
            path.is_file()
            and path.suffix.casefold() in cls.EXCEL_SUFFIXES
            and archive_kind(path) is None
        )

    WORKBOOK_PHASES = {
        "opening": "Opening the workbook…",
        "reading": "Reading the worksheet…",
        "indexing": "Indexing the worksheet…",
        "publishing": "Publishing the analysis…",
    }

    def excel_sheets(self, source: str | Path) -> dict:
        """The sheets of a workbook, named as the file names them.

        `xlsx` goes through openpyxl, `xls` through the desktop's own reader: the
        same two paths the desktop's import dialog offers.
        """
        path = Path(source).resolve()
        if not path.is_file():
            raise ServiceError("The workbook to read is missing.")
        if path.suffix.lower() not in self.EXCEL_SUFFIXES:
            raise ServiceError(f"Not a workbook: {path.name}")
        try:
            if path.suffix.lower() == ".xls":
                from fireblade.core.legacy_excel import sheet_names
            else:
                from fireblade.core.spreadsheets import sheet_names
            names = [str(name) for name in sheet_names(path)]
        except OperationCancelled:
            raise
        except Exception as exc:
            raise ServiceError(f"This workbook cannot be read: {exc}") from exc
        if not names:
            raise ServiceError("This workbook has no sheet.")
        return {"sheets": names, "default": names[0]}

    @_case_activity
    def import_table(
        self,
        identifier: str,
        source: str | Path,
        sheet: str = "",
        label: str = "",
        before_publish=None,
        *,
        on_progress=None,
        destination="",
    ) -> dict:
        """One table opened as an analysis: an Excel sheet, read by the core.

        The desktop asks the same question before its own import — which sheet — and
        hands the answer to `Case.import_excel`. The collection below never sees a
        workbook: a sheet is a table, not an artefact to be parsed by a tool.
        """
        from fireblade.core.engine import Case
        from fireblade.core.models import AnalysisSnapshot, View
        from fireblade.core.sessions import write_session

        if on_progress:
            on_progress("opening")
        path = Path(source).resolve()
        if not path.is_file():
            raise ServiceError("The workbook to import is missing.")
        if before_publish is None:
            self.check_room(identifier, path, destination=destination)
        sheets = self.excel_sheets(path)["sheets"]
        chosen = sheet or sheets[0]
        chosen = next((name for name in sheets if name == chosen), None)
        if chosen is None:
            raise ServiceError(f"No sheet is named {sheet!r} in {path.name}.")
        display_label = label or f"{path.stem} — {chosen}"
        output = (
            self.import_storage.folder(identifier, destination, create=True)
            / "collections"
            / ("table-" + uuid.uuid4().hex)
        )
        analysis = output / "analyses" / (uuid.uuid4().hex + ".duckdb")
        analysis.parent.mkdir(parents=True, exist_ok=True)
        ready = False
        try:
            case = Case(analysis)
            try:
                case.import_excel(path, chosen, label=display_label, on_progress=on_progress)
                info = dict(case.info)
                headers = list(case.headers)
                rows = int(case.count(View()))
            finally:
                case.close()
            snapshot = AnalysisSnapshot(
                path=str(analysis),
                source_info=info,
                view=View(),
                header_state=b"",
            )
            session = output / "collection.fireblade-session"
            if on_progress:
                on_progress("publishing", rows=rows, total=rows)
            write_session(session, [snapshot], 0)
            document = read_session_payload(session, max_bytes=MAX_SESSION_BYTES)["documents"][0]
            document["verification"] = {"status": "ok", "rows": rows, "expected": info["rows"]}
            receipt = {
                "format": "fireblade-collection",
                "version": 1,
                "source": str(path.parent),
                "sources": [str(path)],
                "output": str(output),
                "organization": "files",
                "kind": "worksheet",
                "status": "complete",
                "host_publication": {"status": "pending", "mode": "append", "error": ""},
                "files": [
                    {
                        "path": str(path),
                        "label": path.name,
                        "sheet": chosen,
                        "size": info["size"],
                        "sha256": info["sha256"],
                        "status": "complete",
                        "tools": ["native"],
                        "runs": [
                            {
                                "tool": "native",
                                "status": "complete",
                                "outputs": [{"analysis": str(analysis), "sheet": chosen}],
                            }
                        ],
                    }
                ],
                "documents": [document],
                "detection": None,
                "summary": {"files": 1, "analyses": 1, "complete": 1},
            }
            atomic_json(output / "collection.json", receipt)
            ready = True
            first, added = self._publish_import(identifier, output, before_publish=before_publish)
        except BaseException as exc:
            # An exception after the catalogue's commit is not permission to
            # remove a now-published analysis. If registration cannot be read,
            # retain the output rather than guessing that it was unpublished.
            registered = None
            with suppress(OSError, ValueError, KeyError):
                registered = self.library.read(identifier).get("collections") or []
            if registered is not None and not any(
                Path(entry["path"]) == output for entry in registered
            ):
                if ready and isinstance(exc, Exception) and not isinstance(exc, OperationCancelled):
                    self._defer_append_publication(output, exc)
                    raise ServiceError(
                        f"The workbook was read in {output.name}, but could not be added to the case: {exc}. "
                        "Resume its publication from Imports."
                    ) from exc
                shutil.rmtree(output, ignore_errors=True)
            raise
        result = {
            "status": "complete",
            "analyses": added,
            "first_analysis": first,
            "files": 1,
            "collection": str(output),
            "sheet": chosen,
            "headers": len(headers),
            "rows": rows,
            "label": display_label,
        }
        if not self._clear_append_publication(output):
            result.update(
                status="complete_with_warnings",
                notice="The worksheet was published, but the publication receipt could not be updated. Replaying it is safe.",
            )
        return result

    # What an import needs on disk, against the size of what is read: the analyses are DuckDB
    # files, written next to the source's own bytes, with temporary chunks while they are read.
    SPACE_REFUSE = 1.5  # below this many times the source (plus the margin) it cannot fit
    SPACE_WARN = 3.0  # below this it may stop: said before it starts
    SPACE_MARGIN = 256 * 1024 * 1024
    SPACE_PER_ANALYSIS = 1024 * 1024

    @staticmethod
    def _source_members(source: Path):
        """Explicit files and the adjacent volumes/journals that their readers use."""
        if source.is_file():
            from fireblade.core.external_archives import volume_paths
            from fireblade.core.generic_files import companion_paths

            yield source.absolute()
            yield from (path.absolute() for path in volume_paths(source))
            try:
                with source.open("rb") as stream:
                    magic = stream.read(16)
                suffixes = (
                    (".log1", ".log2")
                    if magic.startswith(b"regf")
                    else ("-wal", "-shm", "-journal")
                    if magic == b"SQLite format 3\0"
                    else ()
                )
                if suffixes:
                    yield from (path.absolute() for path in companion_paths(source, suffixes))
            except (OSError, ValueError):
                # A reader will report unavailable or ambiguous companions.
                # The space check is an estimate, not an acquisition.
                pass
            return
        for root, _dirs, names in os.walk(source):
            for name in names:
                yield (Path(root) / name).absolute()

    @staticmethod
    def _size_text(value: float) -> str:
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if value < 1024 or unit == "TB":
                return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
            value /= 1024
        return f"{value:.1f} TB"

    def _estimate_import_space(self, identifier, size, files, basis, *, destination=""):
        folder = self.import_storage.folder(identifier, destination)
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            free = None
        recommended, status = None, "unknown"
        if size is not None:
            staging = size if basis == "upload" else 0
            recommended = (
                staging
                + int(size * self.SPACE_WARN)
                + self.SPACE_MARGIN
                + (files or 0) * self.SPACE_PER_ANALYSIS
            )
            if free is not None:
                floor = staging + int(size * self.SPACE_REFUSE) + self.SPACE_MARGIN
                if basis in ("file", "folder", "upload") and free < floor:
                    status = "insufficient"
                else:
                    status = "tight" if free < recommended else "ok"
        return {
            "free": free,
            "recommended": recommended,
            "size": size,
            "files": files,
            "basis": basis,
            "status": status,
        }

    def import_space(
        self,
        identifier: str,
        kind: str,
        source: str | None = None,
        size: int | None = None,
        files: int | None = None,
        destination: str = "",
    ) -> dict:
        """Estimate working space without copying files or starting an import."""
        if not self.library.folder(identifier).is_dir():
            raise ServiceError("The case does not exist on the Host.")
        if kind not in ("file", "folder", "mounted", "image", "physical"):
            raise ServiceError("Choose a file, folder, mounted volume, image or physical disk.")
        if source is not None and (not isinstance(source, str) or "\0" in source):
            raise ServiceError("The source must be a valid path.")
        for value in (size, files):
            if value is not None and (type(value) is not int or not 0 <= value < 2**53):
                raise ServiceError("The estimate needs nonnegative whole byte and file counts.")
        if size is None and files is not None:
            raise ServiceError("Supply the total size with the file count.")
        if kind not in ("file", "folder") and size is not None:
            raise ServiceError("Browser file sizes apply only to file and folder uploads.")

        if kind == "physical":
            return self._estimate_import_space(
                identifier, None, None, "physical-unknown", destination=destination
            )
        if not source:
            basis = "upload" if size is not None else "image-segments" if kind == "image" else kind
            return self._estimate_import_space(
                identifier, size, files, basis, destination=destination
            )

        path = Path(source).expanduser().resolve()
        if kind in ("folder", "mounted"):
            if not path.is_dir():
                raise ServiceError("The source folder does not exist on the Host.")
            size, files = self._estimate_folder(path, mounted=kind == "mounted")
            return self._estimate_import_space(
                identifier, size, files, kind, destination=destination
            )
        if not path.is_file():
            raise ServiceError("The source file does not exist on the Host.")
        if kind == "file":
            members = [item.stat().st_size for item in self._source_members(path) if item.is_file()]
            return self._estimate_import_space(
                identifier, sum(members), len(members), kind, destination=destination
            )
        size, basis = self._estimate_image(path)
        return self._estimate_import_space(identifier, size, None, basis, destination=destination)

    @staticmethod
    def _estimate_folder(path, *, mounted):
        from fireblade.core.disk import candidate

        total = count = 0
        for filename, file_size in _folder_files(path):
            if mounted and not candidate(file := Path(filename)):
                name = file.name
                suffix = next(
                    (
                        ext
                        for ext in (".log1", ".log2", "-wal", "-shm", "-journal")
                        if name.casefold().endswith(ext)
                    ),
                    None,
                )
                if not suffix or not candidate(file.with_name(name[: -len(suffix)] or name)):
                    continue
            total += file_size
            count += 1
        return total, count

    @staticmethod
    def _estimate_image(path):
        from fireblade.core.disk import image_segments
        from fireblade.core.disk_browser import (
            VIRTUAL_DISK_EXTENSIONS,
            open_ewf_disk,
            open_file_disk,
        )

        size = sum(segment.stat().st_size for segment in image_segments(path))
        suffix = path.suffix.casefold()
        if suffix != ".e01" and suffix not in VIRTUAL_DISK_EXTENSIONS:
            return size, "image-segments"
        from dissect.evidence.exception import EWFError
        from dissect.target.exceptions import Error as DiskError

        try:
            with open_ewf_disk(path) if suffix == ".e01" else open_file_disk(path) as disk:
                return int(disk.size), "image-logical"
        except (OSError, ValueError, DiskError, EWFError, AttributeError):
            return size, "image-segments"

    def check_room(self, identifier: str, source: str | Path | list, *, destination="") -> dict:
        """Refuse an import that cannot fit, before it writes anything.

        The case folder is where the analyses go: its free space is compared with the size of
        the source. Below the floor the import is refused with the figures; below the comfort
        level it starts, and says in its log that it may stop for lack of room.
        """
        folder = self.import_storage.folder(identifier, destination)
        paths = normalise_sources(source)
        paths = [path.expanduser() for path in paths]
        if not all(path.exists() for path in paths):
            return {"free": None, "size": 0, "files": 0, "status": "unknown"}
        if len(paths) == 1 and paths[0].is_dir():
            size, files = self._estimate_folder(paths[0], mounted=False)
        else:
            members = {member for path in paths for member in self._source_members(path)}
            size = files = 0
            for member in members:
                try:
                    metadata = member.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(metadata.st_mode):
                    size += metadata.st_size
                    files += 1
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            return {"free": None, "size": size, "files": files, "status": "unknown"}
        floor = int(size * self.SPACE_REFUSE) + self.SPACE_MARGIN
        comfort = int(size * self.SPACE_WARN) + self.SPACE_MARGIN + files * self.SPACE_PER_ANALYSIS
        info = {"free": free, "size": size, "files": files, "needed": floor, "status": "ok"}
        if free < floor:
            raise ServiceError(
                f"Not enough free disk space to import: the source is {self._size_text(size)} "
                f"({files} file(s)), the import needs at least {self._size_text(floor)} and only "
                f"{self._size_text(free)} are free where the case is stored. Free some space or "
                "import a smaller part. Nothing was imported."
            )
        if free < comfort:
            info["status"] = "tight"
        return info

    @staticmethod
    def _disk_full(exc: BaseException) -> bool:
        import errno

        text = str(exc).lower()
        return (
            isinstance(exc, OSError) and getattr(exc, "errno", None) in (errno.ENOSPC, errno.EDQUOT)
        ) or any(
            phrase in text
            for phrase in ("no space left", "disk full", "not enough space", "out of disk")
        )

    @_case_activity
    def import_source(
        self,
        identifier: str,
        source: str | Path | list,
        tools_root: str | Path | None = None,
        organization: str | None = None,
        progress=None,
        delimiter: str | None = None,
        encoding: str | None = None,
        on_collection=None,
        parsing_threads: int | None = None,
        output: Path | None = None,
        begin_publication=None,
        *,
        destination="",
    ) -> dict:
        """Read a file or a folder into the case, the way the desktop does it.

        The orchestration is `fireblade.core.collection.Collection`: the same
        reader selection, the same CSV, the same verification. Only the interface
        around it is different. The collection writes its own session file, and
        that file becomes the case session — so an import done here opens in the
        desktop edition unchanged.
        """
        if delimiter and delimiter not in self.CSV_DELIMITERS:
            raise ServiceError("Choose a supported CSV delimiter.")
        if encoding and encoding not in self.CSV_ENCODINGS:
            raise ServiceError("Choose a supported source encoding.")
        paths = self._selected_sources(source)
        source = paths[0] if len(paths) == 1 else paths
        if organization is None:
            organization = self._default_import_organization(paths)
        if parsing_threads is not None and not any(path.is_dir() for path in paths):
            raise ServiceError("An import thread override is available for folders only.")
        settings = self._import_settings(parsing_threads)
        checkpointed = output is not None
        if output is None:
            self.check_room(identifier, source, destination=destination)
            folder = self.import_storage.folder(identifier, destination, create=True)
            output = folder / "collections" / ("import-" + uuid.uuid4().hex)
        output.parent.mkdir(parents=True, exist_ok=True)
        pack = (
            ToolPack(Path(tools_root or self.tools_root))
            if (tools_root or self.tools_root)
            else ToolPack(Path(tempfile.gettempdir()) / "fireblade-pack")
        )
        collection = Collection(
            source,
            output,
            pack,
            progress=progress or (lambda _text: None),
            organization=organization,
            delimiter=delimiter if delimiter in self.CSV_DELIMITERS else None,
            encoding=encoding if encoding in self.CSV_ENCODINGS else "auto",
            settings=settings,
        )
        collection.read_everything = True
        self._prepare_import_analyses(collection)
        collection.report["host_import"] = {
            "delimiter": collection.delimiter,
            "encoding": collection.encoding,
            "parsing_threads": parsing_threads,
        }
        if callable(on_collection):
            # A running import can be interrupted from outside; the collection is the
            # object that knows how.
            on_collection(collection)
        failure = None
        try:
            collection.parse()
        except OperationCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 — what was written before the failure is kept
            failure = exc
        result = self._finish_import(
            identifier, collection, failure, progress, begin_publication=begin_publication
        )
        if not checkpointed:
            self._mark_import_published(output, result)
        return result

    @_case_operation
    def _publish_import(
        self,
        identifier,
        output,
        *,
        replace_layout=False,
        auto_profiles=False,
        before_publish=None,
        publishing=None,
        committed_report=None,
    ):
        if before_publish is not None:
            before_publish()
        data = self.library.read(identifier)
        collections = [entry for entry in data.get("collections") or [] if isinstance(entry, dict)]
        if not any(entry.get("path") == str(output) for entry in collections):
            collections.append(
                {
                    "path": str(output),
                    "name": self._collection_key(self.library.folder(identifier), output)
                    or output.name,
                    "imported": datetime.now(UTC).isoformat(),
                }
            )
        if not (output / "collection.fireblade-session").is_file():
            self.library.record_collections(identifier, collections, data["revision"])
            return int(data.get("analysis_count") or 0), 0
        return self._merge_session(
            identifier,
            output / "collection.fireblade-session",
            collections=collections,
            active_collection=str(output),
            auto_profiles=auto_profiles,
            publishing=publishing,
            drop_under=output if replace_layout else None,
            incoming_payload=(
                self._collection_session_payload(committed_report)
                if committed_report is not None
                else None
            ),
        )

    @staticmethod
    def _mark_import_published(output, result):
        if result.get("status") not in ("complete", "complete_with_warnings"):
            return
        try:
            atomic_json(output / ".host-published.json", {"version": 1})
        except OSError:
            # The catalogue already committed. This advisory marker can be
            # replayed without adding duplicate grids.
            message = "The analyses were published, but the completion marker could not be written. Resume is safe."
            result.update(status="complete_with_warnings", notice=message, message=message)

    @staticmethod
    def _collection_session_payload(report):
        return {
            "format": "fireblade-session",
            "version": 1,
            "active": 0,
            "documents": report["documents"],
        }

    @staticmethod
    def _restore_committed_collection_session(output, report=None):
        """A collection session is a derived view of the last committed receipt."""
        if report is None:
            report = json.loads((output / "collection.json").read_text(encoding="utf-8"))
        documents = report.get("documents")
        if (
            report.get("format") != "fireblade-collection"
            or report.get("version") != 1
            or not isinstance(documents, list)
        ):
            raise ValueError("Invalid committed collection receipt.")
        session = output / "collection.fireblade-session"
        if not documents:
            session.unlink(missing_ok=True)
            return report
        payload = collection_session_payload(documents)
        current = None
        with suppress(OSError, ValueError):
            current = read_session_payload(session, max_bytes=MAX_SESSION_BYTES)
        if current != payload:
            atomic_json(session, payload)
        return report

    @staticmethod
    def _append_publication_pending(report):
        publication = report.get("host_publication")
        return isinstance(publication, dict) and publication.get("mode") == "append"

    @staticmethod
    def _defer_append_publication(output, failure):
        """A completed reader result may outlive a failed case catalogue commit."""
        try:
            recorded = json.loads((output / "collection.json").read_text(encoding="utf-8"))
            recorded["host_publication"] = {
                "status": "pending",
                "mode": "append",
                "error": str(failure)[:500],
            }
            atomic_json(output / "collection.json", recorded)
        except (OSError, ValueError):
            pass  # Preserve the already saved receipt and its derived analysis.

    def _clear_append_publication(self, output):
        try:
            report = json.loads((output / "collection.json").read_text(encoding="utf-8"))
            if not isinstance(report, dict):
                raise ValueError("Invalid committed collection receipt.")
            if self._append_publication_pending(report):
                report.pop("host_publication")
                atomic_json(output / "collection.json", report)
            return True
        except (OSError, ValueError):
            return False

    def _finish_import(
        self,
        identifier,
        collection,
        failure,
        progress,
        *,
        replace_layout=False,
        begin_publication=None,
    ):
        output = collection.output
        session = output / "collection.fireblade-session"
        notice = ""
        reason = ""
        if failure is not None:
            reason = (
                "the disk is full"
                if self._disk_full(failure)
                else (str(failure) or failure.__class__.__name__)[:200]
            )
        # A failed final save can leave a newer session file alongside an older
        # receipt. Never publish analyses omitted from the committed report.
        # A later resume can safely reconstruct/re-read the unfinished work.
        try:
            report = json.loads((output / "collection.json").read_text(encoding="utf-8"))
            if not isinstance(report, dict):
                raise ValueError("Invalid committed collection receipt.")
            if failure is None and collection.report.get("status") == "complete":
                notice = self._fit_session_limit(output, collection.pack, progress, report=report)
            report = self._restore_committed_collection_session(output, report)
        except (OSError, ValueError) as exc:
            if failure is not None and not (output / "collection.json").is_file():
                raise ServiceError(
                    f"Import failed: {reason}. Nothing was imported: no analysis had been "
                    "written yet."
                ) from failure
            raise ServiceError(
                f"The committed import receipt could not be reopened: {exc}. "
                "The saved work is kept; resume it from Imports."
            ) from exc
        organization = report["organization"]
        notes = list(report.get("organization_notes") or [])
        if notes:
            notice = (
                (notice + " " if notice else "") + "Compact grid layout: " + "; ".join(notes) + "."
            )
        layout_failures = report.get("organization_failures") or []
        if layout_failures:
            families = ", ".join(item["artifact"] for item in layout_failures)
            notice = (
                f"{notice} The import kept the original grids for {families} because "
                "the requested layout exceeded the available memory."
            ).strip()
        if failure is not None:
            report["status"] = "interrupted"
            report["reason"] = reason
        files = report.get("files") or []
        failed_entries = [
            item
            for item in files
            if (
                item.get("status") == "error"
                or (item.get("kind") == "archive" and item.get("status") == "attention")
                or any(run.get("status") == "error" for run in item.get("runs") or [])
            )
        ]
        failed_files = len(failed_entries)
        failed_ids = {id(item) for item in failed_entries}
        warning_files = sum(
            id(item) not in failed_ids
            and any(run.get("status") == "complete_with_warnings" for run in item.get("runs") or [])
            for item in files
        )
        incomplete_members = sum(1 for item in files for _ in unread_members(item))
        status = report.get("status", "complete")
        if status == "complete" and (
            incomplete_members or warning_files or failed_files or layout_failures
        ):
            status = "complete_with_warnings"
        issue_counts = {
            "failed_files": failed_files,
            "warning_files": warning_files,
            "incomplete_members": incomplete_members,
        }
        if not session.is_file():
            if failure is not None:
                raise ServiceError(
                    f"Import failed: {reason}. Nothing was imported: no analysis had been "
                    "written yet."
                ) from failure
            if begin_publication is not None and begin_publication():
                status = "cancelled"
            # A completed or stopped report is part of the case even when
            # the selected evidence yielded no tabular records.
            self._publish_import(identifier, output)
            unreadable = sum(1 for item in files if item.get("status") in ("attention", "error"))
            if status == "cancelled":
                message = "Import stopped before an analysis grid was created. See Imports for the inventory report."
            elif unreadable:
                message = (
                    f"No analysis produced: {unreadable} file(s) could not be read. "
                    "The Imports tab says why, file by file."
                )
            elif files and all(item.get("status") == "complete" for item in files):
                message = "No analysis produced: the files contain no records."
            else:
                message = "No analysis produced: the format was not recognised."
            return {
                "status": status,
                "analyses": 0,
                "files": len(files),
                "collection": str(output),
                "message": message,
                **issue_counts,
            }
        if progress is not None:
            progress("Opening the imported analyses…")
        if begin_publication is not None and begin_publication() and failure is None:
            status = "cancelled"
        collection.progress_state.publishing(0.15)
        try:
            first, added = self._publish_import(
                identifier,
                output,
                replace_layout=replace_layout,
                publishing=collection.progress_state.publishing,
                auto_profiles=organization == "files" and self.preferences_auto_profiles(),
                committed_report=report,
            )
        except Exception as exc:  # noqa: BLE001
            # Keep the parsed collection and a durable publication checkpoint.
            # Once the old session is restored, resuming publishes it without
            # treating the prior inventory as disposable.
            try:
                recorded = json.loads((output / "collection.json").read_text(encoding="utf-8"))
                recorded.setdefault(
                    "host_import",
                    {
                        "delimiter": collection.delimiter,
                        "encoding": collection.encoding,
                        "parsing_threads": None,
                    },
                )
                recorded["host_publication"] = {"status": "pending", "error": str(exc)[:500]}
                atomic_json(output / "collection.json", recorded)
            except (OSError, ValueError):
                pass  # The original parsed receipt still exists when its update could not fit.
            if failure is None:
                raise ServiceError(
                    f"Import was parsed in {output.name}, but could not be added to the case: {exc}"
                ) from exc
            raise ServiceError(
                f"Import interrupted: {reason}. What was written is kept in {output.name} but "
                "could not be added to the case: free some space, then import that folder again."
            ) from exc
        if report.get("host_publication"):
            with suppress(OSError, ValueError):
                recorded = json.loads((output / "collection.json").read_text(encoding="utf-8"))
                recorded.pop("host_publication", None)
                atomic_json(output / "collection.json", recorded)

        def has_analysis(item):
            return any(
                output.get("analysis")
                for run in item.get("runs") or []
                for output in run.get("outputs") or []
            )

        inventory_indexed = any(
            self._generated_import_file(item) and has_analysis(item) for item in files
        )
        read_files = sum(
            not self._generated_import_file(item)
            and (
                has_analysis(item)
                or (
                    inventory_indexed
                    and item.get("kind") == "inventory"
                    and item.get("status") == "complete"
                    and bool(item.get("sha256"))
                )
            )
            for item in files
        )
        result = {
            "status": status,
            "analyses": added,
            "first_analysis": first,
            "files": len(files),
            "read_files": read_files,
            "collection": str(output),
            **issue_counts,
        }
        if notice:
            result["notice"] = notice
        if failure is not None:
            result["message"] = (
                f"Import interrupted: {reason}. The {added} analysis(es) written before the "
                "stop are in the case; the rest was not imported."
            )
        elif status == "complete_with_warnings":
            unread = []
            if failed_files:
                unread.append(f"{failed_files} file(s)")
            if incomplete_members:
                unread.append(f"{incomplete_members} archive member(s)")
            issues = [f"{' and '.join(unread)} could not be read."] if unread else []
            if warning_files:
                issues.append(
                    f"{warning_files} file(s) were read with warnings or incomplete results."
                )
            result["message"] = (
                "Import finished with warnings: " + " ".join(issues) + " See Imports for details."
            )
        return result

    # -- one analysis ------------------------------------------------------

    @_case_operation
    def close_analysis(self, identifier: str, index: int, *, recorded_path=None) -> dict:
        """Take one analysis out of the workspace; its file stays in the case.

        The desktop closes a tab the same way: the session is rewritten without
        that entry and the `.timeline` file keeps living in the case folder, so
        nothing is destroyed by closing a view.
        """
        self._assert_recorded_path(identifier, index, recorded_path)
        data = self.library.read(identifier)
        folder = self.library.folder(identifier)
        snapshots, active, closed_now = ([], -1, [])
        session = data.get("session")
        if session:
            snapshots, active, closed_now = self._read_case_session(folder, data, with_closed=True)
        if not 0 <= index < len(snapshots):
            raise ServiceError("This analysis does not exist in the case.")
        remaining = [item for position, item in enumerate(snapshots) if position != index]
        # Keep one open analysis for convenient Host workspace navigation.
        # Imported Desktop sessions can also contain only closed analyses.
        if not remaining:
            raise ServiceError(
                "This is the last open analysis: the case keeps it. "
                "Open another analysis first, or close the case."
            )
        if active <= index:
            new_active = max(0, min(active, len(remaining) - 1))
        else:
            new_active = active - 1
        collections = [
            entry for entry in (data.get("collections") or []) if isinstance(entry, dict)
        ]
        # A closed tab is not a deleted analysis: it moves to the session's own
        # "closed" list, where the desktop keeps it so it can be opened again.
        closed = list(closed_now) + [snapshots[index]]
        # Indexes shift: no cached handle may survive the rewrite.
        self.close_case(identifier)
        self.library.save(
            identifier,
            remaining,
            new_active,
            collections,
            data.get("active_collection"),
            data.get("revision"),
            closed=closed,
        )
        return {"analyses": len(remaining), "active": new_active, "closed": len(closed)}

    def _session_snapshots(self, identifier: str, with_closed: bool = False):
        data = self.library.read(identifier)
        folder = self.library.folder(identifier)
        session = data.get("session")
        if not session:
            return ([], -1, []) if with_closed else ([], -1)
        if not (folder / session).is_file():
            raise ServiceError("The case session is missing. Restore it before continuing.")
        return self._read_case_session(folder, data, with_closed=with_closed)

    def closed_analyses(self, identifier: str) -> dict:
        """The analyses closed and kept by the session, as the tree lists them."""
        return {
            "closed": [
                {
                    key: entry[key]
                    for key in ("index", "label", "path", "source", "recorded_path", "found")
                }
                for entry in self._analyses(self.library.read(identifier), closed=True)
            ]
        }

    @_case_operation
    def reopen_analysis(
        self, identifier: str, position: int, recorded_path: str | None = None
    ) -> dict:
        """Open a closed analysis again: it goes back to the end of the tabs."""
        data = self.library.read(identifier)
        snapshots, active, closed = self._session_snapshots(identifier, with_closed=True)
        if not 0 <= position < len(closed):
            raise ServiceError("This closed analysis does not exist in the case.")
        moved = closed[position]
        entries = self._analyses(data, closed=True)
        if destination := entries[position].get("unavailable_destination"):
            raise ServiceError(
                f"Reconnect import destination '{destination}' to reopen this analysis."
            )
        if recorded_path is not None and recorded_path not in {
            str(moved.path),
            entries[position]["recorded_path"],
        }:
            raise ServiceError(
                "The closed analysis changed. Refresh the source before reopening it."
            )
        remaining = [item for offset, item in enumerate(closed) if offset != position]
        opened = list(snapshots) + [moved]
        collections = [
            entry for entry in (data.get("collections") or []) if isinstance(entry, dict)
        ]
        self.close_case(identifier)
        self.library.save(
            identifier,
            opened,
            len(opened) - 1,
            collections,
            data.get("active_collection"),
            data.get("revision"),
            closed=remaining,
        )
        return {"index": len(opened) - 1, "analyses": len(opened), "closed": len(remaining)}

    @_case_operation
    def profiles_for(self, identifier: str, index: int, *, recorded_path=None) -> dict:
        """The profile this analysis matches, and what applying it would set."""
        from fireblade.core.profiles import detect_profile, profile_transformations, profile_view

        case = self._recorded_case(identifier, index, recorded_path)
        with case.lock:
            headers = list(case.headers)
        profile = detect_profile(headers)
        if profile is None:
            return {"matched": None, "headers": len(headers)}
        view, order = profile_view(profile, headers)
        derived = profile_transformations(
            profile, [h for h in headers if not h.startswith("Fireblade_")]
        )
        return {
            "matched": getattr(profile, "name", "") or getattr(profile, "signature", [""])[0],
            "signature": list(getattr(profile, "signature", []) or []),
            "timestamps": [headers[i] for i in view.timestamp_columns],
            "booleans": [headers[i] for i in view.boolean_columns],
            "sort": headers[view.sort_column] if view.sort_column is not None else None,
            "order": len(order),
            "rules": len(view.format_rules),
            "derived": [
                {
                    "name": item.get("name"),
                    "operation": item.get("operation"),
                    "format": item.get("format", ""),
                }
                for item in derived
            ],
            "headers": len(headers),
        }

    @_case_operation
    def apply_profile(self, identifier: str, index: int, *, recorded_path=None) -> dict:
        """Apply the recognised profile to this analysis' view, as the desktop's command does.

        The date columns, the boolean columns and the default sort are written into the
        analysis' own view, so the grid reads the file the way its profile says; the
        profile's conversions are added as derived columns (the source values stay intact).
        """
        from fireblade.core.profiles import detect_profile

        data = self.library.read(identifier)
        folder = self.library.folder(identifier)
        session = data.get("session")
        if not session:
            raise ServiceError("This case holds no analysis.")
        snapshots, active, closed = self._read_case_session(folder, data, with_closed=True)
        if not 0 <= index < len(snapshots):
            raise ServiceError("This analysis does not exist in the case.")
        case = self._recorded_case(identifier, index, recorded_path)
        with case.lock:
            headers = list(case.headers)
        profile = detect_profile(headers)
        if profile is None:
            raise ServiceError("No import profile matches this analysis.")
        snapshots[index], result = self._profile_snapshot(snapshots[index], profile, headers, case)
        self.close_case(identifier)
        self.library.save(
            identifier,
            snapshots,
            active,
            [entry for entry in (data.get("collections") or []) if isinstance(entry, dict)],
            data.get("active_collection"),
            data.get("revision"),
            closed=closed,
        )
        return result

    def _profile_snapshot(self, snapshot, profile, headers, case=None, *, plan=None):
        # The profile's conversions go into columns of their own, the source values staying intact:
        # the desktop writes them before it applies the view, and so does the Host.
        # Shared plans are immutable templates. Case-specific views/rules and
        # derived definitions always get their own mutable objects.
        from copy import deepcopy

        from fireblade.core.profiles import profile_transformations, profile_view

        if plan is not None:
            definitions, detected, planned_headers = plan
            definitions = deepcopy(definitions)
        else:
            definitions = profile_transformations(profile, headers)
            detected = None
            planned_headers = ()
        if definitions:
            temporary = case is None
            if temporary:
                case = Case(snapshot.path, settings=self._settings())
            try:
                with case.lock:
                    case.add_derived_columns(definitions)
                    headers = list(case.headers)
            finally:
                if temporary:
                    case.close()
        if detected is None or tuple(headers) != tuple(planned_headers):
            detected, _order = profile_view(profile, headers)
        current = snapshot.view
        updated = View(
            search=getattr(current, "search", ""),
            filters=list(getattr(current, "filters", []) or []),
            groups=list(getattr(current, "groups", []) or []),
            sort_column=detected.sort_column,
            descending=bool(detected.descending),
            sort_type=detected.sort_type,
            bookmarks_only=bool(getattr(current, "bookmarks_only", False)),
            expression=getattr(current, "expression", None),
            format_rules=list(getattr(current, "format_rules", []) or [])
            + deepcopy(detected.format_rules),
            timestamp_columns=list(detected.timestamp_columns),
            boolean_columns=list(detected.boolean_columns),
            group_intervals=dict(getattr(current, "group_intervals", {}) or {}),
        )
        return replace(snapshot, view=updated), {
            "profile": getattr(profile, "name", "") or "profile",
            "timestamps": [headers[i] for i in updated.timestamp_columns],
            "booleans": [headers[i] for i in updated.boolean_columns],
            "sort": headers[updated.sort_column] if updated.sort_column is not None else None,
            "rules": len(detected.format_rules),
            "derived": len(definitions),
        }

    RETRY_READERS = ("text", "html", "csv", "pdf", "sqlite")

    def unread_files(self, identifier: str) -> dict:
        """Every collected file whose read did not complete, with what the tools said."""
        self.library.read(identifier)
        folder = self.library.folder(identifier)
        entries = []
        reports, receipts = self._recorded_import_reports(folder)
        for report, payload in reports:
            legacy_reviews = legacy_evtx_reviews(payload, receipts)
            settle_empty_runs(payload)
            for item in payload.get("files") or []:
                if not isinstance(item, dict):
                    continue
                status = item.get("status")
                generic = list(item.get("tools") or []) in (["Files"], ["Inventory"])
                mapped = item.get("reader_scope") == "mapped-sqlite" and not any(
                    run.get("tool") == "SQLiteTables" and run.get("status") == "complete"
                    for run in item.get("runs") or []
                )
                if status in ("complete", "companion") and not (generic or mapped):
                    continue
                # A file only the generic reader read (as text lines, JSON or an inventory line)
                # stays on the list: a reader the analyst names may read it better (a CSV with a
                # txt extension, a page, a PDF).
                entries.append(
                    {
                        "collection": self._collection_key(folder, report),
                        "path": str(item.get("path") or ""),
                        "status": "generic"
                        if (generic or mapped) and status == "complete"
                        else (status or "unknown"),
                        "reason": _english(item.get("reason") or item.get("error") or ""),
                        "tools": list(item.get("tools") or []),
                        **legacy_reviews.get(str(item.get("path", "")), {}),
                    }
                )
        return {"files": entries, "count": len(entries), "readers": list(self.RETRY_READERS)}

    def _collection_report(self, folder: Path, collection_name: str) -> tuple[Path, dict]:
        report = self._collection_directory(folder, collection_name)
        file = report / "collection.json"
        if not file.is_file():
            raise ServiceError("This collection is not in the case.")
        try:
            payload = json.loads(file.read_text(encoding="utf-8"))
            settle_empty_runs(payload)
            return file, payload
        except (OSError, ValueError) as exc:
            raise ServiceError(f"This collection report cannot be read: {exc}") from exc

    def _write_collection_report(self, file: Path, payload: dict) -> None:
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=file.parent, delete=False
            ) as stream:
                temporary = Path(stream.name)
                json.dump(payload, stream, ensure_ascii=True, indent=1)
            temporary.replace(file)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def collection_files(self, identifier: str, collection: str = "") -> dict:
        """Every file a collection inventoried, with its verdict — the bilan, file by file."""
        folder = self.library.folder(identifier)
        entries = []
        reports, receipts = self._recorded_import_reports(folder, collection)
        for report, payload in reports:
            key = self._collection_key(folder, report)
            if collection and key != collection:
                continue
            legacy_reviews = legacy_evtx_reviews(payload, receipts)
            settle_empty_runs(payload)
            for item in payload.get("files") or []:
                if not isinstance(item, dict):
                    continue
                entries.append(
                    {
                        "collection": key,
                        "path": str(item.get("path") or ""),
                        "name": item.get("label") or Path(str(item.get("path") or "")).name,
                        "status": item.get("status") or "unknown",
                        # The core writes its reasons in French; this edition
                        # speaks English, so the sentence goes through the same
                        # dictionary the desktop uses.
                        "reason": _english(item.get("reason") or item.get("error") or ""),
                        "tools": item.get("tools") or [],
                        "sha256": item.get("sha256") or "",
                        **({"sheet": str(item["sheet"])} if item.get("sheet") else {}),
                        **({"generated": True} if self._generated_import_file(item) else {}),
                        "ignored": bool(item.get("ignored")),
                        **self._import_output_info(item),
                        **legacy_reviews.get(str(item.get("path", "")), {}),
                    }
                )
        return {
            "files": entries,
            "count": len(entries),
            "set_aside": sum(1 for item in entries if item["ignored"]),
        }

    @_case_operation
    def set_aside_file(
        self, identifier: str, collection: str, path: str, ignored: bool = True
    ) -> dict:
        """Park a file out of the counts, or bring it back: the desktop's "écarter"."""
        from fireblade.core import report_actions

        self._require_idle_case(identifier, imports_only=True)
        folder = self.library.folder(identifier)
        file, payload = self._collection_report(folder, collection)
        entry = next(
            (
                item
                for item in payload.get("files") or []
                if isinstance(item, dict) and str(item.get("path")) == str(path)
            ),
            None,
        )
        if entry is None:
            raise ServiceError("This file is not in the collection report.")
        report_actions.set_ignored(entry, bool(ignored))
        self._write_collection_report(file, payload)
        return {"path": str(path), "ignored": bool(ignored)}

    @_case_operation
    def remove_collection_file(
        self, identifier: str, collection: str, path: str, *, retire_analyses: bool = False
    ) -> dict:
        """Delete a collected file after proving it is the one that was collected.

        The core's `remove_source` refuses when the hash changed: the evidence tree is
        not a place where a file is deleted blindly.
        """
        from fireblade.core import report_actions

        self._require_idle_case(identifier, imports_only=True)
        folder = self.library.folder(identifier)
        file, payload = self._collection_report(folder, collection)
        entry = next(
            (
                item
                for item in payload.get("files") or []
                if isinstance(item, dict) and str(item.get("path")) == str(path)
            ),
            None,
        )
        if entry is None:
            raise ServiceError("This file is not in the collection report.")
        # Evidence is read, never modified: only a file the case itself holds (one sent from the
        # browser, or copied into its evidence folder) can be deleted from the evidence tree. An
        # original that was read where it stands is left alone; it can be set aside instead.
        located = Path(str(entry.get("path", ""))).resolve()
        owned = [folder, *self.import_storage.attached(folder).values()]
        if not any(root.resolve() in located.parents for root in owned):
            raise ServiceError(
                "This file is an original outside the case: Kogarasu never deletes it. "
                "Set it aside from the report instead."
            )
        retirement = (
            self._prepare_source_retirement(identifier, located) if retire_analyses else None
        )
        record = report_actions.remove_source(entry)
        entry.update(record)
        self._write_collection_report(file, payload)
        result = {
            "path": str(path),
            "status": record.get("status", "deleted"),
            "sha256": record.get("sha256", ""),
        }
        if retire_analyses:
            result["closed_analyses"] = 0
            if retirement:
                try:
                    result["closed_analyses"] = retirement()
                except (ServiceError, OSError, ValueError, KeyError) as error:
                    result["warning"] = (
                        f"The copy was deleted, but its parsed views could not be closed: {error}"
                    )
        return result

    def _prepare_source_retirement(self, identifier, source):
        summary = self.case(identifier, include_headers=False)
        indices = set()
        for item in summary["analyses"]:
            paths = [file["path"] for file in item.get("tree_source_files", [])]
            if not paths:
                paths = [item.get("source_info", {}).get("path") or item.get("source")]
            resolved = {Path(path).resolve() for path in paths if isinstance(path, str) and path}
            if resolved == {source}:
                indices.add(item["index"])
        if not indices:
            return None
        data = self.library.read(identifier)
        folder = self.library.folder(identifier)
        snapshots, active, closed = self._read_case_session(folder, data, with_closed=True)
        if max(indices) >= len(snapshots):
            raise ServiceError("The source analyses changed. Refresh the case before deleting.")
        remaining = [entry for index, entry in enumerate(snapshots) if index not in indices]
        new_active = (
            -1
            if not remaining
            else 0
            if active in indices
            else sum(index < active for index in range(len(snapshots)) if index not in indices)
        )
        archived = [*closed, *(entry for index, entry in enumerate(snapshots) if index in indices)]

        def commit():
            self.close_case(identifier)
            self.library.save(
                identifier,
                remaining,
                new_active,
                data.get("collections", []),
                data.get("active_collection"),
                data.get("revision"),
                closed=archived,
            )
            return len(indices)

        return commit

    @_case_operation
    def retry_file(
        self,
        identifier: str,
        collection_name: str,
        path: str,
        reader: str = "text",
        *,
        encoding: str | None = None,
    ) -> dict:
        """Read one collected file again with the reader the analyst names.

        `Collection.analyse_single` is the desktop's own path for this: the source is
        read, never modified, and the decision lands in the collection's report next
        to the file's hash, so it can be reviewed and reproduced.
        """
        self._require_idle_case(identifier, imports_only=True)
        if reader not in self.RETRY_READERS:
            raise ServiceError(f"Unknown reader: {reader}")
        if encoding is not None and (
            encoding not in self.RETRY_ENCODINGS or reader in ("pdf", "sqlite")
        ):
            raise ServiceError("Choose a supported text encoding and reader.")
        folder = self.library.folder(identifier)
        report = self._collection_directory(folder, collection_name)
        if not (report / "collection.json").is_file():
            raise ServiceError("This collection is not in the case.")
        source = Path(str(path))
        if not source.is_file():
            raise ServiceError("The file to read again is no longer there.")
        pack = (
            ToolPack(Path(self.tools_root))
            if self.tools_root
            else ToolPack(Path(tempfile.gettempdir()) / "fireblade-pack")
        )
        self.close_case(identifier)
        collection = Collection.reopen(report, pack)
        if self._append_publication_pending(collection.report):
            raise ServiceError(
                "Resume the pending publication in Imports before reading this file again."
            )
        if encoding is not None:
            # Encoding overrides apply only to evidence inventoried in this case. In
            # particular, an arbitrary file on the Host is not a re-decode candidate.
            source = source.resolve()
            entry = next(
                (
                    item
                    for item in collection.report.get("files", [])
                    if item.get("path") == str(source) and item.get("sha256")
                ),
                None,
            )
            if entry is None or entry.get("status") == "deleted":
                raise ServiceError("Choose an original file recorded in this collection.")
        # Save the publication intent with the verified reader result, not
        # only after a later catalogue or diagnostic write fails.
        collection.report["host_publication"] = {"status": "pending", "mode": "append", "error": ""}
        collection.analyse_single(source, reader, encoding=encoding)
        entry = collection.entry_for(source)
        first = None
        merged = 0
        try:
            first, merged = self._publish_import(identifier, report)
        except (ServiceError, OSError, ValueError) as exc:
            self._defer_append_publication(report, exc)
            raise ServiceError(
                f"The reader result was saved but could not be added to the case: {exc}. Resume its publication from Imports."
            ) from exc
        result = {
            "path": str(source),
            "reader": reader,
            **({"encoding": encoding} if encoding else {}),
            "status": entry.get("status"),
            "error": entry.get("error") or "",
            "runs": len(entry.get("runs") or []),
            "analyses_added": merged,
            "first_analysis": first if merged else None,
        }
        if not self._clear_append_publication(report):
            result["notice"] = (
                "The reader results were published, but the publication receipt could not be updated. Replaying it is safe."
            )
        return result

    @staticmethod
    def _selected_sources(source) -> list[Path]:
        items = source if isinstance(source, list) else [source]
        if not items or any(not isinstance(item, (str, os.PathLike)) for item in items):
            raise ServiceError("Select at least one file or folder.")
        paths = [Path(item).expanduser().resolve() for item in items]
        if not all(path.is_file() or path.is_dir() for path in paths):
            raise ServiceError("A selected file or folder is missing.")
        return normalise_sources(paths)

    @staticmethod
    def _default_import_organization(paths: list[Path]) -> str:
        # A collection opens by artifact family. Direct API clients importing
        # one standalone file keep its native column order and presentation.
        return "artifacts" if len(paths) > 1 or paths[0].is_dir() else "files"

    @_case_operation
    def resume_import_job(self, identifier: str, name: str) -> dict:
        # A synchronous reader has a case activity, not a background job ID.
        # Do not reopen its live checkpoint or race another case publication.
        self._require_idle_case(identifier, imports_only=True)
        output = self._collection_directory(self.library.folder(identifier), name)
        try:
            settings = json.loads((output / "collection.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ServiceError("This collection cannot be resumed.") from exc
        if self._append_publication_pending(settings):
            return self.start_import_job(
                identifier, output, resume_output=output, publication_only=True
            )
        options = settings.get("host_import")
        if not isinstance(options, dict) or (output / ".host-published.json").is_file():
            raise ServiceError("This collection cannot be resumed.")
        return self.start_import_job(identifier, settings["source"], resume_output=output)

    def _resume_collection(
        self,
        identifier,
        output,
        progress,
        remember,
        begin_publication=None,
        *,
        publication_only=False,
    ):
        from fireblade.core.collection_annotations import capture, restore

        if publication_only:
            report = json.loads((output / "collection.json").read_text(encoding="utf-8"))
            if not self._append_publication_pending(report):
                raise ServiceError("This collection cannot be resumed.")
            if begin_publication is not None and begin_publication():
                return {"status": "cancelled", "analyses": 0, "collection": str(output)}
            progress("Opening the imported analyses…")
            try:
                self._restore_committed_collection_session(output, report)
                first, added = self._publish_import(identifier, output)
            except (ServiceError, OSError, ValueError) as exc:
                self._defer_append_publication(output, exc)
                raise ServiceError(
                    f"The reader result still could not be added to the case: {exc}"
                ) from exc
            result = {
                "status": "complete",
                "analyses": added,
                "first_analysis": first,
                "files": len(report.get("files") or []),
                "read_files": 0,
                "collection": str(output),
            }
            if not self._clear_append_publication(output):
                result.update(
                    status="complete_with_warnings",
                    notice="The analyses were published, but the publication receipt could not be updated. Replaying it is safe.",
                )
            return result
        pack = ToolPack(self.tools_root or Path(tempfile.gettempdir()) / "fireblade-pack")
        collection = Collection.reopen(output, pack, progress=progress)
        report = collection.report
        options = report["host_import"]
        threads = options.get("parsing_threads")
        if threads is not None:
            threads = min(threads, self.import_capacity()["max_threads"])
        collection.settings = self._import_settings(threads)
        collection.delimiter = options.get("delimiter")
        collection.encoding = options.get("encoding", "auto")
        collection.read_everything = True
        self._prepare_import_analyses(collection)
        remember(collection)
        layout = report["organization"] != "files"
        if report["status"] == "complete":
            # A crash between report and case publication must be safe to replay.
            collection.save()
        else:
            self.close_case(identifier)
            inventoried = report.get("inventory_complete", False)
            pending = (
                (
                    Path(entry["path"])
                    for entry in report["files"]
                    if entry["status"] in ("pending", "running", "cancelled")
                    or collection._analyses_gone(entry)
                )
                if inventoried
                else collection.sources
            )
            missing = next((path for path in pending if not path.exists()), None)
            if missing is not None:
                raise ServiceError(f"Reconnect the import source before resuming: {missing}")
            if not inventoried:
                collection.parse(restart_inventory=True)
            elif not layout:
                collection.resume()
            else:
                saved = report.get("host_resume_annotations")
                if saved is None:
                    annotations = capture(collection)
                    report["host_resume_annotations"] = [
                        [source, row, field, note]
                        for (source, row, field), note in annotations.items()
                    ]
                    collection.save()
                else:
                    annotations = {
                        (source, row, tuple(field)): note for source, row, field, note in saved
                    }

                def carry_annotations():
                    restore(collection, annotations)
                    report.pop("host_resume_annotations", None)

                collection.resume(before_complete=carry_annotations)
        if layout and report["status"] == "cancelled":
            # Keep the earlier visible layout until its replacement and annotations are ready.
            return {"status": "cancelled", "analyses": 0, "collection": str(output)}
        return self._finish_import(
            identifier,
            collection,
            None,
            progress,
            replace_layout=True,
            begin_publication=begin_publication,
        )

    @_case_operation
    def start_import_job(
        self,
        identifier: str,
        source: str | Path | list,
        organization: str | None = None,
        delimiter: str | None = None,
        encoding: str | None = None,
        sheet: str = "",
        parsing_threads: int | None = None,
        *,
        resume_output: Path | None = None,
        publication_only=False,
        destination="",
    ) -> dict:
        """Run an import in the background, so the window stays usable and the run
        can be stopped: a collection of a few hundred files takes minutes."""
        self._require_live_case(identifier)
        if resume_output is None:
            paths = self._selected_sources(source)
            if organization is None:
                organization = self._default_import_organization(paths)
            if organization not in ("files", "artifacts", "combined"):
                raise ServiceError("Choose a supported collection organization.")
            if delimiter and delimiter not in self.CSV_DELIMITERS:
                raise ServiceError("Choose a supported CSV delimiter.")
            if encoding and encoding not in self.CSV_ENCODINGS:
                raise ServiceError("Choose a supported source encoding.")
        else:
            paths = [Path(source)]
        if parsing_threads is not None:
            if not any(path.is_dir() for path in paths):
                raise ServiceError("An import thread override is available for folders only.")
            self._import_settings(parsing_threads)
        room = (
            self.check_room(
                identifier, paths[0] if len(paths) == 1 else paths, destination=destination
            )
            if resume_output is None
            else {}
        )
        if resume_output is None:
            # Collection accepts multiple real paths. Copying only the chosen
            # files into another tree separates a database or archive from its
            # implicit adjacent companions, and invents a source path.
            source = paths[0] if len(paths) == 1 else paths
        job_id = uuid.uuid4().hex
        workbook = (
            resume_output is None and not isinstance(source, list) and self._is_workbook(source)
        )
        output = resume_output
        if output is None:
            folder = self.import_storage.folder(identifier, destination, create=True)
            output = folder / "collections" / ("import-" + job_id)
        cancel = threading.Event()
        from fireblade.web.archive_password import ArchivePasswordPrompt

        password_prompt = ArchivePasswordPrompt(cancel)
        job = {
            "id": job_id,
            "identifier": identifier,
            "kind": "import",
            "status": "running",
            "message": "Starting…",
            "started": datetime.now(UTC).isoformat(timespec="seconds"),
            "finished": None,
            "result": None,
            "error": None,
            "log": [],
            "collection": None,
            "output": str(output),
            "archive_prompt": password_prompt,
            "cancel": cancel,
        }
        if workbook:
            job["message"] = self.WORKBOOK_PHASES["opening"]
            job["log"].append(job["message"])
            job["workbook_started"] = clock.monotonic()
            job["workbook_progress"] = dict(
                phase="opening",
                rows=0,
                done=0,
                total=None,
                unit="worksheet rows",
                estimated=False,
                percent=None,
                finished=False,
            )
        with self._lock:
            if resume_output is not None and (
                str(output) in self._running_imports()
                or (not publication_only and (output / ".host-published.json").is_file())
            ):
                raise ServiceError("This collection is already running or complete.")
            self._prune_jobs_locked()
            self._jobs[job_id] = job
            if room.get("status") == "tight":
                job["log"].append(
                    f"Low disk space: {self._size_text(room['free'])} free for a source of "
                    f"{self._size_text(room['size'])}. The import may stop; what is written "
                    "before is kept."
                )

        def progress(text):
            with self._lock:
                # Never raise from here: the collection calls its progress hook from
                # the threads it owns, and an exception there leaves a worker holding
                # its lock. The stop is asked through the core's own checkpoints.
                job["message"] = str(text)[:300]
                job["log"].append(str(text)[:300])
                if len(job["log"]) > 200:
                    del job["log"][:-200]

        def workbook_progress(phase, *, rows=None, total=None, estimated=False):
            with self._lock:
                if job["status"] != "running":
                    return
                snapshot = job["workbook_progress"]
                if rows is None:
                    rows, total, estimated = (
                        snapshot["rows"],
                        snapshot["total"],
                        snapshot["estimated"],
                    )
                percent = None
                # Worksheet rows measure the reading stage. Publication completes the job.
                if phase == "reading" and total:
                    percent = round(min(95.0, 100.0 * rows / total), 1)
                elif phase in ("indexing", "publishing"):
                    percent = 95.0
                if snapshot["phase"] != phase:
                    progress(self.WORKBOOK_PHASES[phase])
                snapshot.update(
                    phase=phase,
                    rows=rows,
                    done=rows,
                    total=total,
                    unit="worksheet rows (estimated total)" if estimated else "worksheet rows",
                    estimated=estimated,
                    percent=percent,
                )

        def remember(collection):
            with self._lock:
                job["collection"] = collection
                collection.request_archive_password = password_prompt.passwords
                if resume_output is None:
                    self._enable_import_preview(job, collection)

        def before_publish():
            with self._lock:
                if cancel.is_set():
                    raise OperationCancelled()
                job["committing"] = True

        def begin_publication():
            # A collection keeps already verified results when stopped. Once
            # case publication begins, a new stop cannot undo that commit.
            with self._lock:
                job["committing"] = True
                return cancel.is_set()

        def work():
            try:
                with cancellation_scope(cancel):
                    if workbook:
                        result = self.import_table(
                            identifier,
                            source,
                            sheet=sheet,
                            before_publish=before_publish,
                            on_progress=workbook_progress,
                            destination=destination,
                        )
                    elif resume_output is not None:
                        result = self._resume_collection(
                            identifier,
                            output,
                            progress,
                            remember,
                            begin_publication,
                            publication_only=publication_only,
                        )
                    else:
                        result = self.import_source(
                            identifier,
                            source,
                            tools_root=self.tools_root,
                            organization=organization,
                            progress=progress,
                            delimiter=delimiter,
                            encoding=encoding,
                            on_collection=remember,
                            parsing_threads=parsing_threads,
                            output=output,
                            begin_publication=begin_publication,
                        )
                if not workbook and not publication_only:
                    self._mark_import_published(output, result)
                with self._lock:
                    job["result"] = result
                    if result.get("status") == "cancelled":
                        # The collection caught the stop itself and kept what it had written.
                        job["status"] = "cancelled"
                        job["message"] = "Import stopped: what was written stays in the case."
                    elif result.get("status") == "interrupted":
                        # Not a stop of the analyst's: the disk, a crash. What had been written
                        # is in the case, and the message says why the rest is not.
                        job["status"] = "interrupted"
                        job["message"] = result.get("message") or "Import interrupted."
                    else:
                        job["status"] = result.get("status", "complete")
                        job["message"] = result.get("message") or "Import complete."
            except OperationCancelled:
                with self._lock:
                    job["status"] = "cancelled"
                    job["message"] = "Import stopped: what was written stays in the case."
            except Exception as exc:  # noqa: BLE001 — the job reports its own failure
                with self._lock:
                    job["status"] = "error"
                    job["error"] = str(exc)
                    job["message"] = str(exc)
            finally:
                password_prompt.passwords.clear()
                with self._lock:
                    if workbook:
                        job["workbook_progress"]["elapsed"] = round(
                            clock.monotonic() - job["workbook_started"], 1
                        )
                    job["finished"] = datetime.now(UTC).isoformat(timespec="seconds")
                    job["finished_monotonic"] = clock.monotonic()
                    job["collection"] = None
                    job["cancel"] = None
                    job.pop("preview", None)
                    job.pop("archive_prompt", None)

        self._launch_worker(job, work, f"import-{job_id[:8]}")
        return {"job": job_id, "status": "running"}

    DISK_KINDS = ("mounted", "image", "physical")

    @_case_operation
    def start_disk_job(
        self,
        identifier: str,
        source: str,
        kind: str = "mounted",
        parsing_threads: int | None = None,
        *,
        image_id: str = "",
        recovery_key: str = "",
    ) -> dict:
        """Walk a volume or an image the way the desktop's "Analyser un disque…" does.

        `DiskCollection` copies the artifacts it recognises out of the source, then
        the ordinary collection reads them: the analyses land in the case like any
        other import, and the walk's own report (visited, extracted, errors) comes
        back with the job.
        """
        from fireblade.core.disk_browser import recovery_password
        from fireblade.web.investigation import (
            IMAGE_EXTENSIONS,
            DiskError,
            EWFError,
            get_image,
            image_state,
            public_image,
            verify_image,
        )

        self._require_live_case(identifier)
        folder = self.library.folder(identifier)
        recovery_key = recovery_password(recovery_key)
        registered = None
        if image_id:
            if kind != "image":
                raise ServiceError("A registered image requires the disk image source type.")
            registered = get_image(folder, image_id, recovery_key=recovery_key)
            source = registered["source"]
        if kind not in self.DISK_KINDS:
            raise ServiceError(f"Unknown disk source: {kind}")
        if kind != "physical" and not Path(str(source or "")).expanduser().exists():
            raise ServiceError(f"This path does not exist on the server: {source}")
        settings = self._import_settings(parsing_threads)
        image_source = Path(source).expanduser().resolve() if kind == "image" else None
        if image_source is not None:
            source = str(image_source)
        can_register = (
            image_source is not None
            and image_source.suffix.casefold() in IMAGE_EXTENSIONS
            and not image_source.is_relative_to(folder)
        )
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        workspace = folder / "Disks" / (stamp + "-" + uuid.uuid4().hex[:8])
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "identifier": identifier,
            "status": "running",
            "message": "Preparing the disk…",
            "started": datetime.now(UTC).isoformat(timespec="seconds"),
            "finished": None,
            "result": None,
            "error": None,
            "log": [],
            "kind": "disk",
            "output": str(workspace / "collection"),
            "collection": None,
            "cancel": None,
        }
        with self._lock:
            self._prune_jobs_locked()
            self._jobs[job_id] = job

        def progress(text):
            text = _english_disk_message(str(text))
            with self._lock:
                job["message"] = text[:300]
                job["log"].append(text[:300])
                if len(job["log"]) > 200:
                    del job["log"][:-200]

        def work():
            import threading as _threading

            from fireblade.core.disk import DiskCollection
            from fireblade.core.errors import cancellation_scope

            cancel = _threading.Event()
            with self._lock:
                job["cancel"] = cancel
                if job.get("stop_requested"):
                    cancel.set()  # the stop came before the worker had its event
            try:
                snapshot = registered
                if registered:
                    verify_image(registered)
                elif can_register:
                    snapshot = {"source": str(image_source), "segments": image_state(image_source)}
                pack = (
                    ToolPack(Path(self.tools_root))
                    if self.tools_root
                    else ToolPack(Path(tempfile.gettempdir()) / "fireblade-pack")
                )

                def prepare_publication(report):
                    if snapshot:
                        verify_image(snapshot)
                    with self._lock:
                        if cancel.is_set():
                            report["status"] = "cancelled"
                        job["committing"] = True
                    report["host_publication"] = {
                        "status": "pending",
                        "mode": "append",
                        "error": "",
                    }

                with cancellation_scope(cancel):
                    collection = DiskCollection(
                        source,
                        workspace,
                        pack,
                        settings=settings,
                        progress=progress,
                        source_kind=kind,
                        recovery_key=recovery_key,
                        prepare_publication=prepare_publication,
                    )
                    with self._lock:
                        job["collection"] = collection
                    collection.parse()
                # Collection.parse records and retains a stopped partial
                # session instead of necessarily raising OperationCancelled.
                # Publish only the verified closed analyses, outside the
                # cancelled reader context, and never report that as success.
                with self._lock:
                    cancelled = collection.report.get("status") == "cancelled" or cancel.is_set()
                    job["committing"] = True
                output = workspace / "collection"
                try:
                    self._restore_committed_collection_session(output)
                    _first, merged = self._publish_import(identifier, output)
                except (ServiceError, OSError, ValueError) as exc:
                    self._defer_append_publication(output, exc)
                    raise ServiceError(
                        f"The disk results were saved but could not be added to the case: {exc}. "
                        "Resume their publication from Imports."
                    ) from exc
                receipt_updated = self._clear_append_publication(output)
                disk = collection.report.get("disk") or {}
                image = public_image(registered) if registered else None
                image_warning = ""
                if can_register and not registered and not cancelled:
                    try:
                        image = self._publish_disk_image(
                            identifier, snapshot, recovery_key=recovery_key
                        )
                    except (OSError, ValueError, DiskError, EWFError) as exc:
                        image_warning = f"Disk explorer: {exc}"
                        progress(image_warning)
                errors = []
                for item in disk.get("errors", []):
                    location = item["partition"]
                    if item["path"]:
                        location += " " + item["path"]
                    errors.append(f"{location}: {_english_disk_message(item['reason'])}")
                reader_warnings = any(
                    item.get("status") == "error"
                    or any(
                        run.get("status") in ("error", "complete_with_warnings")
                        for run in item.get("runs") or []
                    )
                    or any(unread_members(item))
                    for item in collection.report.get("files") or []
                )
                warnings = bool(errors or reader_warnings or image_warning or not receipt_updated)
                status = (
                    "cancelled"
                    if cancelled
                    else "complete_with_warnings"
                    if warnings
                    else "complete"
                )
                with self._lock:
                    job["result"] = {
                        "status": status,
                        "disk": {**disk, "errors": errors},
                        "analyses_added": merged,
                        "workspace": str(workspace),
                    }
                    if image is not None:
                        job["result"]["image"] = image
                    job["status"] = status
                    if not receipt_updated:
                        job["result"]["notice"] = (
                            "The disk results were published, but the publication receipt could not be updated. Replaying it is safe."
                        )
                    if image_warning:
                        job["result"]["image_warning"] = image_warning
                    job["message"] = (
                        "Disk analysis stopped: what was extracted stays in the case."
                        if cancelled
                        else "Disk analysis finished with warnings. See Imports for details."
                        if warnings
                        else "Disk analysis complete."
                    )
            except OperationCancelled:
                with self._lock:
                    job["status"] = "cancelled"
                    job["message"] = "Disk analysis stopped: what was extracted stays in the case."
            except Exception as exc:  # noqa: BLE001 — the job reports its own failure
                with self._lock:
                    job["status"] = "error"
                    job["error"] = _english_disk_message(str(exc))
                    job["message"] = job["error"]
            finally:
                with self._lock:
                    job["finished"] = datetime.now(UTC).isoformat(timespec="seconds")
                    job["finished_monotonic"] = clock.monotonic()
                    job["collection"] = None
                    job["cancel"] = None

        self._launch_worker(job, work, f"disk-{job_id[:8]}")
        return {"job": job_id, "status": "running", "workspace": str(workspace)}

    @_case_operation
    def _publish_disk_image(self, identifier, snapshot, *, recovery_key=""):
        from fireblade.web.investigation import public_image, register_case_image

        folder = self.library.folder(identifier)
        return public_image(
            register_case_image(
                folder,
                snapshot["source"],
                expected_segments=snapshot["segments"],
                recovery_key=recovery_key,
            )
        )

    def _enable_import_preview(self, job, collection):
        """Take one bounded sample from the first finished, source-verified reader."""

        def capture(documents):
            for document in documents:
                verification = document.get("verification") or {}
                if verification.get("status") != "ok" or not verification.get("rows"):
                    continue
                # Workers may finish together. Claim the preview before opening the
                # database, release the job lock, and retain only the small row sample.
                with self._lock:
                    if collection.on_verified_source is not capture or job["cancel"].is_set():
                        return
                    collection.on_verified_source = None
                try:
                    with closing(
                        Case(
                            document["path"],
                            settings=collection.settings,
                            read_only=True,
                            threads=1,
                        )
                    ) as case:
                        names = case.headers[:12]
                        fields = []
                        for index in range(len(names)):
                            column = case.column(index)
                            fields.append(
                                f"CASE WHEN length({column}) > 512 THEN left({column}, 511) || '…'"
                                f" ELSE {column} END"
                            )
                        rows = case.db.execute(
                            f"SELECT {','.join(fields)} FROM events WHERE __row_id BETWEEN 1 AND 20"
                            " ORDER BY __row_id"
                        ).fetchall()
                        source = document["source"]
                        preview = dict(
                            label=str(source.get("label") or self._label(source, document["path"]))[
                                :512
                            ],
                            columns=[name[:256] for name in names],
                            rows=rows,
                            total_columns=len(case.headers),
                            total_rows=verification["rows"],
                        )
                except Exception as exc:  # noqa: BLE001 — an optional sample cannot fail the import
                    with self._lock:
                        job["preview_error"] = str(exc)[:300]
                    return
                with self._lock:
                    if not job["cancel"].is_set():
                        job["preview"] = preview
                return

        collection.on_verified_source = capture

    def import_preview(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job["status"] != "running" or job.get("preview") is None:
                raise ServiceError("The verified import preview is unavailable.")
            return job["preview"]

    def import_job(self, job_id: str) -> dict:
        with self._lock:
            self._prune_jobs_locked()
            job = self._jobs.get(job_id)
            if job is None:
                raise ServiceError("This import job does not exist.")
            # The collection counts its own work (files, bytes, records): the window
            # shows that percentage instead of a spinner that says nothing.
            snapshot = None
            collection = job.get("collection")
            state = getattr(collection, "progress_state", None)
            if state is not None:
                try:
                    snapshot = state.snapshot()
                    if job["status"] in ("running", "cancelling"):
                        merged = getattr(collection, "report", {}).get("organization") != "files"
                        parse_share = 65 if merged else 90
                        if snapshot["finished"]:
                            percent = 90 + 10 * snapshot["published_fraction"]
                            snapshot.update(phase="finalize", remaining=0, finished=False)
                        elif snapshot["phase"] == "organize":
                            percent = (
                                parse_share + (90 - parse_share) * snapshot["organization_fraction"]
                            )
                            snapshot["remaining"] = 0
                        else:
                            percent = parse_share * snapshot["percent"] / 100
                        snapshot["percent"] = round(percent, 1)
                except (ValueError, AttributeError):
                    snapshot = None
            elif "workbook_progress" in job:
                snapshot = dict(job["workbook_progress"])
                if not job["finished"]:
                    snapshot["elapsed"] = round(clock.monotonic() - job["workbook_started"], 1)
                if job["status"] in ("complete", "complete_with_warnings"):
                    rows = job["result"]["rows"]
                    snapshot.update(
                        rows=rows, done=rows, total=rows, percent=100.0, phase="done", finished=True
                    )
            elif job["status"] in ("complete", "complete_with_warnings"):
                snapshot = {"percent": 100.0, "phase": "done", "finished": True}
            return {
                "job": job_id,
                "preview_available": job["status"] == "running" and job.get("preview") is not None,
                "preview_error": job.get("preview_error"),
                "password_request": (
                    job["archive_prompt"].pending() if job.get("archive_prompt") else None
                ),
                "status": job["status"],
                "message": _english_progress(job.get("message", "")),
                "started": job.get("started"),
                "finished": job.get("finished"),
                "error": english.english_text(job["error"]) if job.get("error") else None,
                "log": [_english_progress(line) for line in list(job.get("log") or [])[-40:]],
                "progress": snapshot,
                "result": job.get("result"),
            }

    def submit_archive_password(self, job_id, token, password, profile=None, identity=None):
        with self._lock:
            prompt = (self._jobs.get(job_id) or {}).get("archive_prompt")
            return bool(prompt and prompt.submit(token, password, profile, identity))

    def skip_archive_password(self, job_id, token):
        with self._lock:
            prompt = (self._jobs.get(job_id) or {}).get("archive_prompt")
            return bool(prompt and prompt.skip(token))

    def cancel_import_job(self, job_id: str, *, password_request=None) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise ServiceError("This import job does not exist.")
            if password_request is not None:
                prompt = job.get("archive_prompt")
                pending = prompt.pending() if prompt else None
                if not pending or pending["id"] != password_request:
                    return {"job": job_id, "status": job["status"], "cancelled": False}
            collection = job.get("collection")
            if job["status"] != "running" or job.get("committing"):
                return {"job": job_id, "status": job["status"], "cancelled": False}
            job["status"] = "cancelling"
            job["stop_requested"] = True
            job["message"] = "Stopping…"
            # The worker threads share the event via their copied context.
            event = job.get("cancel")
            if event is not None:
                event.set()
            if job.get("archive_prompt"):
                job["archive_prompt"].stop()
        if collection is not None:
            try:
                collection.interrupt()
            except (OSError, ValueError):
                pass
        return {"job": job_id, "status": "cancelling", "cancelled": True}

    # -- long tasks ---------------------------------------------------------

    STEP = re.compile(r"(\d+)\s*/\s*(\d+)")

    def start_task(self, identifier: str, kind: str, payload: dict | None = None) -> dict:
        """Run a long command in the background, with the percentage the window shows.

        The commands that keep a browser waiting — an IOC scan, a timeline build, a
        Hayabusa run, a report, a portable case — share one job store and one
        progress line. A message that carries `3/12` moves the bar; a message that
        does not leaves it in activity mode rather than inventing a number.
        """
        self._require_live_case(identifier)
        payload = dict(payload or {})
        for key in ("live", "selected"):
            given = payload.get(key)
            if isinstance(given, dict) and given.get("index") is not None:
                fields = self._assert_recorded_path(
                    identifier, int(given["index"]), given.get("recorded_path")
                )
                if not fields:
                    raise ServiceError("This analysis is unavailable.")
                payload[key] = dict(given, recorded_path=fields["recorded_path"])
        work = self._task_work(identifier, kind, payload)
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "identifier": identifier,
            "kind": kind,
            "status": "running",
            "message": "Starting…",
            "started": datetime.now(UTC).isoformat(timespec="seconds"),
            "finished": None,
            "result": None,
            "error": None,
            "log": [],
            "cancel": threading.Event(),
            "stop_requested": False,
            "progress": {"done": 0, "total": 0, "percent": None, "rows": 0, "message": "Starting…"},
            "started_monotonic": clock.monotonic(),
        }
        with self._lock:
            self._prune_jobs_locked()
            self._jobs[job_id] = job

        def note(text, **stats):
            text = english.english_text(str(text or "").strip())
            with self._lock:
                if job["stop_requested"] or job["cancel"].is_set():
                    raise OperationCancelled("stopped")
                if text:
                    job["message"] = text[:300]
                    job["progress"]["message"] = text[:300]
                    job["log"].append(text[:300])
                    if len(job["log"]) > 200:
                        del job["log"][:-200]
                match = self.STEP.search(text)
                if stats:
                    job["progress"].update(stats)
                elif match:
                    done, total = int(match.group(1)), int(match.group(2))
                    if total > 0:
                        job["progress"]["done"] = done
                        job["progress"]["total"] = total
                        job["progress"]["percent"] = round(min(99.0, 100.0 * done / total), 1)

        def publish_layout_preview(sample):
            with self._lock:
                job.pop("layout_preview", None)
                if sample is not None and job["status"] == "running" and not job["cancel"].is_set():
                    revision = job.get("preview_revision", 0) + 1
                    job["layout_preview"] = dict(sample, revision=revision)
                    job["preview_revision"] = revision

        if kind == "reorganize":
            note.layout_preview = publish_layout_preview

        def run():
            started = clock.monotonic()
            self._local.task_progress = note
            try:
                with cancellation_scope(job["cancel"]):
                    job["result"] = work(note)
                with self._lock:
                    outcome = (
                        (job.get("result") or {}).get("status") if kind == "recovery" else None
                    )
                    job["status"] = outcome if outcome in ("cancelled", "limited") else "done"
                    job["progress"]["percent"] = (
                        None if outcome in ("cancelled", "limited") else 100.0
                    )
                    if kind in ("reorganize", "family-layout"):
                        job["progress"]["done"] = job["progress"]["total"]
                    job["progress"]["message"] = job["progress"].get("message") or "Done"
            except (OperationCancelled, KeyboardInterrupt):
                with self._lock:
                    job["status"] = "cancelled"
                    job["message"] = "Stopped"
            except (ServiceError, ValueError, OSError, KeyError) as exc:
                with self._lock:
                    job["status"] = "failed"
                    job["error"] = _english(exc)
                    job["message"] = job["error"]
            except Exception as exc:  # noqa: BLE001 - reported, not hidden
                with self._lock:
                    job["status"] = "failed"
                    job["error"] = f"{type(exc).__name__}: {exc}"
                    job["message"] = job["error"]
            finally:
                del self._local.task_progress
                with self._lock:
                    job.pop("layout_preview", None)
                    job["finished"] = datetime.now(UTC).isoformat(timespec="seconds")
                    job["finished_monotonic"] = clock.monotonic()
                    job["progress"]["elapsed"] = round(clock.monotonic() - started, 1)

        self._launch_worker(job, run, f"task-{kind}-{job_id[:8]}")
        return {"job": job_id, "kind": kind, "status": "running"}

    def _task_work(self, identifier: str, kind: str, payload: dict):
        """The callable a task runs, bound to the method the window already knows."""
        if kind == "recovery":
            from fireblade.web import recovery

            options = recovery.options(payload)
            return lambda note: recovery.execute(self, identifier, options, progress=note)
        if kind == "process-lineage":
            from fireblade.web.process_lineage import request_options

            options = request_options(payload)
            index = options.get("analysis")
            if index is not None:
                fields = self._assert_recorded_path(identifier, index, payload.get("recorded_path"))
                if not fields:
                    raise ServiceError("This analysis is unavailable.")
                options["recorded_path"] = fields["recorded_path"]
            return lambda note: self.process_lineage(identifier, progress=note, **options)
        if kind == "reorganize":
            return lambda note: self.reorganize(identifier, payload.get("mode"), progress=note)
        if kind == "family-layout":
            return lambda note: self.set_family_split(
                identifier, payload.get("family"), payload.get("split"), progress=note
            )
        if kind == "search":
            return lambda note: self.search(
                identifier, payload.get("text", ""), limit=8, progress=note
            )
        if kind == "search-library":
            return lambda note: self.search_library(identifier, payload.get("text", ""), note)
        if kind == "scan":
            all_analyses = bool(payload.get("all_analyses", payload.get("all")))
            requested = 0 if payload.get("index") is None else payload["index"]
            recorded_path = payload.get("recorded_path")
            if not all_analyses:
                if type(requested) is not int:
                    raise ServiceError("Choose an analysis.")
                fields = self._assert_recorded_path(identifier, requested, recorded_path)
                if not fields:
                    raise ServiceError("The selected analysis is unavailable.")
                recorded_path = fields["recorded_path"]
            return lambda note: self.ioc_scan(
                identifier,
                payload.get("index"),
                payload.get("text", ""),
                limit=int(payload.get("limit") or 2000),
                # The page names its options as the window does (all, filters, subdomains).
                all_analyses=all_analyses,
                respect_filters=bool(payload.get("respect_filters", payload.get("filters"))),
                include_subdomains=bool(
                    payload.get("include_subdomains", payload.get("subdomains", True))
                ),
                declared_format=payload.get("format") or None,
                progress=note,
                live=payload.get("live") or None,
                recorded_path=recorded_path,
            )
        if kind == "search-overview":
            selected = (
                (str(payload["source_case"]), str(payload["recorded_path"]))
                if payload.get("source_case") and payload.get("recorded_path")
                else None
            )
            return lambda note: self.search_result_grid(
                identifier,
                str(payload.get("text") or ""),
                str(payload.get("scope") or "case"),
                selected,
            )
        if kind == "timeline-grid":
            return lambda note: self.timeline_result_grid(identifier, payload)
        if kind == "timeline":
            return lambda note: self.timeline(
                identifier,
                start=payload.get("start"),
                end=payload.get("end"),
                bins=int(payload.get("bins", 120)),
                offset=int(payload.get("offset") or 0),
                text=payload.get("text") or "",
                kind=payload.get("kind") or "text",
                exact=bool(payload.get("exact")),
                bookmarks=bool(payload.get("bookmarks")),
                dates=payload.get("dates") or None,
                include_undated=bool(payload.get("include_undated")),
                respect_filters=bool(payload.get("respect_filters")),
                progress=note,
                live=payload.get("live") or None,
                sources=payload.get("sources"),
                rebuild=bool(payload.get("rebuild")),
                groups=payload.get("groups"),
                group_path=payload.get("group_path"),
                column_filters=payload.get("column_filters"),
                sort=payload.get("sort", "date"),
                descending=bool(payload.get("descending")),
                rows_only=bool(payload.get("rows_only")),
            )
        if kind == "chainsaw":
            return lambda note: self.run_chainsaw(identifier, progress=note)
        if kind == "detect":
            return lambda note: self.detect(
                identifier,
                payload.get("min_level") or "low",
                progress=note,
                summary_only=payload.get("summary_only") is True,
            )
        if kind == "report":
            if payload.get("client"):
                return lambda note: self.client_report(
                    identifier,
                    payload.get("title") or "",
                    payload.get("description") or "",
                    analyst=payload.get("analyst") or "",
                    include_findings=payload.get("findings") is True,
                    include_coverage=bool(payload.get("coverage")),
                    pdf=bool(payload.get("pdf")),
                    progress=note,
                    redactions=payload.get("redactions"),
                    preview_token=payload.get("preview_token") or "",
                    language=payload.get("language", "en"),
                    format=payload.get("format", ""),
                    template_token=payload.get("template_token") or "",
                )
            if payload.get("pdf") and payload.get("name"):
                return lambda note: self.report_pdf(
                    identifier,
                    payload["name"],
                    progress=note,
                    template_token=payload.get("template_token") or "",
                )
            return lambda note: self.report(
                identifier,
                payload.get("title") or "Investigation report",
                payload.get("description") or "",
                bookmarks_only=bool(payload.get("bookmarks_only")),
                limit=int(payload.get("limit") or 2000),
                respect_filters=payload.get("respect_filters", True) is not False,
                selected=payload.get("selected") or None,
                timeline=payload.get("timeline") or None,
                live=payload.get("live") or None,
                progress=note,
            )
        if kind == "coverage":
            return lambda note: self.coverage(
                identifier,
                expected=payload.get("expected") or "observed",
                expected_tools=payload.get("tools") or None,
                verify_hashes=bool(payload.get("verify_hashes")),
                deep_checks=payload.get("deep_checks", True) is not False,
            )
        if kind == "package":
            return lambda note: self.export_package(
                identifier, bool(payload.get("include_sources", True)), progress=note
            )
        raise ServiceError(f"Unknown task: {kind}")

    def task(self, job_id: str) -> dict:
        with self._lock:
            self._prune_jobs_locked()
            job = self._jobs.get(job_id)
            if job is None:
                raise ServiceError("This task does not exist.")
            if job.get("status") in ("running", "cancelling") and "started_monotonic" in job:
                job["progress"]["elapsed"] = round(clock.monotonic() - job["started_monotonic"], 1)
            return {
                "job": job_id,
                "kind": job.get("kind"),
                "preview_available": job["status"] == "running" and "layout_preview" in job,
                "preview_revision": job.get("preview_revision", 0),
                "status": job["status"],
                "message": english.english_text(job.get("message", "")),
                "started": job.get("started"),
                "finished": job.get("finished"),
                "error": english.english_text(job["error"]) if job.get("error") else None,
                "progress": {
                    key: english.english_text(value) if isinstance(value, str) else value
                    for key, value in (job.get("progress") or {}).items()
                },
                "log": [english.english_text(line) for line in list(job.get("log") or [])[-12:]],
                "result": job.get("result"),
            }

    def layout_preview(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job["status"] != "running" or "layout_preview" not in job:
                raise ServiceError("The combined grid preview is unavailable.")
            return job["layout_preview"]

    def cancel_task(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise ServiceError("This task does not exist.")
            if job["status"] != "running":
                return {"job": job_id, "status": job["status"], "cancelled": False}
            job["status"] = "cancelling"
            job["stop_requested"] = True
            job["message"] = "Stopping at the next checkpoint…"
            event = job.get("cancel")
            if event is not None:
                event.set()
        return {"job": job_id, "status": "cancelling", "cancelled": True}

    @_case_operation
    def reorder_analyses(self, identifier: str, order: list[int], *, expected_paths=None) -> dict:
        """Put the open analyses in the order the analyst wants, as the desktop's dialog does.

        `order` lists the current indexes, first to last; anything missing keeps its
        place at the end, so a stale dialog cannot drop an analysis.
        """
        data = self.library.read(identifier)
        folder = self.library.folder(identifier)
        session = data.get("session")
        if not session:
            raise ServiceError("This case holds no analysis to reorder.")
        if expected_paths is not None and expected_paths != [
            entry["recorded_path"] for entry in self._analyses(data)
        ]:
            raise ServiceError("The source analyses changed. Refresh the order before saving.")
        snapshots, active, closed = self._read_case_session(folder, data, with_closed=True)
        seen, ordered = set(), []
        for position in order or []:
            try:
                index = int(position)
            except (TypeError, ValueError):
                continue
            if 0 <= index < len(snapshots) and index not in seen:
                seen.add(index)
                ordered.append(snapshots[index])
        ordered.extend(item for position, item in enumerate(snapshots) if position not in seen)
        if len(ordered) != len(snapshots):
            raise ServiceError("The requested order does not match the analyses.")
        new_active = ordered.index(snapshots[active]) if active >= 0 else -1
        collections = [
            entry for entry in (data.get("collections") or []) if isinstance(entry, dict)
        ]
        self.close_case(identifier)
        self.library.save(
            identifier,
            ordered,
            new_active,
            collections,
            data.get("active_collection"),
            data.get("revision"),
            closed=closed,
        )
        return {
            "analyses": len(ordered),
            "active": new_active,
            "labels": [self._label(item.source_info, item.path) for item in ordered],
        }

    @_case_operation
    def save_case(
        self, identifier: str, index: int | None = None, display: dict | None = None
    ) -> dict:
        """Write the case's session again, which leaves a state to recover in its History.

        Every command that changes the tabs already does this; Save case is the analyst
        asking for a recovery point now, as the desktop's command does, and being told it
        is there.
        """
        data = self.library.read(identifier)
        snapshots, active, closed = self._session_snapshots(identifier, with_closed=True)
        if display is not None:
            if index is None or not 0 <= index < len(snapshots):
                raise ServiceError("This analysis does not exist in the case.")
            saved_layout = self.save_display(identifier, index, display)
            if (snapshots[index].web_display or {}).get("session_view"):
                saved_layout["session_view"] = True
            snapshots[index].web_display = saved_layout
        if snapshots:
            collections = [
                entry for entry in (data.get("collections") or []) if isinstance(entry, dict)
            ]
            self.close_case(identifier)
            data = self.library.save(
                identifier,
                snapshots,
                active,
                collections,
                data.get("active_collection"),
                data.get("revision"),
                closed=list(closed),
            )
        # A case with no analysis has no session to write: it is saved, and says so.
        return {
            "analyses": len(snapshots),
            "recovery_points": self.history(identifier)["count"],
            "revision": data["revision"],
        }

    def history(self, identifier: str) -> dict:
        """The case's History folder: the states the desktop lets the analyst recover."""
        folder = self.library.folder(identifier) / "History"
        entries = []
        if folder.is_dir():
            files = []
            for path in folder.glob("*.json"):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                files.append((stat.st_mtime_ns, path, stat))
            for _, path, stat in sorted(files, reverse=True)[:200]:
                when = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds")
                entries.append(
                    {
                        "name": path.name,
                        "bytes": stat.st_size,
                        "when": when,
                        "label": self._state_label(path),
                    }
                )
        return {"entries": entries, "folder": str(folder), "count": len(entries)}

    @staticmethod
    def _state_label(path: Path) -> str:
        """What a recorded state holds, in words: a file named by a hash tells nothing."""
        try:
            if path.stat().st_size > 1024 * 1024:
                return ""
            recorded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        if not isinstance(recorded, dict):
            return ""
        count = recorded.get("analysis_count")
        parts = [f"{count} analysis(es)" if isinstance(count, int) else ""]
        status = str(recorded.get("status") or "")
        if status:
            parts.append(f"status {status}")
        return "Case state" + (
            " — " + ", ".join(part for part in parts if part) if any(parts) else ""
        )

    def history_file(self, identifier: str, name: str) -> dict:
        """One recorded state, as JSON, for reading before a recovery."""
        folder = self.library.folder(identifier) / "History"
        if "/" in name or "\\" in name or not name.endswith(".json"):
            raise ServiceError("Invalid history name.")
        path = folder / name
        if not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
            raise ServiceError("This history entry does not exist.")
        payload = json.loads(path.read_text(encoding="utf-8"))
        return {"name": path.name, "content": payload}

    @_case_operation
    def restore_history(self, identifier: str, name: str) -> dict:
        """Put a recorded state back, after keeping the current one.

        The desktop's recovery does the same: the present `case.json` is written into
        the History folder first, so a recovery is itself recoverable.
        """
        self._require_idle_case(identifier)
        # Coordinate with other Host and Desktop processes, from validation
        # through publication. The per-case gate only protects this process.
        with self.library.lease(identifier), self.library.lock(identifier):
            return self._restore_history_locked(identifier, name)

    def _restore_history_locked(self, identifier, name):
        from fireblade.core.layout import write_json

        folder = self.library.folder(identifier)
        if "/" in name or "\\" in name or not name.endswith(".json"):
            raise ServiceError("Invalid history name.")
        source = folder / "History" / name
        if not source.is_file() or source.stat().st_size > 8 * 1024 * 1024:
            raise ServiceError("This history entry does not exist.")
        recorded = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(recorded, dict) or recorded.get("format") != "fireblade-case":
            raise ServiceError("This file is not a recorded case state.")
        if str(recorded.get("id")) != identifier:
            raise ServiceError("This recorded state belongs to another case.")
        try:
            self.library.validate(recorded)
        except (ValueError, KeyError, TypeError) as exc:
            raise ServiceError("The recorded case state is invalid.") from exc
        session = str(recorded.get("session") or "")
        if session and not (folder / session).is_file():
            raise ServiceError("The session this state points to is no longer in the case.")
        if session:
            # Check the session format, active tab, views and binary headers
            # before publication. Leave path resolution to the Host below so
            # moved Desktop cases can still be recovered.
            try:
                read_session(folder / session, with_closed=True, retain_unavailable=lambda _: True)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                raise ServiceError(
                    "The saved session is invalid. The current state is kept."
                ) from exc
        layouts, seen = [], set()
        # The Host can resolve moved Desktop paths; retain that feature but
        # require every recorded analysis (also a closed tab) to be available
        # before replacing the current recovery state.
        for closed in (False, True):
            entries = self._analyses(recorded, closed=closed)
            count = recorded.get("closed_analysis_count" if closed else "analysis_count", 0)
            if len(entries) != count or any(not entry["found"] for entry in entries):
                raise ServiceError("A saved analysis is unavailable. The current state is kept.")
            for entry in entries:
                location = Path(entry["path"]).resolve()
                if location in seen:
                    raise ServiceError("Several saved analyses refer to the same file.")
                seen.add(location)
                try:
                    with closing(
                        Case(location, settings=self._settings(), shared_read=True)
                    ) as case:
                        self._verify_source_fingerprint(case, entry["source_info"])
                    display = entry["web_display"]
                    if display is not None:
                        if not isinstance(display, dict):
                            raise ValueError("Invalid column layout")
                        self._display_fields(display)
                        if not closed:
                            layouts.append((entry["index"], display))
                except (
                    ServiceError,
                    OSError,
                    ValueError,
                    TypeError,
                    KeyError,
                    duckdb.Error,
                ) as exc:
                    raise ServiceError(
                        "A saved analysis is unavailable. The current state is kept."
                    ) from exc
        current = folder / "case.json"
        if current.is_file():
            data = json.loads(current.read_text(encoding="utf-8"))
            revision = str(data.get("revision") or "")
            if revision:
                keep = folder / "History" / f"{revision}.json"
                if not keep.exists():
                    write_json(keep, data)
        self.close_case(identifier)
        write_json(current, recorded)
        for index, display in layouts:
            self.save_display(identifier, index, display)
        return {
            "restored": name,
            "revision": recorded.get("revision"),
            "analyses": recorded.get("analysis_count"),
            "updated": recorded.get("updated"),
        }

    @_case_operation(grid_read=True)
    def filter_text(self, identifier: str, index: int, text: str) -> dict:
        """Parse a text filter (``Contains([User], 'a') And [ID] >= 10``) with the desktop's parser."""
        from fireblade.core.filter_text import parse_filter

        if not text.strip():
            raise ServiceError("Type an expression first.")
        case = self._case_for(identifier, index)
        with case.lock:
            expression = parse_filter(text, case.headers)
            case.condition(expression)
        return {"expression": expression}

    def _grid_entry(self, identifier, fields):
        """Resolve only the requested source when opening a grid or committing its edit."""
        if not fields:
            return None
        recorded = fields["recorded_path"]
        folder = self.library.folder(identifier)
        offline = self.import_storage.unavailable_for(folder, Path(recorded))
        path = (
            None if offline else self._resolve_analysis(folder, recorded, fields.get("source_info"))
        )
        return {
            "recorded_path": recorded,
            "path": str(path or ""),
            "found": path is not None,
            "view": {"timestamp_columns": fields["timestamps"]},
            "source_info": fields.get("source_info", {}),
            "unavailable_destination": offline,
        }

    def _recorded_case(self, identifier: str, index: int, recorded_path: str | None):
        """Guard a pending grid edit against a changed layout or a closed analysis."""
        entry = None
        if recorded_path is not None:
            fields = self._assert_recorded_path(identifier, index, recorded_path)
            entry = self._grid_entry(identifier, fields)
            if not entry or not entry["found"]:
                raise ServiceError(
                    "The source analysis changed. Refresh the view before editing this record."
                )
        return self._case_for(identifier, index, entry)

    def _assert_recorded_path(self, identifier, index, recorded_path):
        fields = self._grid_session(identifier, index)
        if recorded_path is not None and (not fields or fields["recorded_path"] != recorded_path):
            raise ServiceError("The source analysis changed. Refresh the view before continuing.")
        return fields

    @staticmethod
    def _verify_source_fingerprint(case, expected):
        """Keep the acquisition and its interpretation together, not just its bytes."""
        # A workbook has one digest for every worksheet. Two separately
        # acquired CSVs can also have identical bytes, but different provenance.
        # Validate the recorded source fields (older sessions may omit some)
        # while allowing presentation-only labels to differ.
        for key in Library.SOURCE_FINGERPRINT_FIELDS:
            recorded = expected.get(key)
            if recorded is None or recorded == "":
                continue
            actual = case.info.get(key, "")
            same = (
                actual == recorded
                if isinstance(recorded, (list, dict))
                else str(actual) == str(recorded)
            )
            if not same:
                raise ServiceError(
                    "The source fingerprint changed. Restore the recorded analysis before reading it."
                )

    def _case_for(
        self, identifier: str, index: int, entry: dict | None = None, *, fields=None
    ) -> Case:
        """Reuse a handle only for the source that the current session assigns to its index."""
        if entry is None and fields is None:
            fields = self._grid_session(identifier, index)
        source = entry if entry is not None else fields
        if not source:
            raise ServiceError("This analysis does not exist in the case.")
        if entry is None:
            entry = self._grid_entry(identifier, fields)
        key = (identifier, index)
        handles = getattr(self._local, "layout_handles", None)
        path = Path(entry["path"])
        previous = path.stat() if entry["found"] else None
        if handles is not None and previous is not None:
            case = self._open_grid(identifier, entry, path, previous, read_only=True)
            return handles.enter_context(closing(case))
        with self._lock:
            existing = self._open.get(key) if handles is None else None
            if not entry["found"]:
                if existing is not None:
                    self._open.pop(key).close()
                    self._search_cache.invalidate_case(identifier)
                if destination := entry.get("unavailable_destination"):
                    raise ServiceError(
                        f"Reconnect import destination '{destination}' to read this analysis."
                    )
                raise ServiceError(
                    "The analysis file is missing from the case "
                    f"(recorded path: {entry['recorded_path']})."
                )
            if existing is not None:
                if (
                    existing.review_recorded_path == source["recorded_path"]
                    and existing.path == path
                    and existing.review_source_identity == (previous.st_dev, previous.st_ino)
                ):
                    try:
                        self._verify_source_fingerprint(existing, source.get("source_info") or {})
                    except ServiceError:
                        self._open.pop(key).close()
                        self._search_cache.invalidate_case(identifier)
                        raise
                    existing.review_timestamps = (entry.get("view") or {}).get(
                        "timestamp_columns"
                    ) or []
                    # Keep recently visited families, not just the last four
                    # opened once. A back-and-forth review should stay warm.
                    self._open.pop(key)
                    self._open[key] = existing
                    return existing
                self._open.pop(key).close()
                self._search_cache.invalidate_case(identifier)
                if existing.review_recorded_path == source["recorded_path"]:
                    raise ServiceError(
                        "The source file changed. Refresh the case before continuing."
                    )
            if len(self._open) >= self.MAX_OPEN:
                # A different case may be rendering outside the service lock. Never
                # close its handle in the middle of that operation, or wait for its
                # gate while holding the job/status lock. The cache may briefly grow
                # beyond its target when every other case is busy.
                for oldest in list(self._open):
                    gate = self._case_operations.setdefault(oldest[0], threading.RLock())
                    if not gate.acquire(blocking=False):
                        continue
                    try:
                        self._open.pop(oldest).close()
                    except Exception:  # a broken handle must not block the new one
                        pass
                    finally:
                        gate.release()
                    break
        # The case gate protects opening its handle. Keep storage I/O out of the
        # service lock so other work can start, report progress, and accept Stop.
        case = self._open_grid(identifier, entry, path, previous, read_only=False)
        with self._lock:
            self._open[key] = case
        return case

    def _open_grid(self, identifier, entry, path, previous, *, read_only):
        case = Case(path, settings=self._settings(), read_only=read_only)
        try:
            if not os.path.samestat(previous, path.stat()):
                raise ServiceError(
                    "The source file changed while opening the grid. Refresh the case."
                )
            self._verify_source_fingerprint(case, entry.get("source_info") or {})
            case.review_source_identity = (previous.st_dev, previous.st_ino)
            case.review_folder = self.library.folder(identifier)
            case.review_recorded_path = entry["recorded_path"]
            case.review_timestamps = (entry.get("view") or {}).get("timestamp_columns") or []
            return case
        except BaseException:
            case.close()
            raise

    def close(self):
        """Stop owned background work before closing handles or deleting scratch files."""
        with self._lock:
            if self._closed:
                return
            self._closing = True
            workers, collections = [], []
            for job in self._jobs.values():
                if job.get("finished"):
                    continue
                if job.get("thread") is not None:
                    workers.append(job["thread"])
                if job.get("committing"):
                    continue  # An atomic publication in progress is allowed to settle.
                job["stop_requested"] = True
                if job.get("cancel"):
                    job["cancel"].set()
                if job.get("archive_prompt"):
                    job["archive_prompt"].stop()
                if job.get("collection") is not None:
                    collections.append(job["collection"])
        for collection in collections:
            with suppress(OSError, ValueError):
                collection.interrupt()
        deadline = clock.monotonic() + 15
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(max(0, deadline - clock.monotonic()))
        with self._idle:
            while self._activities and clock.monotonic() < deadline:
                self._idle.wait(max(0, deadline - clock.monotonic()))
            if self._activities or any(worker.is_alive() for worker in workers):
                raise ServiceError(
                    "Background work has not stopped; case handles and recovery files are kept."
                )
            gates = list(self._case_operations.values())
        acquired = []
        try:
            for gate in gates:
                if not gate.acquire(timeout=max(0, deadline - clock.monotonic())):
                    raise ServiceError("A case is still busy; its handles have been kept.")
                acquired.append(gate)
            before = {
                identifier: self._timeline_stamps_before(identifier)
                for identifier in {key[0] for key in self._timelines}
            }
            paths = {}
            with self._lock:
                self._closed = True
                for (identifier, _), case in self._open.items():
                    with suppress(Exception):
                        paths.setdefault(identifier, set()).add(str(case.path))
                        case.close()
                self._open.clear()
                self._collection_tree_cache.clear()
                self._collection_tree_bytes = 0
            with self._timeline_lock:
                for identifier, stamps in before.items():
                    with suppress(duckdb.Error, OSError):
                        self._refresh_timeline_stamps(
                            identifier, stamps, paths.get(identifier, set())
                        )
                for store in self._timelines.values():
                    with suppress(Exception):
                        store.close()
                self._timelines.clear()
            shutil.rmtree(self._temporary_dir, ignore_errors=True)
            with self._lock:
                self._downloads.clear()
        finally:
            for gate in reversed(acquired):
                gate.release()

    @_case_operation
    def columns(self, identifier: str, index: int) -> list[str]:
        case = self._case_for(identifier, index)
        return META_COLUMNS + column_labels(case)

    @_case_operation(grid_read=True)
    def column_values(
        self, identifier, index, column, text="", offset=0, context=None, *, recorded_path=None
    ):
        case = self._recorded_case(identifier, index, recorded_path)
        context = context or {}
        source_files = column is None
        if source_files:
            if not grid_review.organized(case):
                return {
                    "column": None,
                    "values": [[case.info.get("path", ""), case.info.get("rows", 0)]],
                    "next": None,
                }
            column = 1
        fields = ("search", "expression", "bookmarks_only", "groups", "interval")
        filters = [
            item for item in context.get("filters", []) if len(item) == 3 and item[0] != column
        ]
        view = self._view_from(
            case, filters=filters, **{key: context[key] for key in fields if key in context}
        )
        result = grid_review.facets(
            case,
            column,
            view,
            context.get("path") or (),
            text[:500],
            offset,
            all_values=source_files,
        )
        if source_files:
            result["column"] = column
        return result

    @_case_operation
    def row_mark(self, identifier, index, row, code, label, expected, *, recorded_path=None):
        if self._grid_session(identifier, index).get("result_grid"):
            raise ServiceError("Open the source row to tag the evidence.")
        case = self._recorded_case(identifier, index, recorded_path)
        folder = self.library.folder(identifier)
        return grid_review.save_mark(
            self, identifier, index, folder, case, row, code, label, expected
        )

    @_case_operation
    def row_marks(self, identifier, index, rows, code, label, *, recorded_path):
        if self._grid_session(identifier, index).get("result_grid"):
            raise ServiceError("Open the source row to tag the evidence.")
        if not recorded_path:
            raise ValueError("The original source identity is unavailable. Refresh the case.")
        case = self._recorded_case(identifier, index, recorded_path)
        folder = self.library.folder(identifier)
        return grid_review.save_marks(self, identifier, index, folder, case, rows, code, label)

    def _evidence_reference(self, identifier, case, row):
        try:
            key = grid_review.record_keys(self, self.library.folder(identifier), case, [row]).get(
                row
            )
        except (OSError, ValueError, KeyError):
            return None
        return {"record": key[0], "line": key[1]} if key else None

    @_case_operation
    def case_bookmarks(
        self,
        identifier,
        offset=0,
        limit=50,
        *,
        query="",
        source="",
        note_state="all",
        analysis_path=None,
    ):
        """One filtered page across open and closed analyses, keeping original evidence references."""
        from itertools import islice

        from fireblade.web.row_tags import indexed_cases

        folder = self.library.folder(identifier)
        seen = set()
        rows = []
        total = 0
        for entry, case in indexed_cases(self, identifier, analysis_path=analysis_path):
            if case is None or case.path in seen:
                continue
            seen.add(case.path)
            with case.lock, case.operation():
                relation = grid_review.row_bookmarks_relation(case, entry["closed"]) + " b"
                merged = grid_review.organized(case)
                conditions, args = [], []
                if note_state == "with_note":
                    conditions.append("length(trim(coalesce(b.note,''))) > 0")
                elif note_state == "without_note":
                    conditions.append("length(trim(coalesce(b.note,''))) = 0")
                if query or (source and merged):
                    relation += " JOIN events ON __row_id=b.row_id"
                if source:
                    if merged:
                        conditions.append(
                            "contains(lower(concat_ws(' ', ?, " + case.column(1) + ")),lower(?))"
                        )
                        args.extend([entry["label"], source])
                    elif (
                        source.casefold()
                        not in (entry["label"] + " " + str(case.info.get("path") or "")).casefold()
                    ):
                        continue
                if query:
                    if case.sparse:
                        from fireblade.core.sparse_union import values_sql

                        fields_sql = "array_to_string(" + values_sql(case) + ", ' ')"
                    else:
                        parts = [
                            f"CAST({case.column(i)} AS VARCHAR)" for i in range(len(case.headers))
                        ]
                        fields_sql = "concat_ws(' ', " + ", ".join(parts) + ")" if parts else "''"
                    conditions.append(
                        "contains(lower(concat_ws(' ', b.note, ?, ?, " + fields_sql + ")),lower(?))"
                    )
                    args.extend([entry["label"], str(case.info.get("path") or ""), query])
                where = " WHERE " + " AND ".join(conditions) if conditions else ""
                count = case.db.execute(
                    "SELECT count(*) FROM " + relation + where, args
                ).fetchone()[0]
                start = max(0, offset - total)
                total += count
                if start >= count or len(rows) >= limit:
                    continue
                notes = case.db.execute(
                    f"SELECT b.row_id,b.note FROM {relation}{where} ORDER BY b.row_id LIMIT ? OFFSET ?",
                    [*args, limit - len(rows), start],
                ).fetchall()
                ids = [row for row, _ in notes]
                keys = grid_review.record_keys(self, folder, case, ids)
                values = case.rows_by_ids(ids)
                for row, note in notes:
                    record, line = keys[row]
                    fields = values[row][1:]
                    source_file = fields[1] if merged else case.info.get("path")
                    evidence = (
                        str(value)[:100]
                        for value in fields[3 if merged else 0 :]
                        if value is not None and value != ""
                    )
                    excerpt = " · ".join(islice(evidence, 4))[:240]
                    rows.append(
                        {
                            "record": record,
                            "line": line,
                            "analysis": entry["label"],
                            "file": source_file,
                            "note": note or "",
                            "closed": entry["closed"],
                            "excerpt": excerpt,
                        }
                    )
        return {"rows": rows, "total": total, "offset": offset, "limit": limit}

    @_case_operation
    def open_case_bookmark(self, identifier, record, line):
        from fireblade.web.row_tags import read_reference

        if not isinstance(record, str):
            raise ServiceError("Invalid evidence link.")

        def locate(index, row, case, _label):
            with case.lock, case.operation():
                relation = grid_review.row_bookmarks_relation(case, index is None)
                if not case.db.execute(
                    f"SELECT 1 FROM {relation} WHERE row_id=?", [row]
                ).fetchone():
                    raise ServiceError("This row is no longer bookmarked in this case.")
            return index, row, str(case.path)

        index, row, path = read_reference(self, identifier, record, line, locate)
        closed = index is None
        entries = self._analyses(self.library.read(identifier), closed=closed)
        entry = next(item for item in entries if item["path"] == path)
        if closed:
            index = self.reopen_analysis(identifier, entry["index"])["index"]
        return {
            "analysis": index,
            "row": row,
            "recorded_path": entry["recorded_path"],
            "reopened": closed,
        }

    @_case_operation
    def update_case_bookmark(self, identifier, record, line, note, expected):
        """Edit an existing bookmark through its original row, not a temporary grid index."""
        if not isinstance(note, str) or not isinstance(expected, str) or len(note) > 16384:
            raise ServiceError("Invalid bookmark note.")
        found = self.open_case_bookmark(identifier, record, line)
        index, row = found["analysis"], found["row"]
        case = self._recorded_case(identifier, index, found["recorded_path"])
        before = self._timeline_stamps_before(identifier)
        with case.lock:
            current = case.bookmarks([row])
            if row not in current or (current[row] or "") != expected:
                raise ServiceError("The bookmark changed. Refresh the review grid before editing.")
            case.bookmark_many([row], note.strip(), "replace")
        self._update_timeline_bookmarks(identifier, index, case, [row], before)
        return {"note": note.strip(), "reopened": found["reopened"]}

    @_case_operation
    def evidence_row(self, identifier, record, line, *, strict=True):
        if not record or len(record) > 4096 or not 1 <= line < 2**63:
            raise ServiceError("Invalid evidence link.")
        folder = self.library.folder(identifier)
        aliases = grid_review.portable_aliases(folder)
        entries = self._analyses(self.library.read(identifier))
        name = Path(record).name
        match, original_path = None, None
        for entry in entries:
            if not entry["found"]:
                continue
            info = entry["source_info"]
            if strict and not (
                info.get("row_sources")
                or info.get("storage_format")
                or name
                in {
                    Path(entry["path"]).name,
                    Path(entry["recorded_path"].replace("\\", "/")).name,
                }
            ):
                continue
            case = self._case_for(identifier, entry["index"], entry)
            for item in grid_review.source_ranges(case):
                if not 1 <= line <= item["rows"]:
                    continue
                if grid_review.record_path(self, folder, case, item["path"], aliases) != record:
                    continue
                candidate = {"analysis": entry["index"], "row": item["first_row"] + line - 1}
                if not strict:
                    return candidate
                if original_path is None:
                    match, original_path = candidate, item["path"]
                elif original_path != item["path"]:
                    raise ServiceError("Several original files match this evidence link.")
        if match is not None:
            return match
        raise ServiceError("This source record is outside the currently open grids.")

    def marked_row(self, identifier, record, line):
        return self.evidence_row(identifier, record, line, strict=False)

    def _column_scope(self, case, context):
        context = context or {}
        fields = ("search", "filters", "expression", "bookmarks_only", "groups", "interval")
        view = self._view_from(case, **{key: context[key] for key in fields if key in context})
        path = context.get("path") or []
        if not isinstance(path, list) or len(path) > len(view.groups):
            raise ServiceError("Invalid grouping path.")
        where, args = case.where(view, path)
        outline = context.get("outline")
        if path or not outline or not view.groups:
            return where, args
        branches = outline.get("branches") if isinstance(outline, dict) else None
        if not isinstance(branches, list) or any(
            not isinstance(branch, list)
            or not 1 <= len(branch) <= len(view.groups)
            or any(value is not None and not isinstance(value, str) for value in branch)
            for branch in branches
        ):
            raise ServiceError("Invalid grouping branches.")
        paths = {tuple(branch) for branch in branches}
        expanded = outline.get("expanded") is True
        by_depth = {}
        for branch in sorted(paths, key=lambda value: (len(value), repr(value))):
            depth = len(branch)
            if not expanded and (
                depth != len(view.groups) or any(branch[:n] not in paths for n in range(1, depth))
            ):
                continue
            by_depth.setdefault(depth, []).append(branch)
        if not by_depth:
            return where, args

        # A partial outline exposes rows only in open leaves. An expanded
        # outline exposes every row except those under a collapsed branch.
        fields = [group_expression(case, view, column) for column in view.groups]
        terms = [
            f"[{', '.join(fields[:depth])}] IN (SELECT unnest(?::VARCHAR[][]))"
            for depth in by_depth
        ]
        predicate = ("NOT " if expanded else "") + "(" + " OR ".join(terms) + ")"
        return where + (" AND " if where else " WHERE ") + predicate, [*args, *by_depth.values()]

    @_case_operation
    def case_column_visibility(self, identifier, column, hidden):
        return {"hidden_columns": self.library.set_column_hidden(identifier, column, hidden)}

    @_case_operation
    def column_stats(self, identifier, index, column, context=None, recorded_path=None):
        case = self._recorded_case(identifier, index, recorded_path)
        if type(column) is not int or not 0 <= column < len(case.headers):
            raise ServiceError("Choose a column in this analysis.")
        where, args = self._column_scope(case, context)
        return grid_review.column_stats(case, column, where, args)

    @_case_operation(grid_read=True)
    def empty_columns(self, identifier: str, index: int, context: dict | None = None) -> list[int]:
        """Grid positions empty across all evidence rows in the current filter and group path."""
        case = self._case_for(identifier, index)
        where, args = self._column_scope(case, context)
        whitespace = "' ' || chr(9) || chr(10) || chr(13)"

        def scan():
            if case.sparse:
                from fireblade.core.sparse_union import FIELD_COLUMN, PREFIX

                present = {
                    row[0]
                    for row in case.db.execute(
                        f'SELECT DISTINCT unnest(list_transform(list_filter(map_entries("{FIELD_COLUMN}"), '
                        f"entry -> trim(entry.value, {whitespace}) <> ''), entry -> entry.key)) FROM events{where}",
                        args,
                    ).fetchall()
                }
                check = [*range(PREFIX), *range(len(case.info["headers"]), len(case.headers))]
            else:
                present = set()
                check = range(len(case.headers))
            checks = [
                f"bool_or(trim(CAST({case.column(i)} AS VARCHAR), {whitespace}) <> '')"
                for i in check
            ]
            if not checks:
                return []
            has_rows, *values = case.db.execute(
                "SELECT count(*) > 0, " + ", ".join(checks) + " FROM events" + where, args
            ).fetchone()
            present.update(i for i, value in zip(check, values) if value)
            return (
                tuple(i + 1 for i in range(len(case.headers)) if i not in present)
                if has_rows
                else ()
            )

        with case.lock, case.operation():
            return list(grid_review.scoped_result(case, "empty-columns" + where, args, scan))

    def _view_from(
        self,
        case,
        search: str = "",
        sort: int | None = None,
        descending: bool = False,
        sort_type: str = "text",
        filters: list[tuple[int, str, str]] | None = None,
        bookmarks_only: bool = False,
        groups: list[int] | None = None,
        sorts: list[tuple] | None = None,
        interval: str = "",
        expression: dict | None = None,
        summaries: list[tuple[int, str, str]] | None = None,
        order: str = "",
        order_descending: bool = True,
        order_summary: int = 0,
        total_summaries: list[tuple] | None = None,
        footer_mode: str = "hidden",
        show_total: bool = True,
        resolve_meridiem_sort: bool = True,
    ) -> View:
        """The desktop's View, from the parameters the page sends: one builder for rows and exports."""
        view = View(search=search or "", filters=[], bookmarks_only=bool(bookmarks_only))
        for column, operator, value in filters or ():
            if operator not in OPERATORS:
                raise ServiceError(f"Unknown filter operator: {operator}")
            if not 0 <= column < len(case.headers):
                raise ServiceError("Filter column outside the analysis.")
            view.filters.append(Filter(column, operator, value))
        if expression:
            from fireblade.core.models import condition_from_dict

            view.expression = condition_from_dict(_raw_condition(case, expression))
        # Compile every condition now: an incomplete expression, a pattern being
        # typed or a word in a number filter is a refusal, not a failed query.
        from fireblade.core.conditions import validate_operand
        from fireblade.core.rule_store import atoms

        try:
            leaves = list(view.filters)
            if view.expression is not None:
                leaves.extend(atoms(view.expression))
            for leaf in leaves:
                validate_operand(leaf.operator, leaf.value)
            with case.lock:
                for condition in view.filters:
                    case.condition(condition)
                if view.expression is not None:
                    case.condition(view.expression)
        except ValueError as exc:
            raise ServiceError(str(exc)) from exc
        keys = [(item[0], item[1], item[2] if len(item) > 2 else sort_type) for item in sorts or ()]
        if not keys and sort is not None:
            keys = [(sort, bool(descending), sort_type)]
        for column, _descending, kind in keys:
            if not 0 <= int(column) < len(case.headers):
                raise ServiceError("Sort column outside the analysis.")
            if kind not in ("text", "number", "timestamp"):
                raise ServiceError("Unknown sort type.")
        if keys:
            if resolve_meridiem_sort:
                keys = [
                    (
                        column,
                        flag,
                        "timestamp" if kind == "text" and case.has_meridiem(int(column)) else kind,
                    )
                    for column, flag, kind in keys
                ]
            view.sort_column, view.descending = int(keys[0][0]), bool(keys[0][1])
            view.sort_type = keys[0][2]
            view.sorts = [SortKey(int(column), kind, bool(flag)) for column, flag, kind in keys]
        if groups:
            for column in groups:
                field = int(column)
                if field not in (TAG_GROUP_COLUMN, BOOKMARK_GROUP_COLUMN) and not 0 <= field < len(
                    case.headers
                ):
                    raise ServiceError("Grouping column outside the analysis.")
            view.groups = [int(column) for column in groups]
            if TAG_GROUP_COLUMN in view.groups:
                from fireblade.web.row_tags import prepare_groups

                prepare_groups(self, case)
            if interval:
                if interval not in (
                    "value",
                    "year",
                    "quarter",
                    "month",
                    "week",
                    "day",
                    "hour",
                    "minute",
                    "second",
                ):
                    raise ServiceError("Unknown grouping interval.")
                view.group_intervals = {
                    str(column): interval
                    for column in view.groups
                    if column not in (TAG_GROUP_COLUMN, BOOKMARK_GROUP_COLUMN)
                }
        # Group summaries and their order, exactly the view fields the desktop sets.
        from fireblade.core.models import Summary

        def clean(entries, what):
            cleaned = []
            for entry in entries or ():
                column, operation, kind = entry[0], entry[1], entry[2]
                footer = entry[3] if len(entry) > 3 else -1
                if not 0 <= int(column) < len(case.headers):
                    raise ServiceError(f"{what} column outside the analysis.")
                if operation not in ("rows", "count", "distinct", "sum", "avg", "min", "max"):
                    raise ServiceError(f"Unknown summary operation: {operation}")
                if kind not in ("number", "text", "timestamp"):
                    raise ServiceError(f"Unknown summary kind: {kind}")
                if operation in ("sum", "avg") and kind != "number":
                    raise ServiceError("Sum and average need a numeric column.")
                if footer is not None and not -1 <= int(footer) < len(case.headers):
                    raise ServiceError("Footer column outside the analysis.")
                cleaned.append(Summary(int(column), operation, kind, footer))
            return cleaned

        cleaned_summaries = clean(summaries, "Summary")
        view.total_summaries = clean(total_summaries, "Total")
        if footer_mode not in ("hidden", "expanded", "always"):
            raise ServiceError("Unknown group footer mode.")
        view.group_footer_mode = footer_mode
        view.show_total_footer = bool(show_total)
        view.summaries = cleaned_summaries
        if order:
            if order not in ("count", "value", "summary"):
                raise ServiceError(f"Unknown group order: {order}")
            if order == "summary" and not cleaned_summaries:
                raise ServiceError("Ordering groups by a summary needs one summary.")
            view.group_order = order
            view.group_descending = bool(order_descending)
            view.group_summary = max(0, min(int(order_summary), max(0, len(cleaned_summaries) - 1)))
        return view

    @_case_operation(grid_read=True)
    def memory_record_page(self, identifier, index, recorded_path, query, after, limit):
        """Read a small page of published memory rows in source order."""
        case = self._recorded_case(identifier, index, recorded_path)
        limit = min(limit, case.settings.page_size)
        with case.operation():
            headers = column_labels(case)
            pid = re.fullmatch(r"pid:([0-9]{1,10})", query, re.IGNORECASE)
            if pid:
                columns = [
                    case.column(i)
                    for i, header in enumerate(case.headers)
                    if re.sub(r"[^a-z0-9]", "", header.casefold())
                    in {"pid", "processid", "tgid", "ownerpid"}
                ]
                if not columns:
                    return [], False
                where = (
                    " WHERE ("
                    + " OR ".join(f"TRY_CAST({column} AS DOUBLE) = ?" for column in columns)
                    + ")"
                )
                args = [int(pid[1])] * len(columns)
            else:
                where, args = case.where(View(search=query))
            where += " AND" if where else " WHERE"
            ids = [
                row[0]
                for row in case.db.execute(
                    "SELECT __row_id FROM events"
                    + where
                    + " __row_id > ? ORDER BY __row_id LIMIT ?",
                    [*args, after, limit + 1],
                ).fetchall()
            ]
            if not ids:
                return [], False
            # Read bounded excerpts only, even when a plugin emitted multi-megabyte cells.
            columns = [
                (label, case.column(i))
                for i, label in enumerate(headers)
                if not label.startswith("__")
            ]
            display = columns[:16]
            match_columns = columns if query and not pid else []
            projections = [f"left(CAST({column} AS VARCHAR), 240)" for _, column in display]
            bindings = []
            for _, column in match_columns:
                value = f"CAST({column} AS VARCHAR)"
                match = f"strpos(lower({value}), ?)"
                projections.append(
                    f"CASE WHEN {match} > 0 THEN substr({value}, greatest({match} - 32, 1), 192) END"
                )
                bindings.extend([query.lower(), query.lower()])
            selected = ", ".join(["__row_id", *projections])
            rows = case.db.execute(
                f"SELECT {selected} FROM events WHERE __row_id IN (SELECT unnest(?::BIGINT[])) ORDER BY __row_id",
                [*bindings, ids[:limit]],
            ).fetchall()
            previews = []
            for row_id, *values in rows:
                fields = {label[:120]: value for (label, _), value in zip(display, values) if value}
                matches = [
                    (label[:120], value)
                    for (label, _), value in zip(match_columns, values[len(display) :])
                    if value
                ][:4]
                previews.append({"row_id": row_id, "fields": fields, "matches": matches})
            return previews, len(ids) > limit

    @_case_operation(grid_read=True)
    def rows(
        self,
        identifier: str,
        index: int,
        offset: int = 0,
        limit: int = 200,
        search: str = "",
        sort: int | None = None,
        descending: bool = False,
        sort_type: str = "text",
        filters: list[tuple[int, str, str]] | None = None,
        bookmarks_only: bool = False,
        groups: list[int] | None = None,
        path: list[str] | None = None,
        expanded: bool = False,
        sorts: list[tuple] | None = None,
        interval: str = "",
        expression: dict | None = None,
        summaries: list[tuple[int, str, str]] | None = None,
        order: str = "",
        order_descending: bool = True,
        order_summary: int = 0,
        total_summaries: list[tuple] | None = None,
        footer_mode: str = "hidden",
        show_total: bool = True,
        date_format: str = "source",
        date_pattern: str = "",
        columns: list[int] | None = None,
        position: int | None = None,
        source_row: int | None = None,
        event_column: int | None = None,
        event_value: str = "",
        branches: list[list[str | None]] | None = None,
        include_display: bool = False,
        recorded_path: str | None = None,
        column_schema: str | None = None,
        initial_columns: int | None = None,
    ) -> dict:
        session = self._grid_session(identifier, index)
        if recorded_path is not None and session.get("recorded_path") != recorded_path:
            raise ServiceError(
                "The source analysis changed. Refresh the case before reading this grid."
            )
        case = self._case_for(identifier, index, fields=session)
        view = self._view_from(
            case,
            search=search,
            sort=sort,
            descending=descending,
            sort_type=sort_type,
            filters=filters,
            bookmarks_only=bookmarks_only,
            groups=groups,
            sorts=sorts,
            interval=interval,
            expression=expression,
            summaries=summaries,
            order=order,
            order_descending=order_descending,
            order_summary=order_summary,
            total_summaries=total_summaries,
            footer_mode=footer_mode,
            show_total=show_total,
        )
        timestamps = list(session.get("timestamps") or [])
        limit = max(1, min(int(limit), 1000))
        offset = max(0, int(offset))
        depth = tuple(path or ())
        if branches is not None and any(
            not 1 <= len(branch) <= len(view.groups) for branch in branches
        ):
            raise ServiceError("Invalid grouping branch.")
        outline = None
        outline_total = None
        located_row = None
        labels, schema_id = _grid_columns(case)
        projection = None
        projected = False
        paint_rules = None

        def column_window():
            requested = columns
            if requested is None:
                if len(labels) <= (initial_columns or 128):
                    return None
                requested = list(range(min(initial_columns or 64, len(labels))))
            if len(requested) > len(labels) or any(
                type(i) is not int or not 0 <= i < len(labels) for i in requested
            ):
                raise ServiceError("Invalid column window")
            return list(dict.fromkeys([0, *requested]))

        with case.lock:
            if event_column is not None or source_row is not None:
                if source_row is not None and (
                    event_column is not None or not 1 <= source_row < 2**63
                ):
                    raise ServiceError("Choose one valid source row.")
                # An exact event jump from a partial tree focuses its branch, even
                # when that branch is collapsed or beyond the current page.
                if branches:
                    expanded = False
                if position is not None:
                    raise ServiceError("Choose a position or an event identifier.")
                try:
                    position, located_row, depth = grid_review.locate_event(
                        case,
                        view,
                        () if source_row is not None else depth,
                        event_column,
                        str(source_row) if source_row is not None else event_value,
                        expanded=expanded and bool(view.groups),
                    )
                except ValueError as exc:
                    raise ServiceError(str(exc)) from exc
            if position is not None:
                if not 1 <= position < 2**63:
                    raise ServiceError("Enter a valid positive position.")
                limit = min(limit, case.settings.page_size)
                offset = (position - 1) // limit * limit
            where, args = case.where(view)
            total = grid_review.scoped_result(
                case, "count(*) FROM events" + where, args, lambda: case.count(view)
            )
            if position is not None and not view.groups and position > total:
                raise ServiceError("That position is beyond the current view.")
            if (
                branches is not None
                and view.groups
                and not depth
                and event_column is None
                and source_row is None
            ):
                from fireblade.core.outline import partial_outline_page

                limit = min(limit, case.settings.page_size)
                try:
                    records, outline_total, offset = partial_outline_page(
                        case, view, offset, limit, expanded, branches
                    )
                except (RuntimeError, ValueError, duckdb.Error) as exc:
                    raise ServiceError(str(exc)) from exc
            elif expanded and view.groups:
                limit = min(limit, case.settings.page_size)
                records = case.outline_page(view, offset=offset, limit=limit)
                outline_total = case.db.execute(
                    'SELECT count(*) FROM "__fireblade_outline"'
                ).fetchone()[0]
            if outline_total is not None:
                page = [record["values"] for record in records if not record["group"]]
                outline = [json_value(record) if record["group"] else None for record in records]
            else:
                from fireblade.core.summaries import group_expression

                page_total = total
                if depth or view.groups:
                    where, args = case.where(view, depth)
                    count = "count(*)"
                    if len(depth) < len(view.groups):
                        field = group_expression(case, view, view.groups[len(depth)])
                        count = f"count(DISTINCT {field}) + coalesce(max(({field} IS NULL)::INT),0)"
                    with case.operation():
                        sql = f"SELECT {count} FROM events{where}"
                        page_total = grid_review.scoped_result(
                            case, sql, args, lambda: case.db.execute(sql, args).fetchone()[0]
                        )
                    offset = min(offset, max(0, (page_total - 1) // limit * limit))
                if len(depth) < len(view.groups):
                    page = case.page(view, path=depth, offset=offset, limit=limit)
                else:
                    projection = column_window()
                    if projection is not None:
                        # Colour rules can refer to any column, not just visible
                        # ones. In that case preserve the core's full logical row.
                        paint_rules = self._painting_rules(case)
                        projected = not any(paint_rules)
                    page = grid_review.leaf_page(
                        case,
                        view,
                        depth,
                        offset,
                        limit,
                        total,
                        projection=projection if projected else None,
                    )
            if position is not None and position > (
                outline_total if outline is not None else page_total
            ):
                raise ServiceError("That position is beyond the current view.")
            rows = [[json_value(value) for value in row] for row in page]
            totals = footer = None
            if view.total_summaries and view.show_total_footer:
                values = case.total_summary(view)
                totals = [json_value(value) for value in values[1:]]
            leaf = outline is None and bool(view.groups) and len(depth) == len(view.groups)
            if leaf and view.summaries and view.group_footer_mode != "hidden":
                from fireblade.core.summaries import summary_expressions

                where, args = case.where(view, depth)
                with case.operation():
                    found = case.db.execute(
                        "SELECT count(*)"
                        + "".join(", " + value for value in summary_expressions(case, view))
                        + " FROM events"
                        + where,
                        args,
                    ).fetchone()
                footer = [json_value(value) for value in found[1:]]
        grouped = outline is None and len(depth) < len(view.groups)
        positions = {column: i for i, column in enumerate(projection)} if projected else None
        if not grouped:
            from fireblade.core.timestamps import case_time, display_timestamp, format_timestamp

            derived_dates = {
                case.headers.index(spec["name"])
                for spec in case.derived
                if spec["operation"] == "timestamp" and spec["name"] in case.headers
            }
            date_cells = derived_dates | (
                set(timestamps) if date_format in ("iso", "iso7", "custom") else set()
            )
            for row in rows:
                for column in date_cells:
                    cell_index = positions.get(column + 1) if projected else column + 1
                    if (
                        cell_index is None
                        or cell_index >= len(row)
                        or not isinstance(row[cell_index], str)
                        or not row[cell_index]
                    ):
                        continue
                    value = row[cell_index]
                    if column in derived_dates and session["display_timezone"] != "UTC":
                        value = case_time(value, session["display_timezone"], preserve_format=True)
                    if date_format == "custom":
                        value = format_timestamp(value, date_pattern)
                    elif date_format in ("iso", "iso7"):
                        value = display_timestamp(value, date_format)
                    row[cell_index] = value
        if not grouped and "/results/organisation-" in str(session.get("source") or "").replace(
            "\\", "/"
        ):
            # The family a row belongs to is a name Kogarasu chose, in the core's language.
            artifact = next(
                (i for i, label in enumerate(labels) if label in ("Artifact", "Artefact")), None
            )
            if projected:
                artifact = positions.get(artifact)
            if artifact is not None:
                for row in rows:
                    if artifact < len(row) and isinstance(row[artifact], str):
                        row[artifact] = english.english_text(row[artifact])
        styles, rule_set = (
            ({}, [])
            if grouped or projected
            else self._painting(identifier, case, view, page, loaded=paint_rules)
        )
        if not grouped and projection is None:
            projection = column_window()
        if projection is not None and not projected:
            rows = [[row[i] for i in projection] for row in rows]
        clock_display = {}
        if not grouped and date_format != "custom":
            from fireblade.core.timestamps import meridiem_display

            indices = projection if projection is not None else range(len(labels))
            for row in rows:
                clocks = {
                    index: label
                    for index, value in zip(indices[1:], row[1:])
                    if (label := meridiem_display(value)) is not None
                }
                if clocks:
                    clock_display[str(row[0])] = clocks
        recmd = grid_review.recmd_columns(case.headers)
        visible_ids = [] if grouped else [row[0] for row in page]
        row_marks, has_row_tags = grid_review.marks(
            self, self.library.folder(identifier), case, visible_ids
        )
        cell_notes: dict[str, dict[str, str]] = {}
        for (row_id, column), note in case.cell_notes(visible_ids).items():
            cell_notes.setdefault(str(row_id), {})[str(column)] = note
        if recmd and grid_review.organized(case):
            recmd["file"] = 1  # the collection's source-file column
        return {
            **({"columns": labels} if schema_id is None or column_schema != schema_id else {}),
            **({"column_schema": schema_id} if schema_id is not None else {}),
            "recmd_columns": recmd,
            "rows": rows,
            "projection": projection,
            **({"clock_display": clock_display} if clock_display else {}),
            # which colour rule each row of the page answers to, and what each rule paints
            "styles": styles,
            "rule_set": rule_set,
            "total": int(total),
            "offset": offset,
            "limit": limit,
            "located_position": position,
            "located_row": located_row,
            "recorded_path": session["recorded_path"],
            "grouped": grouped,
            "outline": outline,
            "outline_total": outline_total,
            "page_total": outline_total if outline is not None else int(page_total),
            "row_marks": row_marks,
            "cell_notes": cell_notes,
            "row_bookmarks": {
                str(row): note or "" for row, note in case.bookmarks(visible_ids).items()
            },
            "bookmark_count": case.bookmark_count(),
            **(
                {"display": self._grid_display(case, session.get("display"))}
                if include_display
                else {}
            ),
            "has_row_tags": has_row_tags,
            "path": list(depth),
            "timestamps": timestamps,
            "summaries": [
                {
                    "column": item.column,
                    "name": column_label(case, item.column),
                    "operation": item.operation,
                    "kind": item.kind,
                }
                for item in view.summaries
            ],
            "order": view.group_order,
            "order_descending": view.group_descending,
            "summary_footers": [item.footer_column for item in view.summaries],
            "total_summaries": [
                {
                    "column": item.column,
                    "name": column_label(case, item.column),
                    "operation": item.operation,
                    "kind": item.kind,
                }
                for item in view.total_summaries
            ],
            "totals": totals,
            "footer": footer,
            "footer_mode": view.group_footer_mode,
        }

    def _painting_rules(self, case):
        """Resolve the local/shared rule lists without running their queries."""
        with case.lock:
            stored = case.view(self.RULES_VIEW)
        local = list(stored.format_rules) if stored else []
        shared = []
        if self._global_rules_enabled():
            book, _error, _store = self._global_rules_book()
            if book.rules:
                adapted, _skipped = book.adapt(list(case.headers))
                shared = [rule for rule in adapted if rule.enabled]
        return local, shared

    def _painting(self, identifier: str, case, view, page, *, loaded=None) -> tuple[dict, list]:
        """What colours the rows of a page: the analysis' rules, then the shared book's.

        The core decides which rule a row answers to (`Case.page_styles`, the call the desktop's
        grid makes), so an operator means here what it means there: an exact comparison is exact,
        a regular expression is one, a statistic is counted over the rows the filters leave. The
        client only paints what it is told.
        """
        import copy

        from fireblade.core.visual_bounds import resolve_rules

        local, shared = self._painting_rules(case) if loaded is None else loaded
        if not page or not (local or shared):
            return {}, []
        styled = copy.copy(view)
        styled.format_rules = local
        styled.global_rules_enabled = True
        try:
            with case.lock, case.operation():
                found = case.page_styles(styled, [tuple(row) for row in page], shared)
                rendered = resolve_rules(case, view, local + shared)
        except (ValueError, OSError, ArithmeticError, TypeError, KeyError) as exc:
            raise ServiceError(f"The colour rules cannot be evaluated: {exc}") from exc
        styles = {str(row_id): list(hits) for row_id, hits in found.items() if hits}
        rule_set = []
        for rule in rendered:
            payload = self._rule_payload(rule)
            payload["statistic"] = getattr(rule, "statistic", "") or ""
            rule_set.append(payload)
        return styles, rule_set

    @staticmethod
    def date_ranges() -> dict:
        """The named windows the desktop offers, read from the core's own table."""
        from fireblade.core.date_ranges import RANGES

        return {"ranges": [{"name": name} for name in RANGES]}

    @_case_operation
    def bookmarks(self, identifier: str, index: int) -> dict:
        case = self._case_for(identifier, index)
        with case.lock:
            notes = case.bookmarks()
        return {
            "bookmarks": [
                {"row_id": int(row_id), "note": note or ""} for row_id, note in notes.items()
            ]
        }

    @_case_operation
    def bookmark(
        self,
        identifier: str,
        index: int,
        row_id: int,
        note: str = "",
        column: int | None = None,
        *,
        mode: str | None = None,
        recorded_path: str | None = None,
    ) -> dict:
        """Mark a row, clear its bookmark note, or write a row or cell note.

        In the note path an empty string removes the existing bookmark or cell note.
        """
        case = self._recorded_case(identifier, index, recorded_path)
        if type(row_id) is not int or not 1 <= row_id <= case.info.get("rows", 0):
            raise ServiceError("Choose an evidence row.")
        if column is not None and (type(column) is not int or not 0 <= column < len(case.headers)):
            raise ServiceError("Choose a column in this analysis.")
        before = self._timeline_stamps_before(identifier) if column is None else {}
        with case.lock:
            if mode is None:
                clean = (note or "").strip()
                case.bookmark(row_id, clean or None, column)
                result = {"row_id": row_id, "column": column, "note": clean}
            else:
                if mode == "mark":
                    case.bookmark_many([row_id], mode="mark")
                bookmarks = case.bookmarks([row_id])
                if mode == "clear_note" and row_id in bookmarks:
                    case.bookmark_many([row_id], "", "replace")
                    bookmarks[row_id] = ""
                result = {
                    "row_id": row_id,
                    "note": bookmarks.get(row_id, ""),
                    "bookmarked": row_id in bookmarks,
                }
            if column is None:
                result["bookmark_count"] = case.bookmark_count()
        if column is None:
            self._update_timeline_bookmarks(identifier, index, case, [row_id], before)
        return result

    def _timeline_stamps_before(self, identifier):
        if not any(key[0] == identifier for key in self._timelines.copy()):
            return {}
        with self._timeline_lock:
            return {
                key: timeline_views.file_stamps(store.host_files)
                for key, store in self._timelines.items()
                if key[0] == identifier
            }

    def _refresh_timeline_stamps(self, identifier, before, written_paths):
        if not before:
            return
        with self._timeline_lock:
            for key, store in self._timelines.items():
                if key[0] != identifier or before.get(key) != store.host_stamps:
                    continue
                stamps = timeline_views.file_stamps(store.host_files)
                if all(
                    path in written_paths
                    or stamps[i * 2 : i * 2 + 2] == store.host_stamps[i * 2 : i * 2 + 2]
                    for i, path in enumerate(store.host_files)
                ):
                    store.host_stamps = stamps
                    if store.host_cache is not None:
                        with suppress(duckdb.Error, OSError):
                            timeline_views.save_index(store)

    def _update_timeline_bookmarks(self, identifier, index, case, row_ids, before):
        with self._timeline_lock:
            stores = [
                (key, store) for key, store in self._timelines.items() if key[0] == identifier
            ]
            if not stores:
                return
            # Read the committed state here so overlapping edits cannot refresh the cache out of order.
            bookmarks = case.bookmarks(row_ids)
            notes = {row_id: bookmarks.get(row_id) for row_id in row_ids}
            for key, store in stores:
                # A saved or live filter may have excluded the row at index time.
                stamps = timeline_views.file_stamps(store.host_files)
                unchanged = all(
                    str(case.path) == path
                    or stamps[i * 2 : i * 2 + 2] == store.host_stamps[i * 2 : i * 2 + 2]
                    for i, path in enumerate(store.host_files)
                )
                if before.get(key) == store.host_stamps and unchanged and not key[3]:
                    try:
                        for source, host in zip(store.sources, store.host_sources):
                            if host["analysis_index"] != index:
                                continue
                            offset = host["row_offset"]
                            length = host["source_rows"]
                            store.update_bookmarks(
                                source["path"],
                                {
                                    row - offset: note
                                    for row, note in notes.items()
                                    if row > offset and (length is None or row <= offset + length)
                                },
                            )
                        store.host_stamps = stamps
                        if store.host_cache is not None:
                            timeline_views.save_index(store)
                        continue
                    except duckdb.Error:
                        pass  # Rebuild an unavailable derived index on the next read.
                self._timelines.pop(key, None)
                store.close()

    def export_name(self, identifier: str, index: int, extension: str) -> str:
        """The file an export is saved as: the case and the analysis it holds, not ids."""
        try:
            data = self.library.read(identifier)
            entry = next((e for e in self._analyses(data) if e["index"] == int(index)), {})
            case_name = str(data.get("name") or "")
            label = str(entry.get("label") or "")
        except (ServiceError, ValueError, OSError, KeyError):
            case_name = label = ""

        def slug(text: str) -> str:
            return re.sub(r"[^\w.-]+", "-", text, flags=re.UNICODE).strip("-.")[:60]

        parts = [slug(case_name), slug(label)]
        stem = (
            "_".join(part for part in parts if part)
            or f"fireblade-{identifier[:8]}-analysis-{index}"
        )
        return f"{stem}.{extension}"

    @_case_operation
    def export(
        self,
        identifier: str,
        index: int,
        as_xlsx: bool = False,
        columns: list[int] | None = None,
        grouped: bool = False,
        annotations: bool = False,
        recorded_path: str | None = None,
        **view_fields,
    ) -> Path:
        """Write the rows to a temporary file and return its path: the desktop's own export.

        The view is the one the grid shows (search, filters, advanced expression, sorts with
        their types, groups, summaries, bookmarks only). The visible columns only are written,
        as the desktop does; ``grouped`` writes the counts per group instead of the rows;
        ``annotations`` is the bookmarks-and-notes export (bookmarked rows, notes in columns).
        """
        case = self._recorded_case(identifier, index, recorded_path)
        view = self._view_from(case, **view_fields)
        chosen = None
        if columns is not None:
            chosen = [int(column) for column in columns]
            if any(not 0 <= column < len(case.headers) for column in chosen):
                raise ServiceError("Export column outside the analysis.")
            if not chosen:
                raise ServiceError("Choose at least one visible column to export.")
        if annotations:
            view.bookmarks_only = True
        suffix = ".xlsx" if as_xlsx else ".csv"
        target = self._temporary_dir / f"fireblade-{uuid.uuid4().hex}{suffix}"
        try:
            with case.lock:
                if annotations:
                    case.export(str(target), view, include_annotations=True)
                else:
                    case.export(str(target), view, bool(grouped), columns=chosen)
            if not as_xlsx:
                _translate_csv_header(target, case)
            self._own_download(identifier, target)
            return target
        except BaseException:
            for unfinished in (target, target.with_name(target.name + ".part")):
                with suppress(OSError):
                    unfinished.unlink(missing_ok=True)
            raise

    @_case_operation
    def export_download(self, identifier, index, *, as_xlsx=False, **options):
        """Bind the exported bytes and their human-facing source name under one gate."""
        target = self.export(identifier, index, as_xlsx=as_xlsx, **options)
        name = self.export_name(identifier, index, "xlsx" if as_xlsx else "csv")
        return target, name


def _condition_payload(condition) -> dict:
    """A filter group (or a single filter) as the grid reads it: a small tree."""
    children = getattr(condition, "children", None)
    if children is None:
        return {
            "column": getattr(condition, "column", None),
            "operator": getattr(condition, "operator", "contains"),
            "value": getattr(condition, "value", ""),
        }
    return {
        "logic": getattr(condition, "logic", "and") or "and",
        "children": [_condition_payload(child) for child in children][:256],
    }


def _english(text):
    """A core message in the edition's own language, whatever the process says.

    `translate()` follows the *current* language: a process that switched to French
    (a test, a desktop module in the same interpreter) would hand French back to an
    English window. `english()` is the reference form, independent of that switch.
    """
    if not text:
        return ""
    try:
        from fireblade.core.i18n import english_text

        return english_text(str(text))
    except (ImportError, ValueError, AttributeError):
        try:
            from fireblade.core.i18n import translate

            return translate(str(text))
        except (ImportError, ValueError):
            return str(text)


def _english_progress(text) -> str:
    """A progress line, in English. "[3/40] Registre — Import sur disque …" names its family and then
    carries a message of its own: the two are read separately, the family name is left as it is."""
    text = str(text or "")
    if text.startswith("[") and " — " in text:
        head, _, rest = text.partition(" — ")
        return head + " — " + english.english_text(rest)
    return english.english_text(text)


def _english_disk_message(text: str) -> str:
    """A disk walk's progress, in English: the core words the ones that carry a path or a count
    in its source language, so they cannot be looked up whole."""
    text = english.english_text(text)
    text = text.replace("Extraction en lecture seule : ", "Read-only extraction: ")
    match = re.match(r"Découverte : (\d+) fichiers · (\d+) artefacts copiés · (.*)$", text, re.S)
    if match:
        return f"Discovery: {match[1]} files · {match[2]} artifacts copied · {match[3]}"
    return text


OUTPUT_NAMES = {
    "PECmd_Output": "Prefetch",
    "PECmd_Output_Timeline": "Prefetch timeline",
    "lines": "",  # the generic text reader's table: it says nothing the file name does not
}

GENERATED_NAMES = {
    "Alertes Hayabusa.csv": "Hayabusa alerts",
    "Contexte EVTX.csv": "EVTX context",
}

TIMELINE_HEADER = {
    "Date_UTC": "Date_UTC",
    "Analyse": "Analysis",
    "Source": "Source",
    "Ligne_source": "Source_row",
    "Date_source": "Source_date",
    "Champ_de_date": "Source_date_field",
    "Résumé_d’événement": "Event_summary",
    "Note": "Note",
    "Signet": "Bookmark",
    "Fuseau_UTC_supposé": "Assumed_UTC_zone",
    "SHA256_source_à_l_import": "Source_SHA256_at_import",
    "Fuseau_source_supposé": "Assumed_source_timezone",
}


def _rename_csv_header(path: Path, names: dict[str, str]) -> None:
    """The first row of an exported CSV with the generator's own column names in English; the rows
    below it, which carry evidence, are copied as they are."""
    import shutil

    temporary = path.with_name(path.name + ".part")
    with (
        path.open("r", encoding="utf-8-sig", newline="") as source,
        temporary.open("w", encoding="utf-8-sig", newline="") as target,
    ):
        header = next(csv.reader([source.readline()]), None)
        if header is not None:
            csv.writer(target).writerow([names.get(name, name) for name in header])
        shutil.copyfileobj(source, target)
    temporary.replace(path)


COVERAGE_HEADER = {
    "Date_du_contrôle": "Check_date",
    "Étape": "Stage",
    "Gravité": "Severity",
    "Chemin": "Path",
    "Mesures_JSON": "Measures_JSON",
}


def _translate_csv_header(path: Path, case) -> None:
    """Rewrite the first row of an exported CSV with English column names, in a stream."""
    import shutil

    temporary = path.with_name(path.name + ".part")
    with (
        path.open("r", encoding="utf-8-sig", newline="") as source,
        temporary.open("w", encoding="utf-8-sig", newline="") as target,
    ):
        header = next(csv.reader([source.readline()]), None)
        if header is not None:
            csv.writer(target).writerow(_labels_for_export(header, case))
        shutil.copyfileobj(source, target)
    temporary.replace(path)


def _labels_for_export(header, case) -> list[str]:
    """The exported header row: the table's own columns named as on screen, the rest as is."""
    labels = column_labels(case)
    own = list(case.headers)
    return [labels[own.index(name)] if name in own else name for name in header]


def _in_english(path) -> None:
    """The document a generator wrote, rewritten in English; one that is missing is skipped."""
    from fireblade.web import english

    try:
        english.rewrite(path)
    except FileNotFoundError:
        pass


def raw_name(case, name):
    """The stored name of a column the analyst named as it reads on screen."""
    headers = list(case.headers)
    if name in headers:
        return name
    labels = column_labels(case)
    return headers[labels.index(name)] if name in labels else name


def raw_expression(case, text):
    """An expression typed with the names on screen, written with the names the core stores.

    Column names are displayed in English where a reader generated them, so an analyst types
    ``lower(Method)`` for what is stored as ``Méthode``. Text between quotes is a value and is
    never touched; a name that already is the stored one is left alone.
    """
    headers, labels = list(case.headers), column_labels(case)
    renamed = {
        label: raw for label, raw in zip(labels, headers) if label != raw and label not in headers
    }
    if not renamed or not text:
        return text
    pieces = re.split(r"('(?:[^']|'')*')", text)
    for position in range(0, len(pieces), 2):
        segment = pieces[position]
        for label in sorted(renamed, key=len, reverse=True):
            escaped = re.escape(label)
            segment = re.sub(rf"\[{escaped}\]", lambda _m, raw=renamed[label]: f"[{raw}]", segment)
            segment = re.sub(
                rf"(?<![\w.\[]){escaped}(?![\w\]])", lambda _m, raw=renamed[label]: raw, segment
            )
        pieces[position] = segment
    return "".join(pieces)


def _raw_condition(case, node):
    """A filter tree whose expression leaves are written with the stored column names."""
    if isinstance(node, dict):
        node = dict(node)
        if node.get("operator") == "expression" and isinstance(node.get("value"), str):
            node["value"] = raw_expression(case, node["value"])
        if isinstance(node.get("children"), list):
            node["children"] = [_raw_condition(case, child) for child in node["children"]]
    return node


def _grid_columns(case):
    """Keep the names of a wide schema on the client across pages and projections."""
    if len(case.headers) <= 127:
        return META_COLUMNS + column_labels(case), None
    names = tuple(case.headers)
    translated = _written_by_fireblade(case.info)
    previous = getattr(case, "_grid_column_schema", None)
    if previous is None or previous[:2] != (names, translated):
        labels = META_COLUMNS + column_labels(case)
        encoded = json.dumps(labels, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        previous = case._grid_column_schema = (
            names,
            translated,
            labels,
            hashlib.sha256(encoded).hexdigest(),
        )
    return previous[2], previous[3]


def column_labels(case) -> list[str]:
    """Column names as the analyst reads them.

    The core writes the names of the columns a Kogarasu reader generates (the Linux log
    reader, for one) in the source language of the table, and the desktop translates them
    when it draws a header. The Host does the same on the way out. Two rules keep that honest:
    only the *display* changes, never the stored names, so a colour rule, a filter or a
    session keeps pointing at the same column by position; and a table that came straight
    from the analyst's own file (no reader recorded) is never touched: its headers are
    evidence, whatever language they are in.
    """
    headers = list(case.headers)
    if not _written_by_fireblade(getattr(case, "info", None) or {}):
        return headers
    return [_english(name) for name in headers]


def _written_by_fireblade(info: dict) -> bool:
    """A table a reader, the organisation of a collection or an alert file wrote — never the
    analyst's own file, whose headers are evidence."""
    raw = str(info.get("path") or "").replace("\\", "/")
    return bool(
        info.get("parser")
        or "/results/organisation-" in raw
        or raw.rpartition("/")[2] in GENERATED_NAMES
    )


def column_label(case, position: int) -> str:
    labels = column_labels(case)
    return labels[position] if 0 <= position < len(labels) else ""


def parse_filters(values) -> list[tuple[int, str, str]]:
    """`column:operator:value` triples, as the grid sends them."""
    filters = []
    for raw in values or ():
        parts = raw.split(":", 2)
        if len(parts) != 3:
            raise ServiceError("Expected filter format: column:operator:value")
        try:
            column = int(parts[0])
        except ValueError as exc:
            raise ServiceError("Invalid column index.") from exc
        filters.append((column, parts[1], parts[2]))
    return filters


def read_rows_csv(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        yield from csv.reader(stream)
