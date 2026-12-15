"""Case-owned memory work executed by the pinned, separate worker."""

from __future__ import annotations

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

from fireblade.core.layout import write_json
from fireblade.web import memory_archives, memory_results, offline
from fireblade.web.memory_sources import MemorySources
from fireblade.web.memory_symbols import MemorySymbolResolver, SymbolLookupError
from fireblade.web.service import ServiceError

WORKER = ("/opt/kogarasu/volweb-worker/bin/python", "-m", "kogarasu_volweb_worker")
RUN_ID = re.compile(r"[0-9a-f]{32}")
PLUGIN_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,159}")
ACTIVE = frozenset({"queued", "running", "publishing", "pausing", "cancelling"})
MAX_RECORD = 8 * 1024**2
MAX_WORKER_LOG = 4 * 1024**2


class MemoryConflict(ServiceError):
    """The operation conflicts with an already recorded request."""


class MemoryUnavailable(ServiceError):
    """The separately packaged memory worker is unavailable."""


class _Stopped(Exception):
    pass


class _NeedsSymbols(Exception):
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


def _save_record(path, record):
    record["updated"] = _now()
    write_json(path, record, max_bytes=MAX_RECORD)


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

    def catalog(self, os_family):
        if os_family not in ("windows", "linux"):
            raise ValueError("Choose Windows or Linux for the memory image.")
        self._need_worker()
        with self._catalog_lock:
            if os_family not in self._catalogs:
                try:
                    proc = subprocess.run(
                        [*self.command, "catalog", "--os", os_family],
                        check=True,
                        capture_output=True,
                        timeout=30,
                        env=_environment(),
                    )
                    entries = json.loads(proc.stdout)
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
            _save_record(path, record)
        return record

    @staticmethod
    def _public(record):
        return {
            key: value
            for key, value in record.items()
            if key not in {"version", "request", "request_id", "pending"}
        } | {
            "files": [
                {key: value for key, value in entry.items() if key != "storage"}
                for entry in record["files"]
            ],
            "results": [
                {key: value for key, value in entry.items() if key != "storage"}
                for entry in record["results"]
            ],
        }

    def get(self, case_id, run_id, *, resolve=True):
        path = self._record_path(case_id, run_id)
        with self.library._lock:
            record = self._read(path)
        if resolve:
            attempts = {}
            for index, result in enumerate(record["results"]):
                attempts.setdefault(result["attempt"], []).append(index)
            for attempt, indexes in attempts.items():
                resolved = memory_results.resolve_memory_results(
                    self.library,
                    case_id,
                    run_id,
                    attempt,
                    [record["results"][index] for index in indexes],
                )
                for index, result in zip(indexes, resolved, strict=True):
                    record["results"][index] = result
        return record

    def listing(self, case_id):
        storage = self.sources(case_id)
        folder = self.library.library.folder(case_id)
        root = _verify_directory(folder / "memory" / "runs")
        records = []
        if root.is_dir():
            for directory in root.iterdir():
                if RUN_ID.fullmatch(directory.name) and not directory.is_symlink():
                    with suppress(FileNotFoundError):
                        records.append(self._public(self.get(case_id, directory.name)))
        records.sort(key=lambda item: (item["created"], item["id"]), reverse=True)
        return {
            "available": self.available,
            "sources": storage.list_sources(),
            "symbols": storage.list_symbols(),
            "runs": records,
        }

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
        if any(plugin["id"] not in names for plugin in plugins):
            raise ValueError("Select plug-ins available for this memory image.")
        if request["operation"] == "plugins" and not plugins:
            raise ValueError("Select at least one memory plug-in.")
        if len({plugin["id"] for plugin in plugins}) != len(plugins):
            raise ValueError("Each plug-in can appear only once.")
        if request["operation"] == "extract" and len(plugins) != 1:
            raise ValueError("Select one supported extraction plug-in.")
        timeout = request["options"].get("timeout", 180)
        if type(timeout) is not int or not 1 <= timeout <= 3600:
            raise ValueError("Choose a timeout between 1 and 3600 seconds.")
        return source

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
            source = self._check_request(case_id, request)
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
                    "status": "queued",
                    "attempt": 1,
                    "created": _now(),
                    "results": [],
                    "files": [],
                    "events": [],
                    "error": None,
                    "progress": {"completed": 0, "total": self._total(request), "plugin": None},
                    "symbols": self.sources(case_id).list_symbols(),
                }
                _save_record(path, record)
                self._launch(case_id, path, record)
                return self._public(record)

    @staticmethod
    def _total(request):
        return len(request["plugins"]) if request["operation"] == "plugins" else 1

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

    def control(self, case_id, run_id, action):
        path = self._record_path(case_id, run_id)
        with self.library.case_activity(case_id), self.library._lock:
            record = self._read(path)
            job = self.library._jobs.get(_job_id(case_id, run_id))
            status = record["status"]
            if action == "resume" and status in {"paused", "interrupted", "needs_symbols"}:
                self._need_worker()
                if status == "interrupted" and not (
                    record.get("pending") or record.get("retry_pending")
                ):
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
                _save_record(path, record)
            else:
                raise MemoryConflict(f"Cannot {action} a memory run in state {status}.")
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
            _save_record(path, record)

    def _run_selected(self, case_id, path, cancel, job):
        record = self._checkpoint(path, cancel, status="running")
        if record["status"] == "paused":
            return
        storage = self.sources(case_id)
        request = record["request"]
        units = (
            [[plugin] for plugin in request["plugins"]]
            if request["operation"] == "plugins"
            else [request["plugins"]]
        )
        for position in range(record["progress"]["completed"], len(units)):
            plugins = units[position]
            label = plugins[0]["id"] if plugins else request["operation"]
            progress = {"completed": position, "total": len(units), "plugin": label}
            record = self._checkpoint(path, cancel, progress=progress)
            if record["status"] == "paused":
                return
            with self.library._lock:
                job.update(message=f"Analysing memory: {label}", progress=progress)
            report, work = self._execute_unit(
                case_id, path, record, storage, plugins, label, cancel, job
            )
            with self.library._lock:
                current = self._read(path, recover=False)
                current["results"].extend(report["results"])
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
                        "time": _now(),
                        "status": report["results"][0]["status"]
                        if report["results"]
                        else "complete",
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

    def _execute_unit(self, case_id, path, record, storage, plugins, label, cancel, job):
        index = record["progress"]["completed"]
        attempt = record["attempt"]
        unit = _verify_directory(path.parent / f"attempt-{attempt}" / f"unit-{index}", create=True)
        pending = record.get("pending")
        if pending:
            if pending.get("unit") != index or not re.fullmatch(
                r"worker-[a-z0-9_]+", pending.get("work", "")
            ):
                raise ServiceError("Invalid pending memory publication.")
            work = _verify_directory(unit / pending["work"])
        else:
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
                    source_path = storage.source_path(record["source_id"])
                    manifest = self._prepare_unit(
                        work, output, record, source_path, storage, plugins, cancel
                    )
                    if self._needs_symbols(manifest):
                        if (record.get("symbol_resolution") or {}).get("status") in {
                            "resolved",
                            "manual",
                        }:
                            raise _NeedsSymbols(
                                "The worker still needs exact kernel symbols. Import them and resume."
                            )
                        record = self._resolve_symbols(
                            path, work, record, storage, source_path, cancel, job
                        )
                        previous = work
                        work = Path(tempfile.mkdtemp(prefix="worker-", dir=unit))
                        output = work / "output"
                        manifest_path = output / "manifest.json"
                        shutil.rmtree(previous, ignore_errors=True)
                        manifest = self._prepare_unit(
                            work, output, record, source_path, storage, plugins, cancel
                        )
                        if self._needs_symbols(manifest):
                            raise _NeedsSymbols(
                                "The downloaded symbols did not satisfy the worker. Import exact kernel symbols and resume."
                            )
                if record["operation"] in {"plugins", "extract"} and [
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
                report = memory_results.publish_memory_results(
                    self.library,
                    case_id,
                    record["id"],
                    attempt,
                    record["source"],
                    output,
                    manifest,
                )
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
        for index, item in enumerate(report["files"]):
            item["id"] = f"{attempt}-{record['progress']['completed']}-{index}"
        return report, work

    @staticmethod
    def _needs_symbols(manifest):
        return any(
            isinstance(entry, dict) and entry.get("requires_symbols") is True
            for entry in manifest.get("results", ())
        )

    def _resolve_symbols(self, path, work, record, storage, source_path, cancel, job):
        family = record["source"]["os"]

        def check_cancel():
            if cancel.is_set():
                raise _Stopped

        def resolve_with(scratch):
            probe, _ = self._aux_worker(
                scratch,
                "probe",
                {
                    "version": 1,
                    "source_path": str(source_path),
                    "os": family,
                    "options": {"timeout": 180},
                },
                cancel,
            )
            if probe.get("status") != "identified" or probe.get("os") != family:
                raise SymbolLookupError(
                    "The worker could not identify one exact kernel. Verify the capture and its "
                    "selected operating system or import known matching symbols."
                )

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
            with self.library._lock:
                current = self._read(path, recover=False)
                current["symbol_resolution"] = {"status": "manual", "message": str(exc)[:500]}
                _save_record(path, current)
            raise _NeedsSymbols(
                str(exc)[:500] or "Import exact kernel symbols and resume."
            ) from exc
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

    def _prepare_unit(self, work, output, record, source_path, storage, plugins, cancel):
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
                "os": family,
                "plugins": plugins,
                "symbol_paths": [str(symbol_root)],
                "operation": request["operation"],
                "options": request["options"],
            } | preferred,
            cancel,
        )

    def _worker(self, work, output, request, cancel, *, verb="run"):
        request_path = work / "request.json"
        write_json(request_path, request, max_bytes=MAX_RECORD)
        log_path = work / "worker.log"
        deadline = time.monotonic() + request["options"].get("timeout", 180)
        with log_path.open("wb") as log:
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
                # The request carries case paths and potentially rule text.
                request_path.unlink(missing_ok=True)
        if process.returncode:
            with log_path.open("rb") as log:
                log.seek(max(0, log_path.stat().st_size - 1000))
                detail = log.read(1000).decode("utf-8", errors="replace").strip()
            raise ServiceError(detail or f"Memory worker exited with status {process.returncode}.")
        return _load_record(output / "manifest.json")

    def output_path(self, case_id, run_id, entry):
        root = self._run_directory(case_id, run_id).parents[2]
        relative = entry.get("storage")
        if not isinstance(relative, str):
            raise FileNotFoundError("The requested output is unavailable.")
        path = root / relative
        if (
            not path.is_relative_to(root / "collections")
            or path.resolve() != path
            or not path.is_file()
        ):
            raise FileNotFoundError("The requested output is unavailable.")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry.get("sha256"):
                raise ValueError("The memory output has changed since analysis.")
        return path
