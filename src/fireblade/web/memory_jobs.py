"""Case-owned memory work executed by the pinned, separate worker."""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from fireblade.core import case_workspace
from fireblade.core.collection import atomic_json
from fireblade.core.layout import write_json
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.web import (
    memory_archives,
    memory_artifacts,
    memory_results,
    memory_statistics,
    offline,
)
from fireblade.web.memory_downloads import open_verified_output
from fireblade.web.memory_sources import MemorySources, _directory, _open_file
from fireblade.web.memory_symbols import MemorySymbolResolver, SymbolLookupError, windows_pdb_hint
from fireblade.web.service import ServiceError, _case_operation

WORKER = ("/opt/kogarasu/volweb-worker/bin/python", "-m", "kogarasu_volweb_worker")
WORKER_CATALOG = Path("/opt/kogarasu/volweb-worker/catalog")
RUN_ID = re.compile(r"[0-9a-f]{32}")
PLUGIN_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,159}")
ACTIVE = frozenset({"queued", "running", "publishing", "pausing", "cancelling"})
MAX_RECORD = 8 * 1024**2
MAX_WORKER_LOG = 4 * 1024**2
DEFAULT_ANALYSIS_TIMEOUT = 180
MAX_ANALYSIS_TIMEOUT = 3600


class MemoryConflict(ServiceError):
    """The operation conflicts with an already recorded request."""


class MemoryUnavailable(ServiceError):
    """The separately packaged memory worker is unavailable."""


class _Stopped(Exception):
    pass


class _NeedsSymbols(Exception):
    pass


class _PublicationInterrupted(Exception):
    pass


def _now():
    return datetime.now(UTC).isoformat()


def _job_id(case_id, run_id):
    return f"memory-{case_id}-{run_id}"


def _verify_directory(directory, *, create=False):
    if directory.resolve() != directory:
        raise ServiceError("Invalid memory directory.")
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    if directory.resolve() != directory or (directory.exists() and not directory.is_dir()):
        raise ServiceError("Invalid memory directory.")
    return directory


def _load_record(path):
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(path.name)
    if path.stat().st_size > MAX_RECORD:
        raise ServiceError("The memory run record exceeds its size limit.")
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or record.get("version") != 1:
        raise ServiceError("Invalid memory run record.")
    return record


def _sync_path(path, *, removed=False):
    if not removed:
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _save_record(path, record, *, durable=False):
    record["updated"] = _now()
    write_json(path, record, max_bytes=MAX_RECORD)
    if durable:
        _sync_path(path)


def _pending_work(path, record):
    pending = record["pending"]
    attempt = record["attempt"]
    position = record["progress"]["completed"]
    name = pending.get("work") if isinstance(pending, dict) else None
    if (
        type(attempt) is not int
        or attempt < 1
        or type(position) is not int
        or position < 0
        or not isinstance(name, str)
        or not re.fullmatch(r"worker-[a-z0-9_]+", name)
        or type(pending.get("unit")) is not int
        or pending["unit"] != position
    ):
        raise ServiceError("Invalid pending memory publication.")
    return _verify_directory(path.parent / f"attempt-{attempt}" / f"unit-{position}" / name)


def _discard_pending_work(path, record):
    # Cancellation is durable. Missing or untrusted staging can be left alone.
    with suppress(OSError, ValueError, ServiceError, KeyError, TypeError):
        work = _pending_work(path, record)
        with (
            _directory(work.parent) as parent,
            _open_file(work / "output" / "manifest.json") as manifest,
        ):
            data = manifest.read(MAX_RECORD + 1)
            expected = record["pending"].get("sha256")
            if len(data) <= MAX_RECORD and hashlib.sha256(data).hexdigest() == expected:
                shutil.rmtree(work.name, dir_fd=parent)


def _environment(work=None):
    env = {"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONUNBUFFERED": "1"}
    if work is not None:
        env.update(HOME=str(work), TMPDIR=str(work), XDG_CACHE_HOME=str(work / "cache"))
    return env


def _terminate(process):
    for signum, grace in ((signal.SIGTERM, 1.0), (signal.SIGKILL, 2.0)):
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signum)
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            continue
        if signum == signal.SIGTERM:
            # The worker may have exited before its children.
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        return


class MemoryRuns:
    def __init__(self, library, command=None):
        self.library = library
        self.command = tuple(WORKER if command is None else command)
        self._catalog_bundle = WORKER_CATALOG if command is None else None
        self._slot = threading.Semaphore(1)
        self._catalogs = {}
        self._catalog_lock = threading.Lock()
        self._symbol_resolver = MemorySymbolResolver()

    @property
    def available(self):
        return bool(
            self.command and os.access(self.command[0], os.X_OK) and Path(self.command[0]).is_file()
        )

    def _need_worker(self):
        if not self.available:
            raise MemoryUnavailable("The memory worker is not installed in this Host image.")

    def sources(self, case_id, destination=None):
        folder = self.library.library.folder(case_id)
        self.library.library.read(case_id)
        storage = self.library.import_storage
        if destination:
            storage.folder(case_id, destination, create=True)
        attached = storage.attached(folder)
        return MemorySources(
            folder, allowed_roots=(folder, *attached.values()), destinations=attached
        )

    def _catalog_payload(self, os_family):
        if self._catalog_bundle is not None:
            with suppress(FileNotFoundError):
                with _open_file(self._catalog_bundle / f"{os_family}.json") as stream:
                    return stream.read(MAX_RECORD + 1)
        return subprocess.run(
            [*self.command, "catalog", "--os", os_family],
            check=True,
            capture_output=True,
            timeout=30,
            env=_environment(),
        ).stdout

    def catalog(self, os_family):
        if os_family not in ("windows", "linux"):
            raise ValueError("Choose Windows or Linux for the memory image.")
        self._need_worker()
        with self._catalog_lock:
            if os_family not in self._catalogs:
                try:
                    payload = self._catalog_payload(os_family)
                    if len(payload) > MAX_RECORD:
                        raise ValueError("The memory plugin catalog exceeds its size limit.")
                    entries = json.loads(payload)
                    if not isinstance(entries, list) or not all(
                        isinstance(entry, dict)
                        and isinstance(entry.get("id"), str)
                        and PLUGIN_ID.fullmatch(entry["id"])
                        for entry in entries
                    ):
                        raise ValueError("Invalid memory plugin catalog.")
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    raise MemoryUnavailable(
                        "The installed memory worker could not load its catalog."
                    ) from exc
                self._catalogs[os_family] = entries
            return self._catalogs[os_family]

    def _run_directory(self, case_id, run_id, *, create=False):
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise FileNotFoundError("Memory run not found.")
        folder = self.library.library.folder(case_id)
        self.library.library.read(case_id)
        return _verify_directory(folder / "memory" / "runs" / run_id, create=create)

    def _record_path(self, case_id, run_id):
        return self._run_directory(case_id, run_id) / "run.json"

    def _read(self, path, *, recover=True):
        record = _load_record(path)
        # Reconciliation is lazy, so opening a Host with many cases needs no disk scan.
        job = self.library._jobs.get(_job_id(path.parents[3].name, record["id"]))
        if recover and record["status"] in ACTIVE and (not job or job.get("finished")):
            record.update(status="interrupted", error="Host stopped before this run finished.")
            if (record.get("symbol_resolution") or {}).get("status") == "resolving":
                record.pop("symbol_resolution")
            _save_record(path, record)
        return record

    @staticmethod
    def _public(record):
        private = {"version", "request", "request_id", "pending", "retirement", "plugin_categories"}
        request = record.get("request")
        options = request.get("options") if isinstance(request, dict) else None
        timeout = options.get("timeout") if isinstance(options, dict) else None
        if type(timeout) is not int or not 1 <= timeout <= MAX_ANALYSIS_TIMEOUT:
            timeout = DEFAULT_ANALYSIS_TIMEOUT
        return {key: value for key, value in record.items() if key not in private} | {
            "timeout": timeout,
            "files": [
                {key: value for key, value in entry.items() if key != "storage"}
                for entry in record["files"]
            ],
            "results": [
                {
                    key: value
                    for key, value in entry.items()
                    if key not in {"storage", "recorded_at"}
                }
                for entry in record["results"]
            ],
        }

    def get(self, case_id, run_id, *, resolve=True):
        path = self._record_path(case_id, run_id)
        with self.library._lock:
            record = self._read(path)
        if resolve:
            self._resolve_grid_links(case_id, {run_id: record})
        return record

    def _resolve_grid_links(self, case_id, records):
        has_grids = any(
            result["status"] in memory_results.GRID_STATUSES
            for record in records.values()
            for result in record["results"]
        )
        grid_index = memory_results.memory_grid_index(self.library, case_id) if has_grids else {}
        for run_id, record in records.items():
            record["results"] = memory_results.resolve_memory_results(
                self.library, case_id, run_id, None, record["results"], grid_index=grid_index
            )

    def _run_directories(self, case_id):
        folder = self.library.library.folder(case_id)
        root = _verify_directory(folder / "memory" / "runs")
        if root.is_dir():
            for directory in root.iterdir():
                if RUN_ID.fullmatch(directory.name) and not directory.is_symlink():
                    yield directory

    def _run_ids(self, case_id):
        return (directory.name for directory in self._run_directories(case_id))

    def listing(self, case_id, *, resolve=True):
        storage = self.sources(case_id)
        records = {}
        for run_id in self._run_ids(case_id):
            with suppress(FileNotFoundError):
                records[run_id] = self.get(case_id, run_id, resolve=False)
        if resolve:
            self._resolve_grid_links(case_id, records)
        runs = sorted(
            (self._public(record) for record in records.values()),
            key=lambda item: (item["created"], item["id"]),
            reverse=True,
        )
        return {
            "available": self.available,
            "sources": storage.list_sources(),
            "symbols": storage.list_symbols(),
            "runs": runs,
        }

    def statistics(self, case_id, source_id):
        folder = self.library.library.folder(case_id)
        self.library.library.read(case_id)
        MemorySources(folder).get_source(source_id)

        def receipts():
            for run_id in self._run_ids(case_id):
                with suppress(FileNotFoundError):
                    record = _load_record(self._record_path(case_id, run_id))
                    if record.get("id") == run_id:
                        yield record

        return memory_statistics.summarize(source_id, receipts())

    def explore_source_results(self, case_id, anchor, *, all_results=False):
        """Resolve published analyses on the anchor's captured bytes."""
        source_id = anchor["source_id"]
        source = anchor.get("source")
        digest = (
            source.get("sha256")
            if isinstance(source, dict) and source.get("id") == source_id
            else None
        )

        incomplete = False

        def same_capture_receipts():
            nonlocal incomplete
            yield anchor
            # A legacy run without a verified snapshot can still show its own results.
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                return
            for directory in self._run_directories(case_id):
                if directory.name == anchor["id"]:
                    continue
                try:
                    run = _load_record(_verify_directory(directory) / "run.json")
                except FileNotFoundError:
                    continue  # The new run may still be writing its first receipt.
                except (OSError, ServiceError, ValueError):
                    incomplete = True
                    continue
                source = run.get("source")
                if run.get("id") != directory.name:
                    incomplete = True
                elif (
                    isinstance(source, dict)
                    and run.get("source_id") == source_id == source.get("id")
                    and source.get("sha256") == digest
                ):
                    yield run

        latest = {}
        published = []
        for run in same_capture_receipts():
            if run.get("removed_at") or (not all_results and run.get("operation") == "extract"):
                continue
            results = run.get("results")
            created = run.get("created")
            if not isinstance(results, list) or not isinstance(created, str):
                incomplete = True
                continue
            request = run.get("request")
            plugins = request.get("plugins") if isinstance(request, dict) else None
            if not isinstance(plugins, list):
                plugins = run.get("plugins", [])
            general = {
                plugin["id"]
                for plugin in (plugins if isinstance(plugins, list) else [])
                if isinstance(plugin, dict)
                and isinstance(plugin.get("id"), str)
                and not plugin.get("parameters")
            }
            for position, entry in enumerate(results):
                if not isinstance(entry, dict) or not isinstance(entry.get("plugin_id"), str):
                    incomplete = True
                    continue
                plugin, status = entry["plugin_id"], entry.get("status")
                if (
                    status not in ("complete", "empty")
                    or entry.get("removed_at")
                    or (status == "complete" and not entry.get("storage"))
                    or (
                        not all_results
                        and (
                            entry.get("operation") == "extract"
                            or not memory_artifacts.explore_category(plugin)
                        )
                    )
                ):
                    continue
                attempt = entry.get("attempt")
                if type(attempt) is not int or attempt < 1:
                    incomplete = True
                    continue
                try:
                    recorded_at = memory_statistics._recorded_at(run, entry, position)
                except (AttributeError, KeyError, TypeError):
                    incomplete = True
                    continue
                if all_results:
                    published.append(((created, run["id"], attempt, position), run["id"], entry))
                    continue
                key = (plugin in general, recorded_at, created, attempt, position, run["id"])
                if plugin not in latest or key > latest[plugin][0]:
                    latest[plugin] = key, run["id"], entry

        ordered = sorted(
            published if all_results else latest.values(), key=lambda item: item[0], reverse=True
        )
        records = {}
        for _, run_id, entry in ordered:
            records.setdefault(run_id, {"results": []})["results"].append(entry)
        self._resolve_grid_links(case_id, records)
        resolved = {run_id: iter(record["results"]) for run_id, record in records.items()}
        return [(run_id, next(resolved[run_id])) for _, run_id, _ in ordered], incomplete

    def _check_request(self, case_id, request):
        storage = self.sources(case_id)
        source = storage.get_source(request["source_id"])
        if memory_archives.looks_like_archive(storage, source["id"]):
            raise ValueError(
                "Select and extract a memory image from this archive before running an analysis."
            )
        available = [item for item in self.catalog(source["os"]) if item.get("available", True)]
        if request["operation"] == "extract":
            names = {item["id"] for item in available if item.get("extraction")}
        else:
            names = {item["id"] for item in available if item.get("analysis_available", True)}
        plugins = request["plugins"]
        if request.get("include_timeline") and request["operation"] != "plugins":
            raise ValueError("Include Timeline is available for an artifact plug-in run.")
        if any(plugin["id"] not in names for plugin in plugins):
            raise ValueError("Select plug-ins available for this memory image.")
        if request["operation"] == "plugins" and not plugins:
            raise ValueError("Select at least one memory plug-in.")
        if len({plugin["id"] for plugin in plugins}) != len(plugins):
            raise ValueError("Each plug-in can appear only once.")
        if request["operation"] == "extract" and len(plugins) != 1:
            raise ValueError("Select one supported extraction plug-in.")
        timeout = request["options"].get("timeout", DEFAULT_ANALYSIS_TIMEOUT)
        if type(timeout) is not int or not 1 <= timeout <= MAX_ANALYSIS_TIMEOUT:
            raise ValueError("Choose a timeout between 1 and 3600 seconds.")
        categories = {item["id"]: item["category"] for item in available if "category" in item}
        return source, categories

    def _existing_request(self, path, request):
        if not path.exists():
            return None
        old = self._read(path)
        if old["request"] != request:
            raise MemoryConflict("That request ID already belongs to a different memory run.")
        return self._public(old)

    def start(self, case_id, request_id, request):
        run_id = (
            hashlib.sha256(request_id.encode()).hexdigest()[:32] if request_id else uuid.uuid4().hex
        )
        with self.library.case_activity(case_id):
            path = self._record_path(case_id, run_id)
            with self.library._lock:
                if existing := self._existing_request(path, request):
                    return existing
            self._need_worker()
            source, categories = self._check_request(case_id, request)
            with self.library._lock:
                if existing := self._existing_request(path, request):
                    return existing
                self._run_directory(case_id, run_id, create=True)
                record = {
                    "version": 1,
                    "id": run_id,
                    "source_id": source["id"],
                    "source": source,
                    "request": request,
                    "operation": request["operation"],
                    "plugins": request["plugins"],
                    "plugin_categories": categories,
                    "status": "queued",
                    "attempt": 1,
                    "created": _now(),
                    "results": [],
                    "files": [],
                    "events": [],
                    "error": None,
                    "progress": {
                        "completed": 0,
                        "total": len(self._units(request)),
                        "plugin": None,
                    },
                    "symbols": self.sources(case_id).list_symbols(),
                }
                if request.get("include_timeline"):
                    record["include_timeline"] = True
                _save_record(path, record)
                self._launch(case_id, path, record)
                return self._public(record)

    @staticmethod
    def _units(request):
        operation, plugins = request["operation"], request["plugins"]
        if operation != "plugins":
            return [(operation, plugins, plugins[0]["id"] if plugins else operation)]
        units = [(operation, [plugin], plugin["id"]) for plugin in plugins]
        if request.get("include_timeline"):
            units.append(("timeline", [], "timeline"))
        return units

    def _launch(self, case_id, path, record):
        job_id = _job_id(case_id, record["id"])
        cancel = threading.Event()
        job = {
            "id": job_id,
            "identifier": case_id,
            "kind": "memory",
            "status": "running",
            "message": "Memory analysis queued.",
            "started": _now(),
            "finished": None,
            "cancel": cancel,
        }
        self.library._jobs[job_id] = job
        try:
            self.library._launch_worker(
                job,
                lambda: self._run(case_id, path, job),
                job_id,
            )
        except BaseException:
            record.update(status="interrupted", error="The worker could not be started.")
            _save_record(path, record)
            raise

    def _has_portable_publication(self, case_id, record):
        folder = self.library.library.folder(case_id)
        attempt = record["attempt"]
        name = f"memory-{record['id']}-{attempt}"
        for registered in self.library.library.read(case_id)["collections"]:
            collection = folder / registered["path"]
            if (
                registered.get("name") != name
                or collection.parent != folder / "collections"
                or not re.fullmatch(r"[0-9]{4,}", collection.name)
            ):
                continue
            with suppress(FileNotFoundError):
                if (collection / "collection.json").stat().st_size > MAX_RECORD:
                    raise ServiceError("The memory collection receipt exceeds its size limit.")
                _, report = memory_results.owned_receipt(folder, record, collection, attempt)
                if report["memory"].get("source") == record["source"]:
                    return True
        return False

    def control(self, case_id, run_id, action):
        path = self._record_path(case_id, run_id)
        with self.library.case_activity(case_id):
            cleanup = False
            with self.library._lock:
                record = self._read(path)
                job = self.library._jobs.get(_job_id(case_id, run_id))
                status = record["status"]
                if action == "resume" and status in {"paused", "interrupted", "needs_symbols"}:
                    self._need_worker()
                    restart_interrupted = status == "interrupted" and not (
                        record.get("pending") or record.get("retry_pending")
                    )
                    # A restored collection already owns this attempt under its portable name.
                    resume_transported = (
                        status == "paused"
                        and not record.get("pending")
                        and self._has_portable_publication(case_id, record)
                    )
                    if restart_interrupted or resume_transported:
                        record["attempt"] += 1
                    elif status == "needs_symbols":
                        record["attempt"] += 1
                        record["symbols"] = self.sources(case_id).list_symbols()
                        record.pop("symbol_resolution", None)
                    record.update(status="queued", error=None)
                    _save_record(path, record)
                    self._launch(case_id, path, record)
                elif action == "pause" and status in {"queued", "running", "publishing"}:
                    record["status"] = "pausing"
                    _save_record(path, record)
                elif action == "cancel" and status in {
                    *ACTIVE,
                    "paused",
                    "interrupted",
                    "needs_symbols",
                }:
                    if job and job.get("committing"):
                        raise MemoryConflict("The current memory result is being published.")
                    if status in ACTIVE and job and not job.get("finished"):
                        record["status"] = "cancelling"
                        job["cancel"].set()
                    else:
                        record["status"] = "cancelled"
                        cleanup = (
                            status == "interrupted"
                            and bool(record.get("pending"))
                            and (not job or bool(job.get("finished")))
                        )
                    _save_record(path, record, durable=cleanup)
                else:
                    raise MemoryConflict(f"Cannot {action} a memory run in state {status}.")
            if cleanup:
                _discard_pending_work(path, record)
            return self._public(record)

    def _checkpoint(self, path, cancel, **update):
        with self.library._lock:
            record = self._read(path, recover=False)
            if cancel.is_set():
                raise _Stopped
            if record["status"] == "pausing":
                record["status"] = "paused"
                _save_record(path, record)
            elif update:
                record.update(update)
                _save_record(path, record)
            return record

    def _run(self, case_id, path, job):
        cancel = job["cancel"]
        try:
            while not self._slot.acquire(timeout=0.1):
                if self._checkpoint(path, cancel)["status"] == "paused":
                    return
            try:
                self._run_selected(case_id, path, cancel, job)
            finally:
                self._slot.release()
        except _Stopped:
            self._terminal(path, "interrupted" if self.library._closing else "cancelled")
        except _NeedsSymbols as exc:
            self._terminal(path, "needs_symbols", str(exc))
        except _PublicationInterrupted as exc:
            self._terminal(path, "interrupted", str(exc))
        except Exception as exc:
            self._terminal(path, "failed", (str(exc) or type(exc).__name__)[:500])
        finally:
            with self.library._lock:
                try:
                    record = self._read(path, recover=False)
                    job.update(
                        status=record["status"], error=record["error"], result=self._public(record)
                    )
                finally:
                    job.update(
                        finished=_now(), finished_monotonic=time.monotonic(), committing=False
                    )

    def _terminal(self, path, status, error=None):
        with self.library._lock:
            record = self._read(path, recover=False)
            if record["status"] == "cancelling" and status in {
                "complete",
                "failed",
                "needs_symbols",
            }:
                status, error = "cancelled", None
            record.update(status=status, error=error)
            if (record.get("symbol_resolution") or {}).get("status") == "resolving":
                record.pop("symbol_resolution")
            _save_record(path, record)

    def _run_selected(self, case_id, path, cancel, job):
        record = self._checkpoint(path, cancel, status="running")
        if record["status"] == "paused":
            return
        storage = self.sources(case_id)
        request = record["request"]
        units = self._units(request)
        verified_source = None
        for position in range(record["progress"]["completed"], len(units)):
            operation, plugins, label = units[position]
            progress = {"completed": position, "total": len(units), "plugin": label}
            record = self._checkpoint(path, cancel, progress=progress)
            if record["status"] == "paused":
                return
            with self.library._lock:
                job.update(message=f"Analysing memory: {label}", progress=progress)
            report, work, verified_source = self._execute_unit(
                case_id,
                path,
                record,
                storage,
                operation,
                plugins,
                label,
                cancel,
                job,
                verified_source,
            )
            with self.library._lock:
                current = self._read(path, recover=False)
                recorded_at = _now()
                current["results"].extend(
                    {**entry, "recorded_at": recorded_at} for entry in report["results"]
                )
                current["files"].extend(report["files"])
                current["progress"]["completed"] = position + 1
                current.pop("pending", None)
                current.pop("retry_pending", None)
                if current["status"] == "publishing":
                    current["status"] = "running"
                events = current["events"]
                events.append(
                    {
                        "sequence": len(events) + 1,
                        "plugin_id": label,
                        "time": recorded_at,
                        "status": report["results"][0]["status"]
                        if report["results"]
                        else "complete",
                        **(
                            {"error": report["results"][0]["error"]}
                            if report["results"] and report["results"][0]["status"] == "partial"
                            else {}
                        ),
                    }
                )
                _save_record(path, current)
                job.update(committing=False, status="running")
            if work:
                shutil.rmtree(work, ignore_errors=True)
        if cancel.is_set():
            raise _Stopped
        record = self._read(path, recover=False)
        failed = record["results"] and all(
            item["status"] in {"error", "timeout"} for item in record["results"]
        )
        if failed:
            self._terminal(
                path, "failed", record["results"][0].get("error") or "No plug-in completed."
            )
        else:
            self._terminal(path, "complete")

    def _execute_unit(
        self, case_id, path, record, storage, operation, plugins, label, cancel, job, source
    ):
        def check_cancel():
            if cancel.is_set():
                raise _Stopped

        def verify_source(previous):
            return storage.analysis_source(record["source"], previous=previous, check=check_cancel)

        index = record["progress"]["completed"]
        attempt = record["attempt"]
        pending = record.get("pending")
        if pending:
            work = _pending_work(path, record)
        else:
            unit = _verify_directory(
                path.parent / f"attempt-{attempt}" / f"unit-{index}", create=True
            )
            work = Path(tempfile.mkdtemp(prefix="worker-", dir=unit))
        output = work / "output"
        manifest_path = output / "manifest.json"
        try:
            with self.library.case_activity(case_id):
                if pending:
                    manifest = _load_record(manifest_path)
                    if hashlib.sha256(manifest_path.read_bytes()).hexdigest() != pending["sha256"]:
                        raise ValueError("The pending memory manifest changed before publication.")
                else:
                    source = verify_source(source)
                    manifest = self._prepare_unit(
                        work, output, record, source, storage, operation, plugins, cancel
                    )
                    verify_source(source)
                    if self._needs_symbols(manifest):
                        if (record.get("symbol_resolution") or {}).get("status") in {
                            "resolved",
                            "manual",
                        }:
                            raise _NeedsSymbols(
                                "The worker still needs exact kernel symbols. Import them and resume."
                            )
                        record = self._resolve_symbols(
                            path,
                            work,
                            record,
                            storage,
                            source,
                            cancel,
                            job,
                            check_source=lambda: verify_source(source),
                        )
                        verify_source(source)
                        previous = work
                        work = Path(tempfile.mkdtemp(prefix="worker-", dir=unit))
                        output = work / "output"
                        manifest_path = output / "manifest.json"
                        shutil.rmtree(previous, ignore_errors=True)
                        manifest = self._prepare_unit(
                            work, output, record, source, storage, operation, plugins, cancel
                        )
                        verify_source(source)
                        if self._needs_symbols(manifest):
                            raise _NeedsSymbols(
                                "The downloaded symbols did not satisfy the worker. Import exact kernel symbols and resume."
                            )
                if operation in {"plugins", "extract"} and [
                    item.get("plugin_id") for item in manifest.get("results", [])
                ] != [plugin["id"] for plugin in plugins]:
                    raise ValueError("The worker returned output for an unexpected memory plug-in.")
                with self.library._lock:
                    if cancel.is_set():
                        raise _Stopped
                    # Checkpoint before publishing. Retrying this exact attempt uses the
                    # same immutable manifest and the publication's deterministic key.
                    persisted = self._read(path, recover=False)
                    persisted["pending"] = {
                        "unit": index,
                        "work": work.name,
                        "sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
                    }
                    if persisted["status"] != "pausing":
                        persisted["status"] = "publishing"
                    _save_record(path, persisted)
                    job.update(committing=True, status="publishing")
                try:
                    report = memory_results.publish_memory_results(
                        self.library,
                        case_id,
                        record["id"],
                        attempt,
                        record["source"],
                        output,
                        manifest,
                    )
                except (OSError, ValueError, ServiceError) as exc:
                    disk_full = any(
                        isinstance(error, OSError) and error.errno == errno.ENOSPC
                        for error in (exc, exc.__cause__)
                    )
                    if disk_full:
                        raise _PublicationInterrupted(
                            "The case ran out of space while publishing. Free space and resume the run."
                        ) from exc
                    raise
        except TimeoutError:
            report = {
                "results": [
                    {
                        "plugin_id": label,
                        "title": label,
                        "status": "timeout",
                        "error": "The plug-in exceeded its time limit.",
                        "row_count": 0,
                    }
                ],
                "files": [],
            }
        except (OSError, ValueError, ServiceError) as exc:
            report = {
                "results": [
                    {
                        "plugin_id": label,
                        "title": label,
                        "status": "error",
                        "error": str(exc)[:500],
                        "row_count": 0,
                    }
                ],
                "files": [],
            }
        except (_Stopped, _NeedsSymbols):
            if not pending:
                shutil.rmtree(work, ignore_errors=True)
            raise
        for entry in report["results"] + report["files"]:
            entry["attempt"] = attempt
        for result in report["results"]:
            result["operation"] = operation
        for index, item in enumerate(report["files"]):
            item["id"] = f"{attempt}-{record['progress']['completed']}-{index}"
        return report, work, source

    @staticmethod
    def _needs_symbols(manifest):
        return any(
            isinstance(entry, dict) and entry.get("requires_symbols") is True
            for entry in manifest.get("results", ())
        )

    def _resolve_symbols(self, path, work, record, storage, source, cancel, job, *, check_source):
        family = record["source"]["os"]
        source_path, source_identity = source
        hint = None

        def check_cancel():
            if cancel.is_set():
                raise _Stopped

        def resolve_with(scratch):
            nonlocal hint
            probe, _ = self._aux_worker(
                scratch,
                "probe",
                {
                    "version": 1,
                    "source_path": str(source_path),
                    "source_identity": source_identity,
                    "os": family,
                    "options": {"timeout": 180},
                },
                cancel,
            )
            check_source()
            if (
                family == "linux"
                and probe.get("os") == family
                and probe.get("status") == "ambiguous"
            ):
                return self._symbol_resolver.resolve_ambiguous_linux(
                    probe, storage, check=check_cancel
                )
            if probe.get("status") != "identified" or probe.get("os") != family:
                raise SymbolLookupError(
                    "The worker could not identify one exact kernel. Verify the capture and its "
                    "selected operating system or import known matching symbols."
                )
            hint = windows_pdb_hint(probe)

            def convert_pdb(pdb, hint):
                result, output = self._aux_worker(
                    scratch,
                    "convert-pdb",
                    {
                        "version": 1,
                        "source_path": str(pdb),
                        "hint": hint,
                        "options": {"timeout": 180},
                    },
                    cancel,
                )
                name = result.get("file")
                if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+\.json", name):
                    raise SymbolLookupError("The Windows PDB converter did not return an ISF.")
                target = output / name
                with target.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != result.get("sha256"):
                        raise SymbolLookupError("The converted Windows ISF has changed.")
                return target

            return self._symbol_resolver.resolve(
                probe.get("hints"), storage, scratch, convert_pdb=convert_pdb, check=check_cancel
            )

        try:
            if offline.enabled():
                raise SymbolLookupError(
                    "This Host is offline. Import the exact kernel symbols and resume."
                )
            with self.library._lock:
                job["message"] = "Resolving the exact kernel symbols…"
                current = self._read(path, recover=False)
                current["symbol_resolution"] = {"status": "resolving"}
                _save_record(path, current)
            with tempfile.TemporaryDirectory(prefix="symbol-resolution-", dir=work) as directory:
                symbol = resolve_with(Path(directory))
        except (OSError, ValueError, TimeoutError, ServiceError) as exc:
            check_source()
            with self.library._lock:
                current = self._read(path, recover=False)
                current["symbol_resolution"] = {"status": "manual", "message": str(exc)[:500]}
                if hint is not None:
                    current["symbol_resolution"]["hint"] = hint
                _save_record(path, current)
            raise _NeedsSymbols(
                str(exc)[:500] or "Import exact kernel symbols and resume."
            ) from exc
        check_source()
        with self.library._lock:
            current = self._read(path, recover=False)
            current["symbols"] = storage.list_symbols()
            current["symbol_resolution"] = {
                "status": "resolved",
                "id": symbol["id"],
                "name": symbol["name"],
                "sha256": symbol["sha256"],
            }
            _save_record(path, current)
            return current

    def _aux_worker(self, scratch, verb, request, cancel):
        work = scratch / verb
        output = work / "output"
        output.mkdir(parents=True)
        (work / "cache").mkdir()
        return self._worker(work, output, request, cancel, verb=verb), output

    def _prepare_unit(self, work, output, record, source, storage, operation, plugins, cancel):
        source_path, source_identity = source
        output.mkdir()
        (work / "cache").mkdir()
        symbol_root = work / "symbols"
        family = record["source"]["os"]
        (symbol_root / family).mkdir(parents=True)
        resolution = record.get("symbol_resolution") or {}
        preferred_id = resolution.get("id") if resolution.get("status") == "resolved" else None
        preferred = {}
        for symbol in record.get("symbols", []):
            if symbol["os"] != family:
                continue
            candidate = storage.symbol_path(symbol["id"])
            target = symbol_root / family / candidate.name
            shutil.copyfile(candidate, target)
            if symbol["id"] == preferred_id:
                preferred["preferred_symbol"] = str(target)
        request = record["request"]
        return self._worker(
            work,
            output,
            {
                "version": 1,
                "source_path": str(source_path),
                "source_identity": source_identity,
                "os": family,
                "plugins": plugins,
                "symbol_paths": [str(symbol_root)],
                "operation": operation,
                "options": request["options"],
            }
            | preferred,
            cancel,
        )

    def _worker(self, work, output, request, cancel, *, verb="run"):
        if cancel.is_set():
            raise _Stopped
        request_path = work / "request.json"
        write_json(request_path, request, max_bytes=MAX_RECORD)
        log_path = work / "worker.log"
        deadline = time.monotonic() + request["options"].get("timeout", DEFAULT_ANALYSIS_TIMEOUT)
        try:
            with log_path.open("wb") as log:
                if cancel.is_set():
                    raise _Stopped
                process = subprocess.Popen(
                    [*self.command, verb, "--request", str(request_path), "--output", str(output)],
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=_environment(work),
                    cwd=work,
                    start_new_session=True,
                )
                try:
                    while process.poll() is None:
                        if cancel.wait(0.05):
                            raise _Stopped
                        if time.monotonic() >= deadline:
                            raise TimeoutError
                        if log_path.stat().st_size > MAX_WORKER_LOG:
                            raise ServiceError("The memory worker exceeded its log limit.")
                finally:
                    _terminate(process)
        finally:
            # The request carries case paths and potentially rule text.
            request_path.unlink(missing_ok=True)
        if process.returncode:
            with log_path.open("rb") as log:
                log.seek(max(0, log_path.stat().st_size - 1000))
                detail = log.read(1000).decode("utf-8", errors="replace").strip()
            raise ServiceError(detail or f"Memory worker exited with status {process.returncode}.")
        return _load_record(output / "manifest.json")

    def remove_file(self, case_id, run_id, file_id):
        return _remove_file(self.library, case_id, self, run_id, file_id)

    def clear_scan(self, case_id, run_id):
        return _clear_scan(self.library, case_id, self, run_id)

    def remove_symbol(self, case_id, symbol_id):
        return _remove_symbol(self.library, case_id, self, symbol_id)

    def remove_source(self, case_id, source_id):
        return _remove_source(self.library, case_id, self, source_id)

    def recover_removals(self, case_id):
        for run_id in self._run_ids(case_id):
            try:
                record = self.get(case_id, run_id, resolve=False)
            except FileNotFoundError:
                continue  # The run directory can exist before its first receipt.
            if pending := record.get("retirement"):
                if pending.get("kind") == "yara":
                    self.clear_scan(case_id, run_id)
                else:
                    self.remove_file(case_id, run_id, pending["file_id"])

    def committed_pending_publications(self, case_id):
        """Find durable memory receipts whose last unit is still pending."""
        folder = self.library.library.folder(case_id)
        for run_id in self._run_ids(case_id):
            path = self._record_path(case_id, run_id)
            with suppress(FileNotFoundError):
                run = _load_record(path)
                attempt = run.get("attempt")
                pending = run.get("pending")
                if (
                    run.get("id") != run_id
                    or type(attempt) is not int
                    or attempt < 1
                    or not isinstance(pending, dict)
                    or type(pending.get("unit")) is not int
                    or pending["unit"] != (run.get("progress") or {}).get("completed")
                ):
                    continue
                collection = folder / "collections" / f"memory-{run_id}-{attempt}"
                report_path = collection / "collection.json"
                if report_path.stat().st_size > MAX_RECORD:
                    raise ServiceError("The memory collection receipt exceeds its size limit.")
                _, report = memory_results.owned_receipt(folder, run, collection, attempt)
                if (
                    report.get("format") != "fireblade-collection"
                    or report.get("version") != 1
                    or report.get("status") != "complete"
                    or report["memory"].get("source") != run.get("source")
                ):
                    raise ServiceError("Invalid committed memory collection receipt.")
                for item in report["memory_results"] + report["memory_files"]:
                    if item.get("storage"):
                        output = self._output_location(case_id, run_id, item)
                        if output.parent not in {collection / "results", collection / "files"}:
                            raise ServiceError("The memory output is outside its publication.")
                        with open_verified_output(self, case_id, run_id, item):
                            pass
                expected = {
                    item["plugin_id"]
                    for item in report["memory_results"]
                    if item["status"] in memory_results.GRID_STATUSES
                }
                documents = []
                for document in report["documents"]:
                    grid = Path(document["path"])
                    info = document["source"]
                    lineage = info.get("memory")
                    plugin = lineage.get("plugin_id") if isinstance(lineage, dict) else None
                    if (
                        grid.parent != collection / "analyses"
                        or grid.suffix != ".timeline"
                        or grid.resolve() != grid
                        or not grid.is_file()
                        or not isinstance(plugin, str)
                        or plugin not in expected
                        or lineage != {**report["memory"], "plugin_id": plugin}
                    ):
                        raise ServiceError(
                            "The native grid does not belong to its memory publication."
                        )
                    expected.remove(plugin)
                    documents.append(
                        AnalysisSnapshot(
                            str(grid),
                            info,
                            View.from_json(json.dumps(document["view"])),
                            base64.b64decode(document["header"], validate=True),
                        )
                    )
                if not expected:
                    yield collection, report, documents

    def _output_location(self, case_id, run_id, entry):
        root = self._run_directory(case_id, run_id).parents[2]
        relative = entry.get("storage")
        if not isinstance(relative, str):
            raise FileNotFoundError("The requested output is unavailable.")
        path = root / relative
        if not path.is_relative_to(root / "collections") or path.resolve() != path:
            raise FileNotFoundError("The requested output is unavailable.")
        return path

    def output_path(self, case_id, run_id, entry):
        path = self._output_location(case_id, run_id, entry)
        if not path.is_file():
            raise FileNotFoundError("The requested output is unavailable.")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry.get("sha256"):
                raise ValueError("The memory output has changed since analysis.")
        return path


@_case_operation
def _remove_file(library, identifier, runs, run_id, file_id):
    library._require_live_case(identifier)
    path = runs._record_path(identifier, run_id)
    record = runs._read(path)
    entry = next((item for item in record["files"] if item.get("id") == file_id), None)
    if entry is None:
        raise FileNotFoundError(file_id)
    if entry.get("removed_at"):
        return
    library._require_idle_case(identifier)
    if record["status"] not in {"complete", "failed", "cancelled"} or record.get("pending"):
        raise MemoryConflict("Finish the memory run before removing this extraction.")
    retirement = record.get("retirement")
    if retirement and retirement.get("file_id") != file_id:
        raise MemoryConflict("Complete the pending memory removal first.")
    target = runs._output_location(identifier, run_id, entry)
    report_path, receipt, published = memory_results.extraction_receipt(
        library.library.folder(identifier), record, entry, target
    )
    if target.exists() or not retirement:
        runs.output_path(identifier, run_id, entry)
    if not retirement:
        retirement = {"file_id": file_id, "time": _now()}
        record["retirement"] = retirement
        _save_record(path, record, durable=True)
    target.unlink(missing_ok=True)
    _sync_path(target, removed=True)
    for item in (entry, published):
        item["removed_at"] = retirement["time"]
        item.pop("storage", None)
    atomic_json(report_path, receipt)
    _sync_path(report_path)
    record.pop("retirement")
    _save_record(path, record, durable=True)


@_case_operation
def _clear_scan(library, identifier, runs, run_id):
    library._require_live_case(identifier)
    path = runs._record_path(identifier, run_id)
    record = runs._read(path)
    if record["operation"] != "yara":
        raise MemoryConflict("Choose a YARA scan to clear its results.")
    if record.get("removed_at"):
        return
    library._require_idle_case(identifier)
    if record["status"] not in {"complete", "failed", "cancelled"} or record.get("pending"):
        raise MemoryConflict("Finish the YARA scan before clearing its results.")
    retirement = record.get("retirement")
    if retirement and retirement.get("kind") != "yara":
        raise MemoryConflict("Complete the pending memory removal first.")

    outputs = [entry for entry in record["results"] if entry.get("storage")]
    if len(outputs) > 1 or record["files"]:
        raise ValueError("A YARA scan must have at most one result grid and no extractions.")
    if not outputs:
        record["removed_at"] = _now()
        _save_record(path, record)
        return

    [entry] = outputs
    folder = library.library.folder(identifier)
    target = runs._output_location(identifier, run_id, entry)
    collection = target.parent.parent
    if target.parent != collection / "results" or target.suffix != ".csv":
        raise ValueError("Invalid published YARA scan output path.")
    report_path, receipt = memory_results.owned_receipt(
        folder, record, collection, entry["attempt"]
    )
    if len(receipt["memory_results"]) != 1 or receipt["memory_files"]:
        raise ValueError("This collection contains material outside the YARA scan.")
    [published] = receipt["memory_results"]
    if (
        published["plugin_id"] != entry["plugin_id"]
        or published["sha256"] != entry["sha256"]
        or (published.get("storage") != entry["storage"] and not published.get("removed_at"))
    ):
        raise ValueError("The YARA scan does not match the published receipt.")
    if target.exists() or not retirement:
        runs.output_path(identifier, run_id, entry)
    if not retirement:
        [document] = receipt["documents"]
        info = document.get("source", {}).get("memory", {})
        if info.get("run_id") != run_id or info.get("plugin_id") != entry["plugin_id"]:
            raise ValueError("The native grid does not belong to this YARA scan.")
        grid = Path(document["path"])
        if not grid.is_relative_to(folder):
            raise ValueError("The native grid is outside this case.")
        retirement = {"kind": "yara", "time": _now(), "grid": grid.relative_to(folder).as_posix()}
    grid = folder / retirement["grid"]
    local_grid = collection / "analyses" / target.with_suffix(".timeline").name
    restored_grid = grid.parent == folder / "analyses" and re.fullmatch(r"\d+\.timeline", grid.name)
    if (grid != local_grid and not restored_grid) or grid.resolve() != grid:
        raise ValueError("Invalid native YARA scan grid path.")
    record["retirement"] = retirement
    _save_record(path, record, durable=True)
    _unlink_scan_grid(library, identifier, grid)
    target.unlink(missing_ok=True)
    _sync_path(target, removed=True)
    for item in (entry, published):
        item["removed_at"] = retirement["time"]
        item.pop("storage", None)
    receipt.update(documents=[], files=[])
    atomic_json(report_path, receipt)
    library._restore_committed_collection_session(collection, receipt)
    _sync_path(report_path)
    record["removed_at"] = retirement["time"]
    record.pop("retirement")
    _save_record(path, record, durable=True)


def _unlink_scan_grid(library, identifier, grid):
    data = library.library.read(identifier)
    snapshots, active, closed = library._session_snapshots(identifier, with_closed=True)
    kept = [item for item in snapshots if Path(item.path) != grid]
    kept_closed = [item for item in closed if Path(item.path) != grid]
    library.close_case(identifier)
    if kept != snapshots or kept_closed != closed:
        before_active = sum(Path(item.path) != grid for item in snapshots[:active])
        saved = library.library.save(
            identifier,
            kept,
            min(before_active, len(kept) - 1),
            data["collections"],
            data["active_collection"],
            data["revision"],
            closed=kept_closed,
        )
        if saved["session"]:
            _sync_path(library.library.session_path(saved))
        _sync_path(library.library.folder(identifier) / "case.json")
    grid.unlink(missing_ok=True)
    _sync_path(grid, removed=True)


@_case_operation
def _remove_symbol(library, identifier, runs, symbol_id):
    library._require_live_case(identifier)
    for record in runs.listing(identifier, resolve=False)["runs"]:
        if record["status"] in {"paused", "interrupted"} and any(
            symbol["id"] == symbol_id and symbol["os"] == record["source"]["os"]
            for symbol in record.get("symbols", ())
        ):
            raise MemoryConflict("This symbol is needed to resume a memory run in the case.")
    library._require_idle_case(identifier)
    runs.sources(identifier).remove_symbol(symbol_id)


@_case_operation
def _remove_source(library, identifier, runs, source_id):
    library._require_live_case(identifier)
    library._require_idle_case(identifier)
    listing = runs.listing(identifier, resolve=False)
    if any(item.get("archive", {}).get("id") == source_id for item in listing["sources"]):
        raise MemoryConflict("This memory archive still has an acquired member in the case.")
    if any(
        run["source_id"] == source_id or run["source"].get("archive", {}).get("id") == source_id
        for run in listing["runs"]
    ):
        raise MemoryConflict("This memory source is linked to a recorded analysis.")
    folder = library.library.folder(identifier)
    if memory_artifacts.source_indicators(case_workspace.load(folder)["iocs"], source_id):
        raise MemoryConflict("This memory source is linked to an indicator in the case.")
    reports, _ = library._recorded_import_reports(folder, include_legacy=False)
    for _, report in reports:
        if report.get("kind") != "memory":
            continue
        source = report.get("memory", {}).get("source", {})
        if source.get("id") == source_id or source.get("archive", {}).get("id") == source_id:
            raise MemoryConflict("This memory source is linked to a published collection.")
    runs.sources(identifier).remove_source(source_id)
