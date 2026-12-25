"""Offline artifact orchestration. Every input has a persisted disposition."""

import copy
import csv
import hashlib
import json
import os
import re
import shutil
import signal
import stat as stat_module
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
import zipfile
from collections import Counter, deque
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from fireblade.core import catscale, csv_chunks, sessions
from fireblade.core.encodings import filesystem_display
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled, job_cancelled
from fireblade.core.generic_files import classify as generic_classify
from fireblade.core.i18n import translate
from fireblade.core.import_index import load as load_index
from fireblade.core.import_index import update as update_index
from fireblade.core.import_index import usable as usable_index_receipt
from fireblade.core.import_journal import ImportJournal
from fireblade.core.models import View
from fireblade.core.paths import resolved_directory_inside
from fireblade.core.sessions import collection_session_payload
from fireblade.core.settings import (
    Settings,
    auto_threads,
    available_memory_mb,
    grown_memory,
    physical_memory_mb,
)
from fireblade.core.timestamps import stat_time


def evidence_times(source, *, follow_symlinks=True):
    return _evidence_times_from_stat(source.stat(follow_symlinks=follow_symlinks))


def _evidence_times_from_stat(stat):
    result = dict(
        collected=datetime.now(UTC).isoformat(),
        modified=stat_time(stat, "st_mtime"),
        created=stat_time(stat, "st_birthtime"),
        accessed=stat_time(stat, "st_atime"),
    )
    if os.name != "nt":
        result["changed"] = stat_time(stat, "st_ctime")
    return result


def _remember_evidence_times(source, entry, *, follow_symlinks=True, observed=None):
    # An initial probe may itself update access time. Capture before reading,
    # and do not substitute a later observation for an existing receipt.
    if entry.get("container") or entry.get("sha256") or entry.get("collected"):
        if "size" not in entry:
            stat = observed or source.stat(follow_symlinks=follow_symlinks)
            entry["size"] = stat.st_size
        return
    stat = observed or source.stat(follow_symlinks=follow_symlinks)
    entry.setdefault("size", stat.st_size)
    for key, value in _evidence_times_from_stat(stat).items():
        entry.setdefault(key, value)


def _receipt_times(entry):
    # Explicit None prevents the derived working file's filesystem clock from
    # replacing an unavailable original timestamp (archive or historic receipt).
    result = {
        key: entry.get(key) for key in ("collected", "modified", "created", "accessed", "changed")
    }
    result.update(
        (key, value)
        for key, value in entry.items()
        if key
        in (
            "archive_modified_local",
            "archive_created_local",
            "archive_accessed_local",
            "modified_local",
            "created_local",
            "accessed_local",
        )
    )
    return result


PARSERS = (
    "EvtxECmd",
    "AmcacheParser",
    "AppCompatCacheParser",
    "PECmd",
    "MFTECmd",
    "RECmd",
    "LECmd",
    "JLECmd",
    "SrumECmd",
    "WxTCmd",
    "RBCmd",
    "RecentFileCacheParser",
    "SQLECmd",
)


ADDITIONAL_PARSERS = ("Shellbags", "WebCache")


_WINDOWS_ONLY = re.compile(
    r"Non-Windows platforms not supported|need to load ESE specific Windows libraries", re.I
)


def _engine_tail(log, limit=240):
    """The last line an engine wrote: an exit code alone says nothing."""
    try:
        text = Path(log).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in reversed([item.strip() for item in text.splitlines() if item.strip()]):
        if len(line) > 8 and not line.startswith("$ "):
            return line[:limit]
    return ""


def check_cancel():
    if job_cancelled():
        raise OperationCancelled()


def _read_archive_prefix(source):
    """Capture pre-read timestamps; prefetch only ordinary files with unknown formats."""
    from fireblade.core.archives import named_archive_kind

    check_cancel()
    observed = source.lstat()
    prefix = None
    if stat_module.S_ISREG(observed.st_mode) and not named_archive_kind(source):
        try:
            with source.open("rb") as stream:
                prefix = stream.read(4096)
                if len(prefix) == observed.st_size:
                    opened = os.fstat(stream.fileno())
                    # Windows can report different ctimes through fstat and lstat.
                    # The pathname is still rechecked with lstat before use.
                    if (
                        not observed.st_ino
                        or not os.path.samestat(opened, observed)
                        or opened.st_size != observed.st_size
                        or opened.st_mtime_ns != observed.st_mtime_ns
                    ):
                        prefix = None
        except OSError:
            prefix = None  # The ordinary detector handles unreadable and damaged sources.
    return observed, prefix


def _probe_candidates(queue, workers, probe):
    """Bound queued reads while yielding in discovery order; the caller can append new members."""
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    while queue and (workers == 1 or len(queue) < 16):
        source, entry = queue.popleft()
        yield source, entry, None
    if not queue:
        return
    inflight = deque()
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fireblade-probe")
    try:
        while queue or inflight:
            check_cancel()
            while queue and len(inflight) < workers * 2:
                source, entry = queue.popleft()
                future = pool.submit(copy_context().run, probe, source)
                inflight.append((source, entry, future))
            yield inflight.popleft()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(1024 * 1024):
            check_cancel()
            digest.update(block)
    return digest.hexdigest()


def normalise_sources(root):
    """One path or many, files or folders: one operation keeps one list."""
    items = [root] if isinstance(root, (str, os.PathLike)) else list(root)
    if not items:
        raise ValueError("No source to import")
    # Selecting a folder and one of its descendants must not create two
    # receipts for the same file. Deduplicate the selection itself, not the
    # contents of distinct evidence paths. Keep a symlink's own identity.
    unique = {}
    for item in items:
        path = Path(item)
        unique.setdefault(Path(os.path.abspath(path)), path)
    folders = {
        absolute
        for absolute, path in unique.items()
        if path.is_dir() and not _directory_alias(path)
    }

    def covered_by_walk(path):
        parents = list(path.parents)
        if not folders.intersection(parents):
            return False
        for parent in parents:
            if parent in folders:
                return True
            if _directory_alias(parent):
                return False
        return False

    return [path for absolute, path in unique.items() if not covered_by_walk(absolute)]


def _directory_alias(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def common_root(sources):
    """The folder labels are measured from: the deepest one that holds them all."""
    folders = [item if item.is_dir() else item.parent for item in sources]
    try:
        folders = [Path(os.path.commonpath([str(folder.resolve()) for folder in folders]))]
    except ValueError:
        # Different drives: each source keeps its own absolute path as its label.
        return sources[0].resolve().parent
    return folders[0].resolve()


def verify_analysis(path):
    """Open one written analysis read-only and count what it really holds.

    An import that reports 412 rows and writes 411 is the failure this catches:
    nothing else in the application would ever look again.
    """
    path = Path(path)
    if not path.is_file():
        return dict(status="missing", reason="Analysis file is gone")
    expected = None
    try:
        connection = duckdb.connect(str(path), read_only=True)
        try:
            row = connection.execute("SELECT value FROM metadata WHERE key='source'").fetchone()
            if row:
                expected = json.loads(row[0]).get("rows")
            rows = int(connection.execute("SELECT count(*) FROM events").fetchone()[0])
        finally:
            connection.close()
    except Exception as exc:  # noqa: BLE001 - the verdict is a row, not an exception
        return dict(status="unreadable", reason=str(exc)[:200])
    if expected is not None and rows != expected:
        return dict(
            status="mismatch",
            rows=rows,
            expected=expected,
            reason=f"{rows} rows on disk, {expected} recorded at import",
        )
    return dict(status="ok", rows=rows, expected=expected)


_JSON_PUBLICATION_LOCK = threading.Lock()


def atomic_json(path, value, *, session=False):
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            errors="backslashreplace",
            dir=path.parent,
            prefix=path.name + ".",
            suffix=".partial",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            if isinstance(value, dict) and value.get("format") in (
                "fireblade-collection",
                "fireblade-session",
            ):
                # Receipts can contain hundreds of thousands of file records.
                # Use the C JSON encoder on bounded batches, not the Python
                # pretty-print iterator (millions of tiny writes per checkpoint).
                # Never construct a second in-memory copy of the whole report.
                encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
                stream.write("{")
                for index, (key, item) in enumerate(value.items()):
                    if index:
                        stream.write(",")
                    stream.write(encoder.encode(key))
                    stream.write(":")
                    if isinstance(item, list):
                        stream.write("[")
                        for start in range(0, len(item), 512):
                            if start:
                                stream.write(",")
                            stream.write(encoder.encode(item[start : start + 512])[1:-1])
                        stream.write("]")
                    else:
                        stream.write(encoder.encode(item))
                stream.write("}")
            else:
                json.dump(value, stream, ensure_ascii=False, indent=2)
        if session and temporary.stat().st_size > sessions.MAX_SESSION_BYTES:
            raise sessions.SessionMetadataTooLarge()
        with _JSON_PUBLICATION_LOCK:
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _evtx_empty_shape(source):
    """An explicit empty-reader receipt still needs a plausible complete container."""
    try:
        with Path(source).open("rb") as stream:
            header = stream.read(128)
            if len(header) < 128 or header[:8] != b"ElfFile\0":
                return False
            offset = int.from_bytes(header[40:42], "little")
            chunks = int.from_bytes(header[42:44], "little")
            size = os.fstat(stream.fileno()).st_size
            if offset < 128 or size < offset or (size - offset) % 65536:
                return False
            if chunks > (size - offset) // 65536:
                return False
            for position in range(offset, size, 65536):
                check_cancel()
                stream.seek(position)
                chunk = stream.read(512)
                if len(chunk) != 512 or chunk[:8] != b"ElfChnk\0":
                    return False
                if int.from_bytes(chunk[48:52], "little") != 512:
                    return False
            return True
    except OSError:
        return False


def _no_output_reason(source, *, verified_empty=False):
    """No output is not, by itself, proof that an artifact contained no records."""
    source = Path(source)
    if source.suffix.casefold() != ".evtx":
        return str(translate("Le parseur n’a rien écrit"))
    try:
        with source.open("rb") as stream:
            header = stream.read(128)
    except OSError as exc:
        return str(translate("Fichier illisible : {}")).format(str(exc)[:200])
    if header[:8] != b"ElfFile\x00":
        return str(translate("Fichier EVTX illisible : signature absente"))
    if len(header) < 128:
        return "EVTX file is truncated: incomplete header"
    if verified_empty:
        return str(translate("Journal vide : aucune entrée"))
    return str(translate("Le parseur n’a rien écrit"))


def _empty_output(csv):
    """True for a CSV that carries a header and no record: an empty event log, not evidence."""
    try:
        with Path(csv).open("rb") as stream:
            lines = [line for _, line in zip(range(2), stream) if line.strip()]
    except OSError:
        return False
    return len(lines) <= 1


def _amcache_inventory_database(path):
    """Recognize the new Inventory*.db format, not an arbitrary inventory database."""
    if not path.name.casefold().startswith("inventory") or path.suffix.casefold() != ".db":
        return False
    import sqlite3
    from contextlib import closing

    # The pinned Amcache SQLite reader reads ItemKey/LastModified as the
    # hive-key identity and last-write FILETIME. Probe only schema metadata
    # in immutable read-only mode; uncertainty leaves an ordinary SQLite read.
    try:
        uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as database:
            for (table,) in database.execute(
                "SELECT name FROM sqlite_master WHERE type='table' LIMIT 256"
            ):
                check_cancel()
                if table.casefold().startswith("metadata_"):
                    continue
                columns = {
                    name
                    for (name,) in database.execute(
                        "SELECT name FROM pragma_table_info(?)", (table,)
                    )
                }
                if {"ItemKey", "LastModified"} <= columns:
                    return True
    except (OSError, ValueError, sqlite3.Error):
        pass
    return False


def _type6_registry_log(header):
    # A primary hive and a transaction log both have the REGF signature.
    # The base block's little-endian file type distinguishes modern logs.
    return header.startswith(b"regf") and header[28:32] == b"\x06\0\0\0"


def identify(path, *, prefix=None):
    """File signatures and well-known names; never execute an input file."""
    path = Path(path)
    if prefix is None:
        with path.open("rb") as stream:
            prefix = stream.read(32)
    return _identify_header(path, prefix[:32])


def _identify_header(path, magic):
    name = path.name.casefold()
    type6 = _type6_registry_log(magic)
    if name.endswith((".log1", ".log2")) or (type6 and name.endswith(".log")):
        hive = path.with_name(path.name.rsplit(".", 1)[0])
        # A Windows collection may pair NTUSER.DAT with ntuser.dat.LOG1.
        # Linux paths are case-sensitive; do not feed the transaction log to
        # a full-hive parser simply because the original names differ in case.
        candidates = (
            [hive]
            if hive.is_file()
            else [
                sibling
                for sibling in path.parent.iterdir()
                if sibling.name.casefold() == hive.name.casefold()
            ]
        )
        for candidate in candidates:
            if candidate.is_file() and not candidate.is_symlink():
                with candidate.open("rb") as stream:
                    owner_header = stream.read(32)
                    if owner_header.startswith(b"regf") and not _type6_registry_log(owner_header):
                        return ["companion"]
    if type6:
        return ["orphan-registry-log"]
    if magic.startswith(b"ElfFile\0") or name.endswith(".evtx"):
        return ["EvtxECmd"]
    if name.startswith(("amcache", "inventory")) and magic.startswith(b"regf"):
        return ["AmcacheParser"]
    if magic.startswith(b"SQLite format 3\0") and _amcache_inventory_database(path):
        return ["AmcacheParser"]
    if magic.startswith(b"regf"):
        if name.startswith(("usrclass", "ntuser")):
            return ["RECmd", "Shellbags"]
        return ["AppCompatCacheParser", "RECmd"] if name == "system" else ["RECmd"]
    if name.startswith("webcache") and name.endswith(".dat"):
        return ["WebCache"]
    if name.endswith(".pf"):
        return ["PECmd"]
    if name.endswith(("$mft", "$j", "$boot", "$i30", "$sds", "$logfile")) or (
        magic.startswith(b"FILE") and b"\x00" in magic
    ):
        return ["MFTECmd"]
    if magic.startswith(b"\x4c\x00\x00\x00\x01\x14\x02\x00") or name.endswith(".lnk"):
        return ["LECmd"]
    if name.endswith((".automaticdestinations-ms", ".customdestinations-ms")):
        return ["JLECmd"]
    if name == "srudb.dat":
        # SrumECmd needs the Windows ESE libraries: elsewhere the native reader takes the file.
        return ["SrumECmd"] if WINDOWS else ["SRUM"]
    if name == "activitiescache.db":
        return ["WxTCmd"]
    # Recycle-bin $I records begin with a version-one or version-two QWORD.
    # A textual "$invoice.txt" is not one, nor is the NTFS $I30 index above.
    if (
        name.startswith("$i")
        and len(name) > 2
        and magic[:8]
        in (
            b"\x01\0\0\0\0\0\0\0",
            b"\x02\0\0\0\0\0\0\0",
        )
    ):
        return ["RBCmd"]
    if name == "recentfilecache.bcf":
        return ["RecentFileCacheParser"]
    if magic.startswith(b"SQLite format 3\0"):
        return ["SQLECmd"]
    from fireblade.core.archives import ZIP_DOCUMENT_SUFFIXES, zip_document_kind
    from fireblade.core.catscale import kind, recognized

    document_kind = ZIP_DOCUMENT_SUFFIXES.get(path.suffix.casefold())
    if (
        document_kind
        and magic.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"))
        and zip_document_kind(path) == document_kind
    ):
        return []

    if recognized(path) and (
        path.suffix.casefold() not in (".csv", ".tsv")
        or (path.suffix.casefold() == ".csv" and kind(path) == "timeline")
    ):
        return ["CatScale"]
    # A normal tabular export in a collected /var/log directory is still a
    # delimited table, rather than a raw Linux log. CatScale's explicit
    # timeline route above remains an exception.
    if path.suffix.casefold() in (".csv", ".tsv"):
        return ["native"]
    from fireblade.core.linux_logs import recognized as linux_recognized

    if linux_recognized(path, magic):
        return ["LinuxLogs"]
    return []


@dataclass
class ToolPack:
    root: Path

    def command(self, name):
        root = Path(self.root).resolve()
        if name == "Hayabusa":
            # The Windows pack ships hayabusa.exe; the Linux build is a plain binary.
            for candidate in ("hayabusa.exe", "hayabusa"):
                exe = root / name / candidate
                if exe.is_file():
                    return [str(exe)]
        else:
            dll = root / name / (name + ".dll")
            host = self.dotnet(root)
            if dll.is_file() and host is not None:
                return [str(host), str(dll)]
        raise FileNotFoundError(
            f"Moteur intégré absent : {name}. La construction du pack forensic est nécessaire."
        )

    @staticmethod
    def dotnet(root):
        """The .NET host: bundled with the pack, or the system one on Linux.

        The pack ships dotnet.exe for the Windows edition. In a Linux container
        the same tools run through the distribution runtime instead, and the
        rest of the command line does not change: only the host is different.
        """
        bundled = root / "dotnet" / ("dotnet.exe" if WINDOWS else "dotnet")
        if bundled.is_file():
            return bundled
        if not WINDOWS:
            found = shutil.which("dotnet")
            if found:
                return Path(found)
        return None

    def available(self, name):
        try:
            self.command(name)
            return True
        except FileNotFoundError:
            return False

    def arguments(self, name, source, output):
        args = self.command(name) + ["-f", str(source), "--csv", str(output)]
        if name == "AmcacheParser":
            # Old-format hives omit the associated program/file records by default.
            args += ["-i"]
        if name in ("SQLECmd", "WxTCmd", "AmcacheParser", "SrumECmd"):
            # The default is a shared Temp folder beside the installed DLL. That
            # location may be read-only, and parallel readers can remove each
            # other's copies. Every invocation already has its own writable output.
            temp_name = "srum-temp" if name == "SrumECmd" else "sqlite-temp"
            args += ["--temp", str(Path(output) / temp_name)]
        if name in ("AmcacheParser", "AppCompatCacheParser", "PECmd", "LECmd", "JLECmd", "RBCmd"):
            # These readers default to second-resolution output even when the
            # source contains FILETIMEs with seven fractional decimal places.
            args += ["--dt", "yyyy-MM-dd HH:mm:ss.fffffff"]
        if name == "RECmd":
            batch = Path(self.root) / name / "BatchExamples" / "Kroll_Batch.reb"
            if not batch.is_file():
                raise FileNotFoundError("Batch RECmd Kroll_Batch.reb absent")
            args += ["--bn", str(batch)]
        return args


BLOCKED_SIGNATURES = ("0x800711C7", "FileLoadException")


def _srum_scratch_fits(folder):
    # ESE still requires a classic Windows path (260 UTF-16 code units
    # including NUL). The pinned reader creates this private repair subtree.
    inner = Path(folder) / ("SrumData-" + "0" * 32) / "nologs" / "SRUDB.INTEG.RAW"
    return len(str(inner).encode("utf-16-le")) < 2 * 260


# Read once so the two branches can be exercised from either platform's tests.
WINDOWS = os.name == "nt"


def fit_budget_to_file(budget, csv, progress=lambda _: None, ceiling_mb=None):
    """Give an import room for the file it reads, instead of learning it by failing.

    A bulk CSV insert cannot spill to disk: with a 128 MB budget a 3 GB table fails,
    the retry loop multiplies the budget, and every attempt re-reads the whole file.
    The analyst waits several times longer than the work needs, with one unchanging
    message. Sizing the first attempt from the file replaces those passes with one,
    still bounded by half the physical memory. Multi-gigabyte imports use
    checkpointed chunks instead: retain their configured budget so that increasing
    the budget cannot move the streaming threshold out of reach.
    """
    if budget is None:
        return budget
    try:
        size_bytes = Path(csv).stat().st_size
        size_mb = size_bytes // (1024 * 1024)
    except OSError:
        return budget
    # The engine checkpoints these imports. Growing the budget from their total
    # size would also grow the checkpoint threshold and silently disable streaming.
    if size_bytes > csv_chunks.transaction_limit(getattr(budget, "memory_mb", None)):
        return budget
    needed = size_mb + size_mb // 4 + 64
    current = int(getattr(budget, "memory_mb", 0) or 0)
    ceiling = int(ceiling_mb or max(1024, physical_memory_mb() // 2))
    target = min(ceiling, max(current, needed))
    if target > current:
        progress("Import: memory budget raised to %d MB for a %d MB file" % (target, size_mb))
        return replace(budget, memory_mb=target)
    return budget


def blocked_by_windows(log):
    """True when the engine log already says Windows refused one of its libraries."""
    try:
        with Path(log).open("rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 20000))
            text = stream.read().decode("utf-8", "replace")
    except OSError:
        return False
    return any(signature in text for signature in BLOCKED_SIGNATURES)


def execute(command, cwd, log, timeout=3600):
    """Bound process lifetime and log to disk; no shell and no unbounded PIPE."""
    check_cancel()
    env = os.environ.copy()
    options = dict(cwd=cwd, env=env, stdin=subprocess.DEVNULL, start_new_session=os.name != "nt")
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    with Path(log).open("wb") as stream:
        process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, **options)
        start = time.monotonic()
        try:
            checked = 0.0
            while process.poll() is None:
                check_cancel()
                if time.monotonic() - start > timeout:
                    raise TimeoutError("Délai du moteur dépassé ; consulter le journal")
                # A plugin blocked by Windows keeps the engine alive while it prints
                # FileLoadException: waiting the full hour is a dead end for the user.
                if time.monotonic() - checked > 1:
                    checked = time.monotonic()
                    if blocked_by_windows(log):
                        raise RuntimeError(
                            "Windows a bloqué une bibliothèque de ce moteur (0x800711C7, Smart App Control). "
                            "Autorisez le moteur dans Sécurité Windows → Contrôle des applications et du navigateur, "
                            "ou désactivez Smart App Control, puis relancez la collecte."
                        )
                time.sleep(0.1)
            if process.returncode:
                tail = _engine_tail(log)
                if _WINDOWS_ONLY.search(tail):
                    # One engine in the pack is .NET only in name: it refuses to run
                    # anywhere but Windows, and saying so is the whole report.
                    raise RuntimeError(
                        str(
                            translate(
                                "Ce lecteur a besoin des bibliothèques ESE de Windows : il ne peut pas "
                                "lire ce fichier sous Linux. Importez le CSV produit par l’édition Desktop."
                            )
                        )
                    )
                detail = f" : {tail}" if tail else ""
                raise RuntimeError(
                    str(translate("Moteur terminé avec le code {}")).format(process.returncode)
                    + detail
                    + f" ; {translate('journal')} : {log}"
                )
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                else:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=10)


def _early_large_member(pending, archive_roots, plans, workers):
    """Reserve one worker for a costly private member beyond the ordered merge window."""
    if workers < 2 or not archive_roots or len(pending) <= workers * 4:
        return None
    largest = 64 * 1024**2 - 1
    candidate = None
    for index, (_source, entry) in enumerate(pending):
        size = entry.get("size") or 0
        if size > largest:
            largest, candidate = size, index
        elif size == largest:
            # Equal-size inputs might be identical: keep their normal dispatch order.
            candidate = None
    if candidate is None or candidate < workers * 4:
        return None
    source, entry = pending[candidate]
    if source in plans or entry.get("sha256") or not entry.get("container"):
        return None
    for parent in source.parents:
        if parent in archive_roots:
            owner, extracted = archive_roots[parent]
            if owner == entry["container"] and source in extracted:
                return source, entry
            break
    return None


def _legacy_duplicate_key(entry):
    digest = entry["sha256"]
    if entry.get("tools") == ["CatScale"]:
        # Identical exports can refer to different paths, hosts or collection dates.
        return digest, entry["path"]
    if entry.get("tools") == ["EvtxECmd"]:
        # Empty EVTX files do not record a channel in their bytes: different
        # channel filenames can have identical contents. Only use the digest
        # alone if the file contains evidence of at least one event record.
        if "evtx_channel_scoped" not in entry:
            entry["evtx_channel_scoped"] = not _evtx_has_records(entry["path"])
        if entry["evtx_channel_scoped"]:
            return f"{digest}:evtx:{Path(entry['path']).name.casefold()}"
    return digest


def _duplicate_key(entry):
    base = _legacy_duplicate_key(entry)
    if "reader_settings" not in entry:
        return base
    name = Path(entry["path"]).name
    companions = entry.get("companions")
    roles = (
        None
        if companions is None
        else sorted(
            (Path(path).name[len(name) :].casefold(), digest) for path, digest in companions.items()
        )
    )
    identity = [base, entry.get("tools"), entry["reader_settings"], roles]
    return (
        entry["sha256"]
        + ":read:"
        + hashlib.sha256(
            json.dumps(identity, ensure_ascii=True, sort_keys=True).encode("ascii")
        ).hexdigest()
    )


def _companion_digests(source, *, header=None):
    """Snapshot both presence and contents of every adjacent SQLite/hive companion."""
    source = Path(source)
    if header is None:
        with source.open("rb") as stream:
            header = stream.read(32)
    magic = header
    if _type6_registry_log(magic):
        return None
    if magic.startswith(b"regf"):
        suffixes = (".log1", ".log2")
    elif magic.startswith(b"SQLite format 3\0"):
        suffixes = ("-wal", "-shm", "-journal")
    else:
        return None
    from fireblade.core.generic_files import companion_paths

    companions = {}
    for path in companion_paths(source, suffixes):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Companion inaccessible or not a regular file: " + str(path))
        companions[str(path)] = sha256(path)
    return companions


def _sqlite_sidecar_header(path, suffix):
    """Distinguish SQLite sidecars from ordinary files with a sidecar-looking name."""
    with path.open("rb") as stream:
        header = stream.read(28)
    if not header:
        return True  # A checkpoint can leave an empty WAL or rollback journal.
    if suffix == "-wal":
        return header[:4] in (bytes.fromhex("377f0682"), bytes.fromhex("377f0683"))
    if suffix == "-shm":
        # SQLite's WAL-index version is stored in the writer's native byte order.
        return header[:4] in ((3007000).to_bytes(4, "little"), (3007000).to_bytes(4, "big"))
    if header.startswith(bytes.fromhex("d9d505f920a163d7")):
        return True
    if header == bytes(28):
        # PERSIST zeroes the journal header on commit, retaining the file.
        return path.stat().st_size >= 512
    # SQLite defers the journal magic until synchronization. Sector/page sizes
    # are already written in the zero-magic header of a normal open transaction.
    return (
        len(header) == 28
        and header[:8] == bytes(8)
        and all(
            512 <= size <= 65536 and size & (size - 1) == 0
            for size in (int.from_bytes(header[20:24], "big"), int.from_bytes(header[24:28], "big"))
        )
    )


def _selected_sqlite_companions(pending):
    candidates = {}
    for path, _entry in pending:
        stem, dash, tail = path.name.rpartition("-")
        suffix = dash + tail.casefold()
        if stem and suffix in ("-wal", "-shm", "-journal"):
            candidates.setdefault((path.parent, stem.casefold()), []).append((path, suffix))
    if not candidates:
        return {}
    receipts = {}
    for owner, entry in pending:
        group = candidates.get((owner.parent, owner.name.casefold()))
        if not group or owner.is_symlink():
            continue
        try:
            if generic_classify(owner) != "sqlite":
                continue
            digests = _companion_digests(owner) or {}
            if "companions" in entry and entry["companions"] != digests:
                continue
            for path, suffix in group:
                if str(path) in digests and _sqlite_sidecar_header(path, suffix):
                    receipts[path] = (owner, digests[str(path)])
                    entry.setdefault("companions", digests)
        except (OSError, ValueError):
            # The normal read records the owner's diagnostic. An ambiguous
            # or inaccessible association cannot suppress an independent input.
            continue
    return receipts


@contextmanager
def _isolated_amcache_input(source, output, digest, companions):
    """Expose exactly one source and its verified companions to AmcacheParser.

    On recent versions, even a single -f argument makes the tool discover
    every adjacent SQLite database. That would attach unrelated rows to
    this source's hash. Only a private per-run snapshot can be its input.
    """
    source = Path(source)
    sqlite = source.suffix.casefold() == ".db"
    name = source.name
    if sqlite:
        # Its typed-database paths/Inventory*.db discovery are case-sensitive
        # on Linux although the original Windows directory is not.
        typed = (
            "InventoryApplication",
            "InventoryApplicationFile",
            "InventoryApplicationShortcut",
            "InventoryDeviceContainer",
            "InventoryDevicePnp",
            "InventoryDriverBinary",
            "InventoryDriverPackage",
        )
        stem = next(
            (value for value in typed if value.casefold() == source.stem.casefold()),
            "Inventory" + source.stem[len("Inventory") :],
        )
        name = stem + ".db"

    with tempfile.TemporaryDirectory(prefix=".amcache-input-", dir=output) as folder:
        folder = Path(folder)
        for original, expected in [(source, digest), *((companions or {}).items())]:
            check_cancel()
            original = Path(original)
            suffix = original.name[len(source.name) :] if original != source else ""
            target = folder / (name + (suffix.casefold() if sqlite else suffix.upper()))
            times = original.stat()
            copied = hashlib.sha256()
            # Exclusive temporary output: duplicate companion spellings are
            # ambiguous, not permission to silently overwrite one of them.
            with original.open("rb") as incoming, target.open("xb") as outgoing:
                while chunk := incoming.read(4 * 1024 * 1024):
                    check_cancel()
                    outgoing.write(chunk)
                    copied.update(chunk)
            if copied.hexdigest() != expected:
                raise ValueError("Amcache source or companion changed during working copy")
            os.utime(target, ns=(times.st_atime_ns, times.st_mtime_ns))
        yield folder / name


def _successful_read(entry):
    """Only a complete published read, or an explicit verified empty read, can deduplicate."""
    runs = entry.get("runs") or []
    if not runs:
        return False
    if entry.get("status") == "attention":
        return all(
            run.get("status") == "no_output"
            and run.get("empty_verified") is True
            and not run.get("warnings")
            and not run.get("exit_error")
            and not run.get("error")
            for run in runs
        )
    return entry.get("status") == "complete" and all(
        run.get("status") == "complete"
        and run.get("outputs")
        and all(
            item.get("analysis") and Path(item["analysis"]).is_file() for item in run["outputs"]
        )
        for run in runs
    )


def _verify_replay_source(entry, *, actual=None):
    """A historical acquisition can be recreated, never replaced by new bytes."""
    digest = entry.get("sha256")
    if not digest:
        if any(
            run.get("outputs")
            or run.get("empty_verified")
            or run.get("status") in ("complete", "complete_with_warnings")
            for run in entry.get("runs", [])
        ):
            raise ValueError(
                "Historical read has no recorded source fingerprint; reconstruction refused"
            )
        return
    source = Path(entry["path"])
    if actual is None:
        actual = (
            hashlib.sha256(os.fsencode(os.readlink(source))).hexdigest()
            if source.is_symlink()
            else sha256(source)
        )
    if actual != digest:
        raise ValueError("Source changed since collection; reconstruction refused")
    companions = None if source.is_symlink() else _companion_digests(source)
    if companions is not None and ("companions" not in entry or companions != entry["companions"]):
        raise ValueError(
            "Companions changed or were not recorded at collection; reconstruction refused"
        )
    return companions


def _evtx_has_records(path):
    """Probe chunk headers, not event payloads; uncertainty keeps the filename.

    This is a de-duplication guard, not an EVTX parser or a verdict that a log
    is empty. In particular a truncated or unreadable log must not hide another
    channel with the same bytes.
    """
    try:
        with Path(path).open("rb") as stream:
            header = stream.read(128)
            if len(header) < 128 or header[:8] != b"ElfFile\0":
                return False
            offset = int.from_bytes(header[40:42], "little")
            if offset < len(header):
                return False
            size = os.fstat(stream.fileno()).st_size
            # The declared chunk count may be stale in an unclean file.
            for position in range(offset, size, 65536):
                check_cancel()
                stream.seek(position)
                chunk = stream.read(520)
                if len(chunk) == 520 and chunk[:8] == b"ElfChnk\0":
                    # Only allocated records count. A cleared chunk may retain
                    # the signature of a previous record beyond its free offset.
                    last = int.from_bytes(chunk[44:48], "little")
                    free = int.from_bytes(chunk[48:52], "little")
                    record_size = int.from_bytes(chunk[516:520], "little")
                    if (
                        512 <= last < free <= min(65536, size - position)
                        and 28 <= record_size <= free - 512
                        and chunk[512:516] == b"\x2a\x2a\x00\x00"
                    ):
                        return True
    except OSError:
        pass
    return False


def entry_reason(entry):
    """The sentence a report row shows for a file that was not fully read.

    The reason is recorded per run (a reader error) or per member (a file inside a
    jar), never at the file level, so the report's Reason column used to stay empty
    while the information sat one level down. Deduplicated and bounded: a row shows
    one line, the details stay in the file's own panel.
    """
    reasons = [
        f"{member['path'].rsplit('!/', 1)[-1]}: {member['reason']}"
        for member in catscale.unread_members(entry)
        if member.get("path") and member.get("reason")
    ]
    for run in entry.get("runs") or []:
        if run.get("error"):
            reasons.append(str(run["error"]))
        if run.get("reason"):
            reasons.append(str(run["reason"]))
        if run.get("exit_error"):
            reasons.append(str(run["exit_error"]))
        for member in (run.get("linux_logs") or {}).get("members") or []:
            if member.get("reason"):
                reasons.append(str(member["reason"]))
        if not reasons:
            for warning in run.get("warnings") or []:
                reasons.append(str(warning))
    joined = " ; ".join(dict.fromkeys(reasons))
    return joined[:400]


def _settle_cancelled_reader(entry):
    """Stopping an additional reader leaves the first verified interpretation usable."""
    runs = entry.get("runs") or []
    if (
        entry.get("status") == "cancelled"
        and runs
        and runs[-1].get("reader")
        and runs[-1].get("status") == "cancelled"
        and any(run.get("outputs") for run in runs[:-1])
    ):
        runs[-1].setdefault("reason", "Selected reader operation stopped.")
        entry.update(status="attention", reason=entry_reason(entry))


def settle_empty_runs(report):
    """Repair older completed entries left 'running' after producing no output."""
    changed = 0
    for entry in report.get("files") or []:
        if not isinstance(entry, dict) or entry.get("status") != "attention":
            continue
        repaired = False
        for run in entry.get("runs") or []:
            if run.get("status") == "running" and not run.get("outputs"):
                run.update(status="no_output", reason=_no_output_reason(entry.get("path", "")))
                changed += 1
                repaired = True
        if repaired:
            entry["reason"] = entry_reason(entry)
    return changed


def legacy_evtx_receipts(reports):
    """Snapshot unambiguous empty-log verdicts by recorded path and digest.

    Multiple receipts for an identical path/digest are ambiguous because the
    legacy duplicate row recorded neither the particular report nor its run.
    Keep only a verdict, not an entry that settling a report could later mutate.
    """
    receipts = {}
    for report in reports:
        for item in report.get("files") or []:
            if not isinstance(item, dict):
                continue
            path, digest = item.get("path"), item.get("sha256")
            if (
                not isinstance(path, str)
                or not path.lower().endswith(".evtx")
                or not isinstance(digest, str)
                or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
            ):
                continue
            key = (path, digest)
            if key in receipts:
                receipts[key] = None
                continue
            runs = item.get("runs") or []
            receipts[key] = (
                item.get("status") == "attention"
                and item.get("tools") == ["EvtxECmd"]
                and bool(runs)
                and all(
                    isinstance(run, dict)
                    and run.get("tool") == "EvtxECmd"
                    and run.get("status") == "no_output"
                    and not run.get("outputs")
                    and not run.get("error")
                    and not run.get("exit_error")
                    and run.get("reason") in ("Empty log: no entry", "Journal vide : aucune entrée")
                    for run in runs
                )
            )
    return receipts


def legacy_evtx_reviews(report, receipts=None):
    """Read-only display corrections for documented cross-channel empty-log duplicates.

    Older imports skipped different EVTX filenames on identical content alone.
    A recorded empty result in the referenced row establishes that the reader
    wrote no events; it does not establish that the skipped source was read.
    Never reopen evidence to reinterpret a historical receipt, and never
    claim an empty result when the original read was unavailable or failed.
    """
    entries = [item for item in report.get("files") or [] if isinstance(item, dict)]
    if receipts is None:
        receipts = legacy_evtx_receipts([report])
    paths = {}
    for item in entries:
        path = item.get("path")
        if isinstance(path, str):
            paths[path] = paths.get(path, 0) + 1
    reviews = {}

    def name(path):
        return str(path or "").replace("\\", "/").rsplit("/", 1)[-1]

    for item in entries:
        if (
            item.get("status") != "duplicate"
            or item.get("tools") != ["EvtxECmd"]
            or "evtx_channel_scoped" in item
        ):
            continue
        path, reference = item.get("path"), item.get("duplicate_of")
        if not isinstance(path, str) or not isinstance(reference, str):
            continue
        digest = item.get("sha256")
        source_name, other_name = name(path), name(reference)
        if (
            not source_name.lower().endswith(".evtx")
            or not other_name.lower().endswith(".evtx")
            or source_name.casefold() == other_name.casefold()
            or paths[path] != 1
            or not isinstance(digest, str)
            or receipts.get((reference, digest)) is not True
        ):
            continue
        reviews[path] = {
            "status": "attention",
            "recorded_status": "duplicate",
            "recorded_reason": str(item.get("reason") or item.get("error") or ""),
            "duplicate_of": reference,
            "needs_separate_review": True,
            "reason": (
                f"Historically skipped as a duplicate of {other_name}; "
                "the referenced reader reported no events. "
                "This different log filename may represent a separate channel and needs review."
            ),
        }
    return reviews


class CollectionProgress:
    """Where the import stands, told in one place.

    An import of a hundred and nineteen files gives nothing to watch for twenty minutes:
    the rows appear one grid at a time and the window looks asleep. This keeps the counts
    — files done, the file being read, rows written, an estimate of what is left — so the
    interface can show a percentage instead of a spinner.

    Written from several threads: every field is behind one lock, and a snapshot is taken
    under it. The percentage weights files by their size, not by their number: one 4 GB
    image is not worth the same as one 2 KB text file. The file in progress adds a partial
    share, estimated from the speed of the files already finished, and never counted as
    complete before it is.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        with self._lock:
            self.total_weight = 0.0
            self.done_weight = 0.0
            self.done = 0
            self.total = 0
            self.current = ""
            self.current_source = ""
            self.current_fraction = None
            self.rows = 0
            self.started = time.monotonic()
            self.started_current = None
            self.stage = "inventory"
            self.finished = False
            self.organize_total = 0
            self.organize_done = 0
            self.group_fraction = 0.0
            self.published_fraction = 0.0

    def inventory(self, weights):
        """The plan is known: weights are bytes, or one each when a size is missing."""
        with self._lock:
            self.total = len(weights)
            self.total_weight = float(sum(weights)) or float(len(weights)) or 1.0

    def begin(self, name, weight=1):
        with self._lock:
            self.current = name
            self.current_source = name
            self.current_fraction = None
            self.current_weight = max(float(weight), 0.0) or 1.0
            self.started_current = time.monotonic()
            self.rows = 0
            self.stage = "parse"

    def reading(self, source, fraction, rows, member):
        """Measured progress from a streaming reader, including the first large file."""
        with self._lock:
            if self.finished or self.stage != "parse" or self.current_source != source:
                return
            self.current_fraction = max(self.current_fraction or 0.0, min(1.0, fraction))
            self.rows = max(self.rows, rows)
            self.current = member or source

    def note(self, text):
        """The parsers say how many records they wrote; that is the only live number."""
        match = re.search(r"([\d][\d  ,.]*)\s+(?:enregistrement|records?\b)", text or "")
        if not match:
            return
        digits = re.sub(r"[^\d]", "", match.group(1))
        if not digits:
            return
        with self._lock:
            if not self.finished:
                self.rows = int(digits)

    def finish_current(self, rows=None):
        with self._lock:
            self.done += 1
            self.done_weight += getattr(self, "current_weight", 1.0)
            if rows:
                self.rows = int(rows)
            self.current = ""
            self.current_source = ""
            self.current_fraction = None
            self.started_current = None

    def phase(self, name):
        """A step with no weight of its own: the merge that follows the reading."""
        with self._lock:
            self.current = name
            self.stage = "organize"
            self.started_current = None

    def organize_start(self, total):
        """The layout step has its own count: families to merge, shown instead of files read."""
        with self._lock:
            self.organize_total = int(total)
            self.organize_done = 0
            self.stage = "organize"

    def organize_step(self):
        with self._lock:
            self.organize_done += 1
            self.group_fraction = 0.0

    def organizing(self, fraction):
        with self._lock:
            self.group_fraction = min(1.0, max(0.0, fraction))

    def publishing(self, fraction):
        with self._lock:
            self.published_fraction = fraction

    def done_all(self):
        with self._lock:
            self.finished = True
            self.current = ""
            self.stage = "done"

    def snapshot(self):
        with self._lock:
            elapsed = max(time.monotonic() - self.started, 0.001)
            fraction = self.done_weight / self.total_weight if self.total_weight else 0.0
            partial = 0.0
            if (
                not self.finished
                and self.started_current is not None
                and self.current_fraction is not None
            ):
                partial = self.current_fraction * self.current_weight
            elif not self.finished and self.started_current is not None and self.done:
                speed = self.done_weight / elapsed
                spent = (time.monotonic() - self.started_current) * speed
                partial = min(spent, 0.6 * getattr(self, "current_weight", 1.0))
            fraction = max(
                0.0, min(1.0, fraction + partial / self.total_weight if self.total_weight else 0.0)
            )
            percent = 100.0 if self.finished else min(99.0, fraction * 100.0)
            remaining = 0.0
            # Compressed input consumption is measurable, but it does not predict
            # the cost of decoding a much larger nested member or indexing its rows.
            if fraction > 0.02 and not self.finished and self.current_fraction is None:
                remaining = max(0.0, elapsed * (1.0 - fraction) / fraction)
            organizing = self.stage == "organize" and self.organize_total > 0
            return dict(
                total=self.organize_total if organizing else self.total,
                done=self.organize_done if organizing else self.done,
                current=self.current,
                rows=self.rows,
                percent=round(percent, 1),
                elapsed=round(elapsed, 1),
                remaining=round(remaining, 1),
                phase=self.stage,
                finished=self.finished,
                organization_fraction=(self.organize_done + self.group_fraction)
                / max(1, self.organize_total),
                published_fraction=self.published_fraction,
            )


class Collection:
    # A folder import reads one export once, whatever path it was found under; a disk
    # collection must not: two partitions holding the same bytes are two pieces of
    # evidence, each with its own location, and the report would lose one of them.
    deduplicate_content = True
    # The Host reads everything it is given: what no reader owns is read as what it is (SQLite,
    # JSON, text) or listed in an inventory. The desktop keeps saying "no reader recognised it".
    read_everything = False

    def __init__(
        self,
        root,
        output,
        pack,
        settings=None,
        progress=lambda _: None,
        organization="files",
        _reopening=False,
        index_folder=None,
        delimiter=None,
        encoding="auto",
    ):
        if organization not in ("files", "artifacts", "combined"):
            raise ValueError("Organisation de collecte inconnue")
        self.sources = normalise_sources(root)
        self.root, self.output = common_root(self.sources), Path(output).resolve()
        # The common root is a display convenience, not the authority to read another file.
        self._source_folders = {
            item.resolve() for item in self.sources if item.is_dir() and not _directory_alias(item)
        }
        self._source_files = {
            item.parent.resolve() / item.name if _directory_alias(item) else item.resolve()
            for item in self.sources
            if not item.is_dir() or _directory_alias(item)
        }
        if not _reopening:
            missing = [str(item) for item in self.sources if not item.exists()]
            if missing:
                raise ValueError("Source not found: " + ", ".join(missing[:3]))
            for item in self.sources:
                # Only a folder source can swallow the output: walking it would read the
                # collection into itself. A loose file selected beside the case is normal.
                if not item.is_dir():
                    if self.output == item.resolve():
                        raise ValueError("The working folder cannot be the source itself")
                    continue
                folder = item.resolve()
                if self.output == folder or folder in self.output.parents:
                    raise ValueError("Choisissez un dossier de travail hors de la collecte source")
        self.pack, self.settings = pack, settings
        # The CSV options the analyst chose before the import (None and 'auto'
        # keep the reader's own detection). They only reach the native CSV path.
        self.delimiter, self.encoding = delimiter, encoding
        self.emit_text = progress
        self.request_archive_password = None
        self.progress_state = CollectionProgress()
        self.ready = lambda documents: None
        self.on_verified_source = None
        # A workspace can prepare the default analysis view while its writer
        # is still open. The callback must not publish or alter evidence.
        self.prepare_analysis = lambda case, document: None
        self.analysis_committed = lambda document: None
        self._native_prepared = {}
        self._fresh_archive_roots = {}
        self._last_checkpoint = 0
        self._checkpoint_interval = 1.0
        self._case_lock = threading.Lock()
        self._parser_pool_lock = threading.Lock()
        self._file_budget = ContextVar("collection_file_budget", default=None)
        # Per-file budgets may grow on a retry. Reserve them collectively so
        # eight wide imports cannot each claim half the machine's memory.
        configured = (settings or Settings()).memory_mb
        self._import_memory_limit = min(16384, max(configured, 64, available_memory_mb() // 2))
        self._import_memory_used = 0
        self._import_memory_ready = threading.Condition()
        self._active_case = None
        self._cases = set()
        self.journal = ImportJournal(self.output / "journal.jsonl")
        # What this case already imported, keyed by the evidence digest. A digest
        # this operation wrote itself is not a duplicate, or a resume would refuse
        # to redo the file it just lost.
        self.index_folder = Path(index_folder) if index_folder else None
        self.known = {}
        if self.index_folder is not None:
            self.known = {
                digest: record
                for digest, record in load_index(self.index_folder).items()
                if str(record.get("collection", "")) != str(self.output)
            }
        self._seen = {}

        self._similar = {}
        self._seen_lock = threading.Lock()
        self._seen_ready = threading.Condition(self._seen_lock)
        self._active_reads = set()
        self.report = dict(
            format="fireblade-collection",
            version=1,
            source=str(self.root),
            sources=[str(item) for item in self.sources],
            output=str(self.output),
            organization=organization,
            status="pending",
            files=[],
            documents=[],
            detection=None,
        )
        manifest = Path(self.pack.root) / "manifest.json"
        if manifest.is_file():
            self.report["toolchain"] = json.loads(manifest.read_text(encoding="utf-8"))

    @classmethod
    def reopen(
        cls, output, pack, settings=None, progress=lambda _: None, index_folder=None, *, report=None
    ):
        output = Path(output).resolve()
        # A caller under its case gate may already own the decoded committed
        # receipt. Reuse it rather than parsing a huge report again.
        data = (
            report
            if report is not None
            else json.loads((output / "collection.json").read_text(encoding="utf-8"))
        )
        settle_empty_runs(data)
        if data.get("format") != "fireblade-collection" or data.get("version") != 1:
            raise ValueError("Dossier de travail Fireblade invalide")
        for entry in data.get("files", []):
            _settle_cancelled_reader(entry)
        options = data.get("read_options", {})
        instance = cls(
            data.get("sources") or data["source"],
            output,
            pack,
            settings,
            progress,
            _reopening=True,
            index_folder=index_folder,
            delimiter=options.get("delimiter"),
            encoding=options.get("encoding", "auto"),
        )
        instance.read_everything = options.get("read_everything", instance.read_everything)
        instance.report = data
        instance._extracted = {
            entry["path"]: entry["label"]
            for entry in data.get("files", [])
            if entry.get("container") and entry.get("label") and entry.get("path")
        }
        instance.report.setdefault("sources", [str(item) for item in instance.sources])
        return instance

    def event(self, kind, **fields):
        """One line in the operation's journal, and its own failure in the report."""
        record = self.journal.event(kind, **fields)
        if self.journal.error and self.report.get("journal_error") != self.journal.error:
            # A journal that cannot be written may not fail the import, and may not
            # pass for a complete record either.
            self.report["journal_error"] = self.journal.error
        return record

    def summary(self):
        """Counts the table and the report can both quote: one field, one number."""
        counts = {}
        for entry in self.report["files"]:
            key = str(entry.get("status", "pending"))
            counts[key] = counts.get(key, 0) + 1
        return dict(
            files=len(self.report["files"]), analyses=len(self.report["documents"]), **counts
        )

    def save(self):
        started = time.monotonic()
        settle_empty_runs(self.report)
        self.report["summary"] = self.summary()
        session = self.output / "collection.fireblade-session"
        if self.report["documents"]:
            try:
                atomic_json(
                    session, collection_session_payload(self.report["documents"]), session=True
                )
            except sessions.SessionMetadataTooLarge as exc:
                self.report["session_error"] = str(exc)
                if self.report["status"] == "complete":
                    self.report["status"] = "partial"
                session.unlink(missing_ok=True)
            else:
                self.report.pop("session_error", None)
        else:
            session.unlink(missing_ok=True)
            self.report.pop("session_error", None)
        # Reopen uses the report as the commit marker for the session.
        atomic_json(self.output / "collection.json", self.report)
        self._last_checkpoint = time.monotonic()
        # Measure the checkpoint itself, and throttle repeated full snapshots
        # on large inventories. Explicit completion/cancellation still saves.
        self._checkpoint_interval = max(1.0, min(10.0, 8 * (self._last_checkpoint - started)))

    def _finish_import(self, **fields):
        """Only committed receipts can enter the duplicate index or close the journal."""
        try:
            self.save()
            journal_error = self.journal.error
            self.record_index()
            self.event(
                "operation.finished",
                status=self.report["status"],
                files=len(self.report["files"]),
                analyses=len(self.report["documents"]),
                journal_error=self.journal.error or None,
                **fields,
            )
            if self.journal.error != journal_error:
                self.save()
        except OSError as exc:
            self.report["status"] = "error"
            self.event("operation.failed", reason=str(exc), **fields)
            raise
        finally:
            pool = getattr(self, "_parse_pool", None)
            if pool is not None:
                pool.close()
                self._parse_pool = None

    def import_result(
        self, csv, kind, view=None, register=True, evidence=None, *, source_fingerprint=None
    ):
        check_cancel()
        # A reopened collection can adopt a different resource preference.
        # Never wait forever for a reservation bigger than its old ceiling.
        configured = (self.settings or Settings()).memory_mb
        with self._import_memory_ready:
            if configured > self._import_memory_limit:
                self._import_memory_limit = configured
                self._import_memory_ready.notify_all()
        # Fireblade must read a folder whatever the machine: a collection running out
        # of memory is a budget problem, not a reason to fail. Each attempt raises the
        # budget (x4, at least +256 MB) up to half the physical RAM, then leans on the
        # bounded row-by-row path, which survives a file far larger than memory.
        budget, attempt = (
            fit_budget_to_file(
                self._file_budget.get() or self.settings or Settings(),
                csv,
                self.progress,
                ceiling_mb=self._import_memory_limit,
            ),
            0,
        )
        while True:
            try:
                with self._reserve_import_memory(budget.memory_mb):
                    if source_fingerprint is not None:
                        return self._import_once(
                            csv,
                            kind,
                            view,
                            register,
                            budget,
                            evidence,
                            source_fingerprint=source_fingerprint,
                        )
                    return self._import_once(csv, kind, view, register, budget, evidence)
            except (duckdb.OutOfMemoryException, MemoryError) as exc:
                bigger = grown_memory(budget.memory_mb, ceiling_mb=self._import_memory_limit)
                if not bigger:
                    raise
                attempt += 1
                budget = replace(budget, memory_mb=bigger) if budget else Settings(memory_mb=bigger)
                self.progress("Not enough memory: retrying with %d MB…" % bigger)
                # The retry is part of the operation's record: a run that needed three
                # attempts is not the same run as one that needed none.
                self.event(
                    "import.retry",
                    file=Path(csv).name,
                    attempt=attempt,
                    memory_mb=bigger,
                    error=str(exc)[:200],
                )

    @contextmanager
    def _reserve_import_memory(self, amount):
        """An import's full effective memory budget, including retries."""
        with self._import_memory_ready:
            while self._import_memory_used + amount > self._import_memory_limit:
                check_cancel()
                self._import_memory_ready.wait(0.1)
            check_cancel()
            self._import_memory_used += amount
        try:
            yield
        finally:
            with self._import_memory_ready:
                self._import_memory_used -= amount
                self._import_memory_ready.notify_all()

    def _import_once(
        self, csv, kind, view, register, budget, evidence=None, *, source_fingerprint=None
    ):
        from fireblade.core.analysis_storage import supports_small_database
        from fireblade.core.small_grid_cache import store_rows

        target = self.output / "analyses" / (uuid.uuid4().hex + ".timeline")
        # Native and generated tables can share the same bounded staged writer.
        # The private, newly allocated file needs only one connection and keeps
        # exclusive publication even when a collection generates many tables.
        small = Path(csv).stat().st_size <= 256 * 1024 and supports_small_database(target.parent)
        with ExitStack() as writer:
            if small:
                case = writer.enter_context(Case.small_collection_writer(target, budget))
            else:
                if os.path.lexists(target) or os.path.lexists(str(target) + ".wal"):
                    raise FileExistsError(target)
                case = Case(target, settings=budget)
                writer.callback(case.close)
            try:
                document, layout_rows = self._load_analysis_output(
                    case, target, csv, kind, view, evidence, source_fingerprint
                )
            except BaseException:
                if not small:
                    writer.close()
                    target.unlink(missing_ok=True)
                raise
        if register:
            self.report["documents"].append(document)
        store_rows(self, document, layout_rows)
        self.analysis_committed(document)
        return str(target) if register else document

    def _load_analysis_output(self, case, target, csv, kind, view, evidence, source_fingerprint):
        from fireblade.core.small_grid_cache import capture_rows

        with self._case_lock:
            self._active_case = case
            self._cases.add(case)
        try:
            self.progress("Chargement Fireblade : " + Path(csv).name)
            provenance = None
            if evidence:
                provenance = dict(evidence)
                if kind != "native" or provenance.get("path"):
                    provenance["working_path"] = str(csv)
            # Every actual parser emits its own UTF-8 comma-delimited table.
            # Only a native source CSV should inherit the analyst's requested
            # source delimiter/encoding. Otherwise a mixed folder can corrupt
            # an external reader's correctly produced rows.
            generated_csv = kind != "native"
            options = {"source_fingerprint": source_fingerprint} if source_fingerprint else {}
            case.import_csv(
                csv,
                delimiter="," if generated_csv else self.delimiter,
                encoding="utf-8" if generated_csv else self.encoding,
                progress=self.progress,
                provenance=provenance,
                **options,
            )
            view = view or View()
            # Counted on the connection that just wrote the file: opening the analysis
            # again in read-only is what collided with the workspace (DuckDB refuses two
            # connections with different configurations) while a progressive import was
            # already publishing documents to the grid.
            written = int(case.db.execute("SELECT count(*) FROM events").fetchone()[0])
            expected = int((case.info or {}).get("rows") or 0)
            verdict = dict(
                status="ok" if written == expected else "mismatch", rows=written, expected=expected
            )
            if verdict["status"] != "ok":
                verdict["reason"] = f"{written} rows written, {expected} read from the source"
            document = dict(
                path=str(target),
                source=case.info,
                view=json.loads(view.to_json()),
                header="",
                verification=verdict,
            )
            self.prepare_analysis(case, document)
            layout_rows = capture_rows(case, document)
            return document, layout_rows
        finally:
            with self._case_lock:
                self._active_case = None
                self._cases.discard(case)

    def interrupt(self):
        with self._case_lock:
            # A collection may now parse several files at once: interrupt all of them.
            for case in list(self._cases):
                case.interrupt()

    def entry_for(self, path):
        """The report entry of one file, created when the collection never saw it."""
        wanted = os.path.normcase(str(Path(path)))
        for entry in self.report["files"]:
            if os.path.normcase(str(entry.get("path", ""))) == wanted:
                return entry
        entry = dict(path=str(path), status="unsupported", tools=[])
        self.report["files"].append(entry)
        return entry

    def analyse_single(self, path, reader="text", *, encoding=None):
        """Read one file with a chosen reader, at the examiner's request.

        The collection does not guess twice. A file whose format was not recognised
        stays unread until somebody asks for it, and the request is written into the
        report next to the hash it was made on, so the decision can be reviewed and
        the outcome reproduced. The source is read, never modified.
        """
        if reader not in ("text", "html", "csv", "pdf", "sqlite"):
            raise ValueError("Lecteur inconnu : " + str(reader))
        if encoding and reader in ("pdf", "sqlite"):
            raise ValueError("This format has its own encoding; select a text or CSV reader.")
        path = Path(path).resolve()
        if not path.is_file():
            raise ValueError("Fichier introuvable : " + str(path))
        entry = self.entry_for(path)
        if entry.get("status") == "deleted":
            raise ValueError("Fichier supprimé du bilan : " + str(path))
        _remember_evidence_times(path, entry)
        digest = sha256(path)
        if entry.get("sha256") and entry["sha256"] != digest:
            raise ValueError("Le fichier a changé depuis la collecte ; analyse refusée")
        entry["sha256"] = digest
        companions = None
        if reader == "sqlite":
            from fireblade.core import generic_files

            if generic_files.classify(path) != "sqlite":
                raise ValueError("The selected file is not a SQLite database.")
            companions = _companion_digests(path)
            if "companions" in entry and entry["companions"] != companions:
                raise ValueError("The SQLite source companions changed since collection.")
            entry["companions"] = companions
        # The tool name is what the report shows: two reads of one file must not look
        # like the same reader twice.
        tool = {
            "text": "TextReader",
            "html": "HTMLPage",
            "csv": "native",
            "pdf": "PDFReader",
            "sqlite": "SQLiteTables",
        }[reader]
        run = dict(tool=tool, status="running", outputs=[], reader=reader)
        if encoding:
            run["encoding"] = encoding
        entry.setdefault("runs", []).append(run)
        folder = self.output / "results" / uuid.uuid4().hex
        folder.mkdir(parents=True, exist_ok=True)
        previous_encoding = self.encoding
        pending_documents = []
        pending_outputs = []
        published = False
        reader_outputs = {}
        try:
            if reader == "csv":
                if encoding:
                    self.encoding = encoding
                csvs = [path]
            elif reader == "pdf":
                from fireblade.core import pdfreader

                if not pdfreader.available():
                    raise ValueError("Lecteur PDF indisponible : installez l’extension pypdf")
                target = folder / (uuid.uuid4().hex + ".csv")
                result = pdfreader.write_csv(path, target)
                run["pdf"] = result
                run["warnings"] = result["warnings"]
                entry["tools"] = sorted(set(entry.get("tools", [])) | {tool})
                if result["status"] in ("scanned", "encrypted", "unreadable", "empty"):
                    # Not a failure of the tool: what the file is, written as the reason.
                    reason = {
                        "scanned": "PDF sans couche texte : un scan ne se lit pas sans OCR",
                        "encrypted": "PDF chiffré : la couche texte demande un mot de passe",
                        "unreadable": "PDF illisible : "
                        + (result["warnings"][0] if result["warnings"] else "aucune page décodée"),
                        "empty": "PDF sans page",
                    }[result["status"]]
                    run.update(status="no_output", error=reason)
                    entry.update(status="no_output", error=reason)
                    return entry
                if not result["rows"]:
                    raise ValueError("Aucune ligne lisible dans ce fichier")
                csvs = [target]
            elif reader == "sqlite":
                from fireblade.core import generic_files

                result = generic_files.parse(path, folder, self.progress, kind="sqlite")
                run["files"] = result
                run["warnings"] = result["warnings"]
                reader_outputs = {item["csv"]: item for item in result["outputs"]}
                csvs = [Path(item["csv"]) for item in result["outputs"]]
                if not csvs:
                    run.update(status="no_output", reason="No readable SQLite table records.")
                    entry.update(status="attention", reason=entry_reason(entry))
                    return entry
            else:
                from fireblade.core import textreader

                target = folder / (uuid.uuid4().hex + ".csv")
                # "text" leaves the decision to the bytes: a binary file stays refused.
                result = textreader.write_csv(
                    path, target, kind="html" if reader == "html" else None, encoding=encoding
                )
                run["textreader"] = result
                if not result["rows"]:
                    raise ValueError("Aucune ligne lisible dans ce fichier")
                if result["truncated"]:
                    run["warnings"] = [
                        translate("Fichier lu en partie : {} lignes, sur {} octets").format(
                            result["rows"], result["size"]
                        )
                    ]
                csvs = [target]
            for csv_path in csvs:
                check_cancel()
                evidence = (
                    None
                    if reader == "csv"
                    else dict(
                        path=str(path),
                        size=path.stat().st_size,
                        sha256=entry.get("sha256", ""),
                        label=self.label_for(path),
                        artifact=filesystem_display(path),
                        parser=tool,
                    )
                )
                evidence = dict(evidence or {}, **_receipt_times(entry))
                if encoding:
                    # Keep the original analysis/annotations and give this interpretation
                    # its own identity; the source fingerprint still describes the evidence.
                    evidence = dict(evidence or {}, encoding_override=encoding)
                if reader == "sqlite":
                    metadata = reader_outputs[str(csv_path)]
                    evidence.update(
                        reader_table=metadata["table"],
                        reader_table_count=len(reader_outputs),
                        label=f"{self.label_for(path)} — raw table {metadata['table']}",
                        companions=companions,
                    )
                document = self.import_result(csv_path, tool, register=False, evidence=evidence)
                expected = reader_outputs.get(str(csv_path), {}).get("rows")
                if expected is not None and document["verification"]["rows"] != expected:
                    pending_documents.append(document)
                    raise ValueError("Selected reader and index disagree on the record count.")
                pending_documents.append(document)
                pending_outputs.append(dict(csv=str(csv_path), analysis=document["path"]))
            # A generated CSV describes the original evidence, not only its
            # own temporary bytes. Check the original after the selected
            # reader and index have finished, before exposing any new grid.
            if sha256(path) != digest:
                raise ValueError("Source changed during the selected reader operation.")
            if companions is not None and _companion_digests(path) != companions:
                raise ValueError(
                    "The SQLite source companions changed during the selected reading."
                )
            self.report["documents"].extend(pending_documents)
            run["outputs"] = pending_outputs
            published = True
            run["status"] = "complete_with_warnings" if run.get("warnings") else "complete"
        except OperationCancelled:
            run.update(status="cancelled", reason="Selected reader operation stopped.")
            entry["status"] = "cancelled"
            _settle_cancelled_reader(entry)
            raise
        except Exception as exc:
            run.update(status="error", error=str(exc))
            entry.update(status="error", error=str(exc), reason=str(exc))
        else:
            entry["tools"] = sorted(set(entry.get("tools", [])) | {tool})
            entry.pop("error", None)
            healthy = all(item["status"] == "complete" for item in entry.get("runs", []))
            entry["status"] = "complete" if healthy else "attention"
            if not healthy:
                entry["reason"] = entry_reason(entry)
            elif reader == "sqlite" and entry.get("reader_scope") == "mapped-sqlite":
                entry["reason"] = "Mapped records and raw SQLite tables are available."
            else:
                entry.pop("reason", None)
        finally:
            self.encoding = previous_encoding
            if not published:
                # These are exclusively new, unregistered derived analyses.
                # Retain the original evidence and all older verified grids.
                for document in pending_documents:
                    Path(document["path"]).unlink(missing_ok=True)
            self.save()
        return entry

    def label_for(self, source):
        """The shortest name that still tells two analysed logs apart."""
        extracted = getattr(self, "_extracted", {})
        if str(source) in extracted:
            return filesystem_display(extracted[str(source)])
        # This is a label, not an authorization check. Sources from the
        # walker are already absolute. Resolving every component on disk twice
        # per file (and again for every progress message) made merely naming
        # 100,000 files expensive. _read_entry still resolves and validates
        # the actual input independently before reading its bytes.
        absolute = Path(os.path.abspath(source))
        try:
            return filesystem_display(absolute.relative_to(self.root).as_posix())
        except ValueError:
            return filesystem_display(absolute.as_posix())

    def prepare_output(self):
        self.output.mkdir(parents=True, exist_ok=False)

    def walk_sources(self, on_error):
        return os.walk(self.root, followlinks=False, onerror=on_error)

    def walk_roots(self, on_error):
        """One walker per source folder, in the order the examiner chose them.

        Separate from walk_sources because a disk collection walks a volume it
        discovers itself, while a folder import walks what was selected.
        """
        return [
            os.walk(folder, followlinks=False, onerror=on_error)
            for folder in self.sources
            if not _directory_alias(folder) and folder.is_dir()
        ]

    def inventorize(self, on_error):
        """Every selected file and folder, one row each, in the examiner's order."""
        pending = []
        directories = (
            self.report.setdefault("directories", []) if "disk" not in self.report else None
        )
        if directories is not None:
            directories.clear()
        for source in self.sources:
            check_cancel()
            try:
                source.lstat()
            except OSError as exc:
                on_error(exc)
                continue
            if _directory_alias(source) or source.is_file():
                # A file chosen on its own is a source like a folder is; it is not
                # skipped because its parent was not selected.
                entry = dict(path=str(source), status="pending", tools=[], origin="file")
                self.report["files"].append(entry)
                pending.append((source, entry))

        def folder_error(error):
            if directories is not None and getattr(error, "filename", None):
                directories.append(str(error.filename))
            on_error(error)

        for walker in self.walk_roots(folder_error):
            for directory, dirs, names in walker:
                if directories is not None:
                    directories.append(str(directory))
                # Preserve merged row positions across filesystems and worker counts.
                dirs.sort()
                for name in list(dirs):
                    path = Path(directory) / name
                    if _directory_alias(path):
                        dirs.remove(name)
                        if path.is_symlink() and catscale.recognized(path):
                            entry = dict(path=str(path), status="pending", tools=[])
                            self.report["files"].append(entry)
                            pending.append((path, entry))
                            continue
                        entry = dict(
                            path=str(path),
                            status="skipped",
                            kind="directory",
                            error="Lien de dossier non suivi",
                            tools=[],
                        )
                        self.report["files"].append(entry)
                        self.event(
                            "file.done",
                            path=str(path),
                            status="skipped",
                            reason="Lien de dossier non suivi",
                        )
                for name in sorted(names):
                    check_cancel()
                    source = Path(directory) / name
                    entry = dict(path=str(source), status="pending", tools=[])
                    self.report["files"].append(entry)
                    pending.append((source, entry))
        previous = getattr(self, "_inventory_previous", {})
        if previous:
            for entry in self.report["files"]:
                entry.update(previous.get(entry["path"], {}))
            present = {entry["path"] for entry in self.report["files"]}
            for path, fingerprint in previous.items():
                if path not in present:
                    self.report["files"].append(
                        dict(
                            path=path,
                            tools=[],
                            status="error",
                            reason="Source no longer present.",
                            **fingerprint,
                        )
                    )
        return self.open_archives(pending)

    def _read_archive(self, source, where, label, budget, entry):
        from fireblade.core import archives, external_archives

        volumes = external_archives.volume_paths(source) or (source,)
        before_volumes = {part: part.stat() for part in volumes}
        before = source.stat()
        expected_digest = entry.get("sha256")
        expected_companions = entry.get("companions")
        if not entry.get("container") and not expected_digest:
            _remember_evidence_times(source, entry)
            entry.setdefault("size", before.st_size)
        member_times = {}
        directories = []
        try:
            digest = sha256(source)
            if expected_digest and digest != expected_digest:
                raise ValueError("The recorded archive source changed before decoding.")
            companions = (
                {str(part): (digest if part == source else sha256(part)) for part in volumes}
                if len(volumes) > 1
                else {}
            )
            if expected_companions is not None and expected_companions != companions:
                raise ValueError("The recorded archive volumes changed before decoding.")
            entry["sha256"] = digest
            if companions:
                entry["companions"] = companions

            def progress(done, total):
                count = f"{done}/{total}" if total is not None else str(done)
                self.progress(f"Extracting archive: {count} entries processed · {label}")

            files, problems = archives.extract(
                source,
                where,
                check_cancel,
                budget=budget,
                label=label,
                request_password=self.request_archive_password,
                member_times=member_times,
                directories=directories,
                progress=progress,
                workers=self.workers(),
            )
            if directories:
                entry["archive_directories"] = directories
            return files, problems, member_times
        finally:
            try:
                after = source.stat()
                unchanged = (
                    os.path.samestat(before, after)
                    and before.st_size == after.st_size
                    and before.st_mtime_ns == after.st_mtime_ns
                    and before.st_ctime_ns == after.st_ctime_ns
                )
                for part, initial in before_volumes.items():
                    current = part.stat()
                    unchanged &= (
                        os.path.samestat(initial, current)
                        and initial.st_size == current.st_size
                        and initial.st_mtime_ns == current.st_mtime_ns
                        and initial.st_ctime_ns == current.st_ctime_ns
                    )
            except OSError:
                unchanged = False
            if not unchanged:
                entry.pop("archive_directories", None)
                if expected_digest:
                    entry["sha256"] = expected_digest
                else:
                    entry.pop("size", None)
                    entry.pop("sha256", None)
                if expected_companions is not None:
                    entry["companions"] = expected_companions
                else:
                    entry.pop("companions", None)
                # The extractor opens each member exclusively and records only newly written files.
                for member in member_times:
                    member.unlink(missing_ok=True)
                check_cancel()
                raise ValueError("The archive changed during import.")

    def open_archives(self, pending):
        """Every archive met — a zip, a tar, a compressed tar, in a folder or in another archive — is
        opened into the collection's work folder and its members join the inventory. An archive another
        reader owns (a CatScale collection) stays whole."""
        from fireblade.core import archives, external_archives, generic_files

        queue, kept, number = deque(pending), [], 0
        planned = {str(Path(source).absolute()) for source, _ in pending}
        budget = archives.ExtractionBudget()
        extracted = getattr(self, "_extracted", None)
        if extracted is None:
            extracted = self._extracted = {}
        total, checked = len(pending), 0
        last_progress = time.monotonic()
        if total:
            self.progress(f"Checking archive signatures: 0/{total} files")
        samples = {}
        inventory_samples = {}
        max_samples = 65536

        def probe(source):
            observed, prefix = _read_archive_prefix(source)
            binary = None
            inventory_sample = None
            if self.read_everything and prefix is not None and len(samples) < max_samples:
                try:
                    if len(prefix) == observed.st_size and observed.st_ino:
                        inventory_sample = generic_files.inventory_sample(source, observed, prefix)
                        binary = inventory_sample is not None
                    else:
                        binary = generic_classify(source, head=prefix) in ("pe", "binary")
                except (OSError, ValueError):
                    pass  # A fresh routing read will report any classification error.
            return observed, prefix, binary, inventory_sample

        for source, entry, future in _probe_candidates(queue, self.workers(), probe):
            check_cancel()
            now = time.monotonic()
            if now - last_progress >= 0.5:
                self.progress(f"Checking archive signatures: {checked}/{total} files")
                last_progress = now
                check_cancel()
            checked += 1
            try:
                prefix = binary = None
                collector_family = None
                inventory_sample = None
                if future is None:
                    observed = source.lstat()
                else:
                    observed, prefix, binary, inventory_sample = future.result()
                    current = source.lstat()
                    # A queued observation must still describe the file at this path.
                    if (
                        not os.path.samestat(observed, current)
                        or observed.st_mode != current.st_mode
                        or observed.st_size != current.st_size
                        or observed.st_mtime_ns != current.st_mtime_ns
                        or observed.st_ctime_ns != current.st_ctime_ns
                    ):
                        observed, prefix, binary = current, None, None
                        inventory_sample = None
                link = stat_module.S_ISLNK(observed.st_mode)
                regular = stat_module.S_ISREG(observed.st_mode)
                if link or regular:
                    _remember_evidence_times(
                        source, entry, follow_symlinks=not link, observed=observed
                    )
                volumes = external_archives.volume_paths(source)
                if volumes and source != volumes[0] and str(volumes[0].absolute()) in planned:
                    entry.update(
                        status="companion",
                        kind="archive-volume",
                        reason="Archive volume associated with " + self.label_for(volumes[0]),
                        tools=[],
                        size=source.stat().st_size,
                        sha256=sha256(source),
                    )
                    continue
                depth = int(entry.get("archive_depth", 0))
                archive_kind = archives.archive_kind(source, prefix=prefix) if regular else None
                if not entry.get("container") and archive_kind:
                    entry["archive_name"] = source.name
                    entry["archive_receipt"] = uuid.uuid4().hex
                    entry["size"] = observed.st_size
                # An archive a reader already owns (a CatScale collection, the Linux log reader's own zips
                # and tars) stays whole: that reader opens it, nested members included.
                if not archive_kind:
                    if binary is not None and observed.st_ino and len(samples) < max_samples:
                        # Save the routing verdict and native-reader signature, never
                        # an archive-wide cache of 4 KiB input buffers. The next
                        # phase checks file identity again before using this sample.
                        samples[source] = (csv_chunks.file_identity(observed), prefix[:32], binary)
                        if inventory_sample is not None:
                            inventory_samples[source] = inventory_sample
                    kept.append((source, entry))
                    continue
                # Dedicated collection/log readers own their named archives.
                # Other containers retain per-member native dispatch while
                # carrying their collector family into the staging directory.
                if not volumes and archive_kind not in external_archives.KINDS:
                    readers = identify(source, prefix=prefix)
                    named_reader = archive_kind == archives.named_archive_kind(source) and any(
                        reader in ("CatScale", "LinuxLogs") for reader in readers
                    )
                    if named_reader:
                        kept.append((source, entry))
                        continue
                if catscale.recognized(source):
                    family = catscale.location(source)[0]
                    collector_family = next(
                        (key for key, title in catscale.FAMILIES.items() if title == family),
                        None,
                    )
            except OperationCancelled:
                raise
            except (OSError, ValueError, EOFError, tarfile.TarError, zipfile.BadZipFile) as exc:
                entry.update(status="error", reason=str(exc), error=str(exc))
                self.event("file.done", path=str(source), status="error", reason=str(exc))
                continue
            label = extracted.get(str(source)) or self.label_for(source)
            if depth >= archives.MAX_DEPTH:
                entry.update(
                    status="attention",
                    kind="archive",
                    reason="Archives nested too deep: not opened",
                    tools=[],
                )
                continue
            number += 1
            where = self.output / "extracted" / f"{number:04d}"
            fresh = not where.exists() and not where.is_symlink()
            self.progress("Opening the archive: " + label)
            try:
                if collector_family is not None:
                    base = where
                    where = base / "catscale_out" / collector_family
                    for directory in (base, base / "catscale_out", where):
                        if directory.is_symlink() or (
                            hasattr(directory, "is_junction") and directory.is_junction()
                        ):
                            raise ValueError("Linked archive staging directory refused")
                    if not resolved_directory_inside(where.resolve(), base.resolve()):
                        raise ValueError("Archive context lies outside its staging directory")
                files, problems, member_times = self._read_archive(
                    source, where, label, budget, entry
                )
            except (OSError, ValueError, EOFError, tarfile.TarError, zipfile.BadZipFile) as exc:
                entry.update(
                    status="attention",
                    kind="archive",
                    reason=f"The archive could not be opened: {exc}",
                    tools=[],
                )
                continue
            cautions = [
                str(problem) for problem in problems if isinstance(problem, archives.ArchiveCaution)
            ]
            refused = [
                problem for problem in problems if not isinstance(problem, archives.ArchiveCaution)
            ]
            member_problems = [
                {"path": problem.name, "reason": str(problem)}
                for problem in refused
                if isinstance(problem, archives.ArchiveMemberProblem)
            ]
            if member_problems:
                entry["archive_member_problems"] = member_problems
            entry.update(
                status="complete" if not refused else "attention",
                tools=[],
                kind="archive",
                reason=f"Archive opened: {len(files)} file(s)"
                + (
                    f"; {len(refused)} entry(ies) refused: " + " | ".join(refused[:3])
                    if refused
                    else ""
                )
                + ("; Integrity caution: " + " | ".join(cautions) if cautions else ""),
            )
            if fresh and files:
                # Only a successful extraction in this run authorizes its own directory.
                # Reopened receipts and pre-existing folders remain individual reads.
                self._fresh_archive_roots[where] = (str(source), frozenset(files))
            for member in sorted(files):
                inner = member.relative_to(where).as_posix()
                extracted[str(member)] = f"{label}!/{inner}"
                child = dict(
                    path=str(member),
                    status="pending",
                    tools=[],
                    container=str(source),
                    archive_member=inner,
                    label=f"{label}!/{inner}",
                    archive_depth=depth + 1,
                    collected=datetime.now(UTC).isoformat(),
                    **member_times[member],
                )
                self.report["files"].append(child)
                planned.add(str(member.absolute()))
                queue.append((member, child))
                total += 1
        if total:
            self.progress(f"Checking archive signatures: {checked}/{total} files")
        return self.inventory_unowned(kept, samples=samples, inventory_samples=inventory_samples)

    def inventory_unowned(self, pending, *, samples=None, inventory_samples=None):
        """The binaries no reader owns (executables, libraries, opaque data) are listed in one
        inventory — size, dates, SHA-256, PE header — instead of one analysis each."""
        from fireblade.core import generic_files

        check_cancel()
        companions = _selected_sqlite_companions(pending)

        def needs_inventory(source):
            check_cancel()
            if not self.read_everything or source in companions:
                return False
            # Do not open a symlink, directory or special file to inspect its contents.
            sample = samples.get(source) if samples else None
            if sample:
                try:
                    observed = source.lstat()
                except OSError:
                    pass
                else:
                    if (
                        stat_module.S_ISREG(observed.st_mode)
                        and csv_chunks.file_identity(observed) == sample[0]
                    ):
                        # Ownership can depend on a sibling added during discovery.
                        return not _identify_header(source, sample[1]) and sample[2]
            if source.is_symlink() or not source.is_file():
                return False
            with source.open("rb") as stream:
                magic = stream.read(32)
                if _identify_header(source, magic):
                    return False
                try:
                    prefix = magic + stream.read(4096 - len(magic))
                except OSError:
                    # The generic classifier treats an unreadable sample as binary.
                    return True
            return generic_files.classify(source, head=prefix) in ("pe", "binary")

        listed, rest = [], []
        workers = self.workers() if self.read_everything else 1
        if not self.read_everything and not companions:
            return list(pending)
        for source, entry, future in _probe_candidates(deque(pending), workers, needs_inventory):
            check_cancel()
            try:
                if source in companions:
                    owner, digest = companions[source]
                    if entry.get("sha256") and entry["sha256"] != digest:
                        raise ValueError("SQLite companion changed since collection.")
                    entry.update(
                        status="companion",
                        kind="sqlite-companion",
                        tools=[],
                        sha256=digest,
                        size=source.stat().st_size,
                        companion_of=str(owner),
                        reason="SQLite companion of " + self.label_for(owner),
                    )
                    self.event(
                        "file.done", path=str(source), status="companion", reason=entry["reason"]
                    )
                    continue
                include = future.result() if future is not None else needs_inventory(source)
                if include:
                    listed.append((source, entry))
                else:
                    rest.append((source, entry))
            except OperationCancelled:
                raise
            except (OSError, ValueError) as exc:
                entry.update(status="error", reason=str(exc), error=str(exc))
                self.event("file.done", path=str(source), status="error", reason=str(exc))
        if not listed:
            return rest
        folder = self.output / "results" / "inventory"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / "Files inventory.csv"
        self.progress(f"Listing {len(listed)} binary file(s)")
        by_source = dict(listed)
        listed_count = 0
        listed_bytes = 0
        last_progress = time.monotonic()

        def inventory_receipt(source, row):
            nonlocal listed_count, listed_bytes, last_progress
            entry = by_source[source]
            if entry.get("sha256") and row.get("SHA-256") not in (None, entry["sha256"]):
                # A replay is not a new acquisition. Retain the recorded hash
                # and emit only the diagnostic, not claims about different bytes.
                row.clear()
                row.update(
                    Path=str(source), Name=source.name, Note="Source changed since collection."
                )
            if not row.get("SHA-256"):
                reason = row.get("Note") or "File inventory could not read this file"
                entry.update(
                    status="error",
                    tools=["Inventory"],
                    kind="inventory",
                    reason=reason,
                    error=reason,
                )
            else:
                entry.update(
                    status="complete",
                    tools=["Inventory"],
                    kind="inventory",
                    size=int(row["Size"]),
                    sha256=row["SHA-256"],
                    reason="Listed in the files inventory (size, dates, SHA-256, PE header)",
                )
            self.event(
                "file.done", path=str(source), status=entry["status"], reason=entry["reason"]
            )
            listed_count += 1
            if row.get("SHA-256"):
                listed_bytes += int(entry.get("size") or 0)
            now = time.monotonic()
            if listed_count == len(listed) or now - last_progress >= 0.5:
                self.progress(
                    f"Listing binary files: {listed_count}/{len(listed)} · "
                    f"{listed_bytes:,} bytes checked"
                )
                last_progress = now

        temporary = folder / (uuid.uuid4().hex + ".partial")
        try:
            generic_files.write_inventory(
                [source for source, _entry in listed],
                temporary,
                label=self.label_for,
                check=check_cancel,
                archive_entries={
                    source: entry for source, entry in listed if entry.get("container")
                },
                evidence_entries={source: entry for source, entry in listed},
                on_row=inventory_receipt,
                workers=self.workers(),
                samples=inventory_samples,
            )
            check_cancel()
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        child = dict(
            path=str(target),
            status="pending",
            tools=[],
            family="Files inventory",
            generated=True,
        )
        self.report["files"].append(child)
        rest.append((target, child))
        return rest

    def publish_results(self, start, entry):
        """Hook for immutable, closed results after source integrity checks."""
        if entry["status"] not in ("complete", "attention"):
            del self.report["documents"][start:]
            return
        if self.report["organization"] == "files":
            self.ready(copy.deepcopy(self.report["documents"][start:]))

    def parse_linux(self, source, output):
        """Read one Linux log in a child process, and never lose the ability to read it.

        A pool that cannot start (a frozen build without the flag, a machine out
        of processes) must cost speed, not the collection: the first failure falls
        back on this process for the rest of the run and says so once.
        """
        from fireblade.core import archives, linux_logs

        label = self.label_for(source)
        if self.request_archive_password and archives.archive_kind(source):
            # A member may need the analyst mid-stream. The process pool has no UI channel.
            return linux_logs.parse(
                source,
                output,
                self.progress,
                request_password=self.request_archive_password,
                label=label,
            )
        try:
            pool = self.parser_pool()
        except OSError as exc:
            self.progress("Reading in this process: " + str(exc))
            with self._parser_pool_lock:
                self._parse_pool_failed = True
            pool = None
        if pool is not None:
            # A failed worker may already have created CSVs. Retry in a fresh
            # folder, never over partial or previously completed evidence.
            attempt = output / ("pool-" + uuid.uuid4().hex)
            attempt.mkdir()
            try:
                from fireblade.core.linux_slices import plan, read_in_slices

                spans = plan(source, pool.size)
                if spans:
                    return read_in_slices(pool, source, attempt, spans, self.progress, label=label)
                return pool.run(source, attempt, label=label)
            except OperationCancelled:
                shutil.rmtree(attempt)
                raise
            except Exception as exc:
                shutil.rmtree(attempt)  # noqa: BLE001 - a speed path may not fail a collection
                self.progress("Reading in this process: " + str(exc))
                with self._parser_pool_lock:
                    # Other file workers may still be using this pool. The main
                    # collection closes it after all jobs have returned.
                    self._parse_pool_failed = True
        return linux_logs.parse(
            source,
            output,
            self.progress,
            request_password=self.request_archive_password,
            label=label,
        )

    def parser_pool(self):
        """The processes that read Linux logs, started on first use."""
        with self._parser_pool_lock:
            if getattr(self, "_parse_pool_failed", False):
                return None
            if getattr(self, "_parse_pool", None) is None:
                from fireblade.core.parse_pool import ParsePool

                self._parse_pool = ParsePool(self.workers()).start()
            return self._parse_pool

    def progress(self, text):
        """One message from a parser or the collection: shown, and counted."""
        self.progress_state.note(text)
        self.emit_text(text)

    def workers(self):
        """How many files at once: the effort level, one per thread, capped at eight.

        The parsers are external processes and the disk is shared, so past a handful
        of workers the run gets slower, not faster. Eight is the measured knee.
        """
        threads = int(getattr(self.settings, "threads", 0) or 0)
        if threads > 0:
            return max(1, min(threads, 8, os.cpu_count() or 1))
        memory_workers = max(1, getattr(self.settings, "memory_mb", 1024) // 128)
        return min(auto_threads(), memory_workers)

    def _parse_entry(self, source, entry):
        """One file, timed and journalled, whatever it decides.

        The wrapper is what makes the journal exhaustive: a file that is read, a
        file that is refused and a file whose reader dies all leave one line each,
        with the reason the row shows.
        """
        started = time.monotonic()
        self.event("file.started", path=str(source))
        try:
            documents = self._read_entry(source, entry)
        finally:
            self.event(
                "file.done",
                path=str(source),
                status=entry.get("status"),
                reason=(entry.get("reason") or entry.get("error") or "")[:400] or None,
                analyses=sum(len(run.get("outputs", [])) for run in entry.get("runs", [])),
                seconds=round(time.monotonic() - started, 3),
            )
        # A closed, source-verified grid can already be sampled privately while an
        # earlier reader is running. Durable receipts and ready() stay in merge order.
        preview = self.on_verified_source
        if preview is not None and documents and entry.get("status") in ("complete", "attention"):
            preview(documents)
        return documents

    def _run_native_reader(self, tool, source, output, run, digest, companions):
        try:
            scope = (
                _isolated_amcache_input(source, output, digest, companions)
                if tool == "AmcacheParser"
                else nullcontext(source)
            )
            with scope as parser_source, ExitStack() as temporary:
                if tool == "AmcacheParser":
                    run["input_scope"] = "isolated-source-and-companions"
                command = self.pack.arguments(tool, parser_source, output)
                if tool == "SrumECmd" and WINDOWS:
                    slot = command.index("--temp") + 1
                    if not _srum_scratch_fits(command[slot]):
                        owner = (
                            self.output if _srum_scratch_fits(self.output / "s-xxxxxxxx") else None
                        )
                        command[slot] = temporary.enter_context(
                            tempfile.TemporaryDirectory(prefix="s-", dir=owner)
                        )
                run["command"] = command
                execute(command, str(Path(self.pack.root) / tool), output / "parser.log")
        except OperationCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - a partial CSV is still evidence
            # A parser that dies after writing part of its CSV is not a file
            # with nothing in it: keep what it produced and say why.
            produced = sorted(output.rglob("*.csv"))
            if not produced:
                raise
            run["exit_error"] = str(exc)[:400]
            run["status"] = "complete_with_warnings"
        return sorted(output.rglob("*.csv"))

    def _read_entry(self, source, entry):
        """One file, from identity to its analyses. Returns the documents it produced.

        Written to run on a worker thread: it only touches the entry it was given, its
        own output folder, and returns its analyses instead of appending them, so the
        collection keeps file order whatever order the workers finish in.
        """
        documents = []
        identity = None
        verified = False

        def retire_unverified(status, reason):
            # These analysis files were created by this read, with register=False.
            # Keep the original source and earlier verified analyses untouched.
            if verified or not documents:
                return
            for document in documents:
                try:
                    Path(document["path"]).unlink(missing_ok=True)
                except OSError as exc:
                    self.progress(f"Could not retire unverified analysis: {exc}")
            documents.clear()
            for run in entry.get("runs", []):
                if run.get("outputs"):
                    run.update(status=status, outputs=[], reason=reason)
                    if status == "error":
                        run["error"] = reason

        check_cancel()
        self.progress("Collecte : " + self.label_for(source))
        try:
            observed = source.lstat()
            is_link = stat_module.S_ISLNK(observed.st_mode)
            absolute = source.parent.resolve() / source.name if is_link else source.resolve()
            inside = (
                absolute in self._source_files
                or any(parent in self._source_folders for parent in absolute.parents)
                or self.output in absolute.parents
            )
            if not inside or (is_link and not catscale.recognized(source)):
                entry.update(status="skipped", error="Lien de fichier non suivi")
                return documents
            if not is_link and not stat_module.S_ISREG(observed.st_mode):
                entry.update(
                    status="skipped", error="Fichier spécial non lu (socket, FIFO ou périphérique)"
                )
                return documents
            _remember_evidence_times(source, entry, follow_symlinks=not is_link, observed=observed)
            entry.setdefault("size", observed.st_size)
            link_target = os.readlink(source) if is_link else None
            if is_link:
                entry.update(kind="symlink", target=link_target)
            # Tiny unowned files can be identified, hashed and decoded from the
            # same acquisition. Always rehash the actual path before accepting it.
            snapshot = None
            if is_link:
                tools = ["CatScale"]
            elif self.read_everything and observed.st_size <= 128 * 1024:
                with source.open("rb") as stream:
                    head = stream.read(4096)
                    tools = _identify_header(source, head[:32])
                    if not tools:
                        snapshot = head + stream.read(max(0, observed.st_size - len(head)) + 1)
                        if len(snapshot) != observed.st_size:
                            raise ValueError("Source modifiée pendant le traitement")
            else:
                tools = identify(source)
            if self.read_everything and tools == ["LinuxLogs"]:
                from fireblade.core.generic_files import tabular_log

                if tabular_log(
                    source, observed.st_size, delimiter=self.delimiter, encoding=self.encoding
                ):
                    tools = ["Files"]
            if not tools and self.read_everything:
                tools = ["Files"]
            entry["tools"] = tools
            source_fingerprint = None
            if (
                tools == ["native"]
                and not entry.get("generated")
                and filesystem_display(source) == str(source)
            ):
                # The initial hash is needed by both de-duplication and the
                # CSV engine's strict-validation probe. Read these bytes once.
                source_fingerprint = csv_chunks.inspect_source(source, self.delimiter, check_cancel)
                digest = source_fingerprint.sha256
            elif snapshot is not None:
                digest = hashlib.sha256(snapshot).hexdigest()
            else:
                digest = (
                    hashlib.sha256(os.fsencode(link_target)).hexdigest()
                    if is_link
                    else sha256(source)
                )
            replay = bool(entry.get("sha256"))
            replay_companions = _verify_replay_source(entry, actual=digest)
            entry["sha256"] = digest
            if not tools:
                entry["status"] = "unsupported"
                entry["reason"] = "No reader recognised this file"
                return documents
            if tools == ["companion"]:
                entry.update(tools=[], status="companion", kind="registry_transaction_log")
                return documents
            if tools == ["orphan-registry-log"]:
                entry.update(
                    tools=[],
                    status="attention",
                    kind="registry_transaction_log",
                    reason="Registry transaction log (type 6). No matching adjacent primary hive was found.",
                )
                return documents
            header = snapshot[:32] if snapshot is not None else None
            companions = (
                replay_companions
                if replay
                else (None if is_link else _companion_digests(source, header=header))
            )
            if companions is not None:
                if "companions" in entry and entry["companions"] != companions:
                    raise ValueError("Companions changed since collection; reconstruction refused")
                entry["companions"] = companions
            entry["reader_settings"] = {
                "encoding": self.encoding or "auto",
                "delimiter": self.delimiter or "auto",
                "generic": (
                    tools == ["Files"]
                    or tools == ["SQLECmd"]
                    and self.read_everything
                    and not self.pack.available("SQLECmd")
                ),
            }
            generic_kind = None
            if entry["reader_settings"]["generic"]:
                from fireblade.core.textreader import STRUCTURED_SUFFIXES

                generic_kind = generic_classify(
                    source, head=snapshot[:4096] if snapshot is not None else None
                )
                kind = generic_kind
                if kind == "text":
                    entry["reader_settings"]["text_layout_version"] = 2
                    if source.suffix.casefold() in STRUCTURED_SUFFIXES:
                        kind = "structured-text"
                elif kind == "json":
                    # One physical JSON Lines value can itself be an array.
                    kind = "json-lines" if source.suffix.casefold() == ".jsonl" else "json-document"
                entry["reader_settings"]["kind"] = kind
            if self.deduplicate_content:
                candidate = _duplicate_key(entry)
                with self._seen_ready:
                    while candidate in self._active_reads:
                        self._seen_ready.wait(timeout=0.1)
                        check_cancel()
                    check_cancel()
                    self._active_reads.add(candidate)
                    identity = candidate
            if self.duplicate_of(entry):
                # A copy can itself have changed while waiting for another reader.
                if (
                    os.readlink(source) != link_target if is_link else sha256(source) != digest
                ) or (not is_link and _companion_digests(source, header=header) != companions):
                    raise ValueError("Source or companion changed before duplicate verification")
                return documents
            entry["runs"] = []
            for tool in tools:
                check_cancel()
                run = dict(tool=tool, status="running", outputs=[])
                entry["runs"].append(run)
                prepared = self._native_prepared.get(source)
                if prepared is not None and (
                    len(tools) != 1 or prepared.receipt.get("sha256") != digest
                ):
                    prepared = None
                output = prepared.output if prepared else self.output / "results" / uuid.uuid4().hex
                if not prepared:
                    output.mkdir()
                try:
                    reader_outputs = {}
                    import_kind = tool
                    if tool in ("WebCache", "SRUM"):
                        if tool == "WebCache":
                            from fireblade.core.webcache import parse
                        else:
                            from fireblade.core.srum import parse

                        result = parse(source, output, self.progress)
                        reader_outputs = {item["csv"]: item for item in result["outputs"]}
                        run["webcache"] = result
                        run["warnings"] = result["warnings"]
                        csvs = [Path(item["csv"]) for item in result["outputs"]]
                    elif tool == "Files" or (
                        tool == "SQLECmd"
                        and self.read_everything
                        and not self.pack.available("SQLECmd")
                        and generic_kind == "sqlite"
                    ):
                        from fireblade.core.generic_files import parse as parse_generic

                        result = parse_generic(
                            source,
                            output,
                            self.progress,
                            kind=generic_kind,
                            delimiter=self.delimiter,
                            encoding=self.encoding,
                            source_bytes=snapshot,
                        )
                        import_kind = "Files"
                        reader_outputs = {item["csv"]: item for item in result["outputs"]}
                        run["files"] = result
                        run["warnings"] = result["warnings"]
                        csvs = [Path(item["csv"]) for item in result["outputs"]]
                        if not csvs:
                            run["status"] = "no_output"
                            run["reason"] = (
                                "The reader produced no records; see warnings"
                                if run["warnings"]
                                else "The file holds no record"
                            )
                    elif tool in ("CatScale", "LinuxLogs"):
                        if tool == "LinuxLogs":
                            result = self.parse_linux(source, output)
                        else:
                            label = self.label_for(source)

                            def on_catscale_progress(fraction, rows, member, label=label):
                                # Leave the final share for indexing the reader's output.
                                self.progress_state.reading(label, fraction * 0.85, rows, member)
                                self.emit_text(f"Reading CatScale · {rows:,} rows · {member}")

                            result = catscale.parse(
                                source,
                                output,
                                label=entry.get("label"),
                                link_target=link_target,
                                request_password=self.request_archive_password,
                                on_progress=on_catscale_progress,
                            )
                        run["linux_logs" if tool == "LinuxLogs" else "catscale"] = result
                        run["warnings"] = result["warnings"]
                        csvs = [Path(item["csv"]) for item in result["outputs"]]
                        reader_outputs = {item["csv"]: item for item in result["outputs"]}
                    elif tool == "native":
                        if entry.get("generated") or (
                            entry.get("family") == "Files inventory"
                            and source
                            == self.output / "results" / "inventory" / "Files inventory.csv"
                        ):
                            # The inventory was generated as UTF-8 comma CSV;
                            # source-file encoding/delimiter overrides do not apply.
                            import_kind = "Inventory"
                        if filesystem_display(source) != str(source):
                            # DuckDB takes a UTF-8 path. Use a private working copy,
                            # retaining the true source path/hash in provenance.
                            safe_copy = output / "native.csv"
                            shutil.copyfile(source, safe_copy)
                            if sha256(safe_copy) != entry["sha256"]:
                                raise ValueError("Source changed during working copy")
                            csvs = [safe_copy]
                        else:
                            csvs = [source]
                    else:
                        self.progress(tool + " : " + self.label_for(source))
                        if prepared:
                            # The directory read already routed this source's
                            # exact output records and validated reader counts.
                            # The normal per-file fingerprint, de-duplication,
                            # database import and final integrity gates still run.
                            run["command"] = prepared.command
                            run["batch"] = prepared.receipt
                            reader_outputs = {
                                path: {"rows": rows} for path, rows in prepared.rows.items()
                            }
                            csvs = list(prepared.csvs)
                        else:
                            csvs = self._run_native_reader(
                                tool, source, output, run, digest, companions
                            )
                        header_only = bool(csvs) and all(_empty_output(csv) for csv in csvs)
                        csvs = [csv for csv in csvs if not _empty_output(csv)]
                        if not csvs and not run.get("exit_error"):
                            from fireblade.core import generic_files

                            if self.read_everything and generic_files.classify(source) == "sqlite":
                                # SQLECmd has no map for this database: its tables are read as they are.
                                result = generic_files.parse(source, output, self.progress)
                                import_kind = "Files"
                                reader_outputs = {item["csv"]: item for item in result["outputs"]}
                                run["files"] = result
                                run["warnings"] = result["warnings"]
                                csvs = [Path(item["csv"]) for item in result["outputs"]]
                            if not csvs:
                                run["status"] = "no_output"
                                if tool == "EvtxECmd" and _evtx_empty_shape(source):
                                    tail = _engine_tail(output / "parser.log", 2000)
                                    if header_only or re.search(
                                        r"(?i)\b(?:no|0|zero)\s+(?:event\s+)?records\b", tail
                                    ):
                                        run["empty_verified"] = True
                                run["reason"] = _no_output_reason(
                                    source, verified_empty=run.get("empty_verified", False)
                                )
                    index_total = (
                        sum(item.get("rows", 0) for item in reader_outputs.values())
                        if tool == "CatScale"
                        else 0
                    )
                    indexed = 0
                    for csv in csvs:
                        # The provenance travels with the import: the parser CSV is
                        # read once, and no enriched copy is written beside it.
                        evidence = (
                            None
                            if tool == "native" and csv == source
                            else dict(
                                path=str(source),
                                size=source.stat(follow_symlinks=not is_link).st_size,
                                sha256=entry.get("sha256", ""),
                                label=self.label_for(source),
                                artifact=filesystem_display(source),
                                parser=import_kind,
                            )
                        )
                        evidence = dict(evidence or {}, **_receipt_times(entry))
                        if companions is not None:
                            evidence["companions"] = companions
                        if (
                            evidence is not None
                            and (run.get("files") or {}).get("kind") == "sqlite"
                            and str(csv) in reader_outputs
                        ):
                            table = reader_outputs[str(csv)]["table"]
                            evidence["reader_table"] = table
                            evidence["reader_table_count"] = len(reader_outputs)
                            if len(reader_outputs) > 1:
                                evidence["label"] = f"{self.label_for(source)} — {table}"
                        fingerprint = (
                            {"source_fingerprint": source_fingerprint}
                            if source_fingerprint and csv == source and import_kind == "native"
                            else {}
                        )
                        document = self.import_result(
                            csv, import_kind, register=False, evidence=evidence, **fingerprint
                        )
                        expected = reader_outputs.get(str(csv), {}).get("rows")
                        observed = document.get("verification", {}).get("rows")
                        if isinstance(expected, int) and observed != expected:
                            reason = f"{observed} rows written, {expected} emitted by the reader"
                            document["verification"] = dict(
                                status="mismatch", rows=observed, expected=expected, reason=reason
                            )
                            run.setdefault("warnings", []).append(reason)
                            run["verification_mismatch"] = True
                        if index_total:
                            indexed += reader_outputs[str(csv)].get("rows", 0)
                            self.progress_state.reading(
                                self.label_for(source),
                                0.85 + 0.15 * indexed / index_total,
                                indexed,
                                "Indexed " + csv.name,
                            )
                        documents.append(document)
                        run["outputs"].append(
                            dict(
                                csv=str(csv),
                                analysis=document["path"],
                                **(
                                    {"family": reader_outputs[str(csv)]["family"]}
                                    if tool in ("CatScale", "LinuxLogs")
                                    else (
                                        {"family": entry["family"]} if entry.get("family") else {}
                                    )
                                ),
                            )
                        )
                    if tool in ("SQLECmd", "WxTCmd") and import_kind == tool and csvs:
                        run["reader_scope"] = "mapped-sqlite"
                        run["reason"] = (
                            f"{tool} exported its mapped SQLite records. Tables and columns "
                            "outside that mapping are not represented; the original database "
                            "can be read separately as raw SQLite tables."
                        )
                        entry["reader_scope"] = "mapped-sqlite"
                    if (
                        tool == "CatScale"
                        and not any(catscale.unread_members(entry))
                        and not run.get("verification_mismatch")
                    ):
                        run["status"] = "complete"
                        if not csvs:
                            run["reason"] = "No records in this file or archive"
                    elif csvs:
                        run["status"] = (
                            "complete_with_warnings"
                            if run.get("warnings") or run.get("exit_error")
                            else "complete"
                        )
                    else:
                        if run["status"] == "running":
                            run.update(status="no_output", reason=_no_output_reason(source))
                    log = output / "parser.log"
                    if log.is_file():
                        warnings = []
                        with log.open(encoding="utf-8", errors="replace") as stream:
                            for line in stream:
                                if (
                                    re.search(
                                        r"(?i)(?:\bERR\]|\bWRN\]|failed to|error (?:processing|reading|loading)|could not|"
                                        r"\b[1-9][\d,]* problem\(s\) with pages or records were found and skipped)",
                                        line,
                                    )
                                    or (
                                        tool == "SrumECmd"
                                        and "was repaired with esentutl /p" in line.casefold()
                                    )
                                ) and len(warnings) < 100:
                                    warnings.append(line.strip())
                        if warnings:
                            run["warnings"] = [*run.get("warnings", []), *warnings]
                            if run.pop("empty_verified", False):
                                run["reason"] = _no_output_reason(source)
                            if csvs:
                                run["status"] = "complete_with_warnings"
                except OperationCancelled:
                    run["status"] = "cancelled"
                    raise
                except Exception as exc:
                    run.update(status="error", error=str(exc))
            if not is_link and _companion_digests(source, header=header) != companions:
                raise ValueError(
                    "Journal de transaction modifié pendant le traitement, ou compagnon de source modifié"
                )
            unchanged = (
                os.readlink(source) == link_target if is_link else sha256(source) == entry["sha256"]
            )
            if not unchanged:
                raise ValueError("Source modifiée pendant le traitement ; résultats à vérifier")
            verified = True
            entry["status"] = (
                "complete" if all(r["status"] == "complete" for r in entry["runs"]) else "attention"
            )
            if entry["status"] != "complete":
                entry["reason"] = entry_reason(entry)
            elif tools == ["CatScale"]:
                if documents:
                    entry.pop("reason", None)
                else:
                    entry["reason"] = entry_reason(entry)
            elif entry.get("reader_scope") == "mapped-sqlite":
                entry["reason"] = entry_reason(entry)
        except OperationCancelled:
            entry["status"] = "cancelled"
            retire_unverified("cancelled", "Read stopped before source verification.")
            raise
        except Exception as exc:
            entry.update(status="error", error=str(exc), reason=str(exc))
            retire_unverified("error", str(exc))
        finally:
            if identity is not None:
                with self._seen_ready:
                    if self._seen.get(identity) is entry and not _successful_read(entry):
                        self._seen.pop(identity, None)
                    self._active_reads.discard(identity)
                    self._seen_ready.notify_all()
        return documents

    def duplicate_of(self, entry):
        """Name the already-read copy of this content, and mark the row a duplicate.

        Two references to one export are one piece of evidence: reading it twice
        doubles the tabs and the analyst's reading time for nothing. The decision
        is taken on the source's SHA-256, and the row keeps the path of the copy
        that was read, so nothing disappears from the report.
        """
        digest = entry.get("sha256")
        if not digest or not self.deduplicate_content:
            return None
        path = str(entry.get("path", ""))
        signature = (Path(path).name.casefold(), entry.get("size"))
        key = _duplicate_key(entry)
        with self._seen_lock:
            # setdefault is the whole decision: the first row to arrive owns the
            # content, and a row that finds itself already registered is reading
            # its own file again (a resume), not a second copy of it.
            first = self._seen.setdefault(key, entry)
            twin = self._similar.get(signature)
            if twin is None:
                self._similar[signature] = (digest, path)
            elif twin[0] != digest:
                # Same name and same size, different content: the two files look alike and
                # are not the same. It is imported, and the row says what it resembles.
                entry["similar_to"] = twin[1]
        if first is not entry:
            reason = f"Same content as {self.label_for(first.get('path', path))} ; read once"
            entry.update(status="duplicate", reason=reason, duplicate_of=first.get("path"))
            self.event("file.duplicate", path=path, sha256=digest, duplicate_of=first.get("path"))
            return entry
        known = self.known.get(key if isinstance(key, str) else digest)
        if "reader_settings" in entry:
            if not (known and usable_index_receipt(known)):
                known = self._legacy_index_receipt(entry)
        elif known is None and entry.get("evtx_channel_scoped"):
            legacy = self.known.get(digest)
            if legacy and Path(str(legacy.get("path", ""))).name.casefold() == signature[0]:
                known = legacy
        # The index excludes this collection's own output, so a hit means another
        # import in this case already read this content — same path or a copy of it.
        if known and (entry.get("tools") != ["CatScale"] or known.get("path") == path):
            folder = Path(str(known.get("collection", ""))).name or "an earlier import"
            reason = f"Already imported from {known.get('path', '?')} ({folder})"
            entry.update(status="duplicate", reason=reason, duplicate_of=known.get("path"))
            self.event(
                "file.duplicate",
                path=path,
                sha256=digest,
                duplicate_of=known.get("path"),
                collection=str(known.get("collection", "")),
            )
            return entry
        return None

    def _legacy_index_receipt(self, entry):
        settings = entry["reader_settings"]
        if (
            settings["encoding"] != "auto"
            or settings["delimiter"] != "auto"
            or settings["generic"]
            or "companions" in entry
        ):
            return None
        key = _legacy_duplicate_key(entry)
        record = self.known.get(key if isinstance(key, str) else entry["sha256"])
        if not record and entry.get("evtx_channel_scoped"):
            record = self.known.get(entry["sha256"])
            if (
                record
                and Path(str(record.get("path", ""))).name.casefold()
                != Path(entry["path"]).name.casefold()
            ):
                record = None
        if not record or record.get("status") != "complete":
            return None
        try:
            previous = json.loads(
                (Path(record["collection"]) / "collection.json").read_text(encoding="utf-8")
            )
            if not isinstance(previous, dict) or not isinstance(previous.get("files"), list):
                return None
            for old in previous["files"]:
                if (
                    isinstance(old, dict)
                    and old.get("path") == record.get("path")
                    and old.get("sha256") == entry["sha256"]
                    and old.get("tools") == entry.get("tools")
                    and _successful_read(old)
                ):
                    return record
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        return None

    def safe_parse(self, source, entry):
        """One file's outcome, never the operation's.

        A bug in one reader used to unwind the merge loop and end a collection
        that had already read two thousand files. It now costs one row, with the
        reason, and the other files carry on.
        """
        try:
            return self._parse_entry(source, entry)
        except OperationCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - isolation is the point of this method
            message = (str(exc) or exc.__class__.__name__)[:400]
            entry.update(status="error", reason=message, error=message)
            self.event("file.crashed", path=str(source), reason=message)
            return []

    def record_index(self):
        """Remember what this operation read, so a later import can refuse it."""
        if self.index_folder is None:
            return 0
        records = {}
        for entry in self.report["files"]:
            if not entry.get("sha256") or not _successful_read(entry):
                continue
            # Existing reports without a recorded reader identity are not rewritten
            # as though a new complete read had taken place.
            if "reader_settings" not in entry:
                continue
            indexed = dict(entry)
            key = _duplicate_key(indexed)
            records[key] = dict(
                path=str(entry["path"]),
                import_path=str(entry["path"]),
                collection=str(self.output),
                status=entry["status"],
                sha256=entry["sha256"],
                analyses=[
                    item["analysis"] for run in entry["runs"] for item in run.get("outputs", [])
                ],
                empty_verified=all(run.get("empty_verified", False) for run in entry["runs"]),
            )
        try:
            added = update_index(self.index_folder, records)
        except OSError as exc:
            self.event("index.failed", reason=str(exc))
            return 0
        self.event("index.updated", added=added, files=len(records))
        return added

    def verify_documents(self):
        """Report what the import proved about every analysis it wrote.

        Each analysis was counted on the connection that wrote it, before that connection
        closed. Reopening it here is what broke the workspace: a progressive import
        publishes a document as soon as it exists, the grid opens it read-write, and a
        second read-only connection makes DuckDB refuse both. A document that carries no
        verdict (an older collection) is reported as unchecked, never re-read.
        """
        checked = broken = unchecked = 0
        for document in list(self.report["documents"]):
            check_cancel()
            verdict = document.get("verification") or {}
            if not verdict:
                verdict = dict(
                    status="unchecked", reason="imported before the verification existed"
                )
                document["verification"] = verdict
            if verdict.get("status") == "ok":
                checked += 1
            elif verdict.get("status") == "unchecked":
                unchecked += 1
            else:
                broken += 1
                self.event(
                    "analysis.broken", path=document.get("path"), reason=verdict.get("reason")
                )
        self.report["verification"] = dict(checked=checked, broken=broken, unchecked=unchecked)
        self.event("verification.done", checked=checked, broken=broken, unchecked=unchecked)
        return self.report["verification"]

    @staticmethod
    def _weight(entry):
        """A file's share of the import: its size, one point when the size is unknown."""
        try:
            return float(entry.get("size") or 1)
        except (TypeError, ValueError):
            return 1.0

    def _merge_repair(self, previous, entry, documents):
        """Keep live sibling grids and notes when rebuilding a missing output."""
        live = {doc["path"]: doc for doc in self.report["documents"]}

        def output_roles(record):
            roles = {}
            for run in record.get("runs", []):
                tables = {
                    item.get("csv"): item.get("table")
                    for item in (run.get("files") or {}).get("outputs", [])
                }
                for output in run.get("outputs", []):
                    csv = output.get("csv")
                    name = tables.get(csv) or (Path(csv).name if csv else None)
                    roles[output["analysis"]] = (
                        run["tool"],
                        run.get("reader"),
                        run.get("encoding"),
                        output.get("family"),
                        name,
                    )
            return roles

        historical = output_roles(previous)
        old_counts = Counter(historical.values())
        new_counts = Counter(output_roles(entry).values())
        unmatched = [
            role
            for path, role in historical.items()
            if path not in live and (not role[-1] or old_counts[role] != 1 or new_counts[role] != 1)
        ]
        if (
            unmatched
            or not documents
            or any(run.get("status") == "error" for run in entry.get("runs", []))
        ):
            # Failed or partial staging cannot replace the last receipt. Its
            # missing output references and selected readers are needed for retry.
            for document in documents:
                Path(document["path"]).unlink(missing_ok=True)
            reason = entry_reason(entry) or entry.get("error") or entry.get("reason")
            if unmatched:
                missing = ", ".join(f"{role[0]} ({role[-1] or '?'})" for role in unmatched[:3])
                reason = (
                    "The repair could not confirm all previous outputs: "
                    + missing
                    + (f". {reason}" if reason else "")
                )
            previous.update(
                status="attention", reason=reason or "The analysis could not be rebuilt."
            )
            return []
        incoming = {doc["path"]: doc for doc in documents}

        def identity(run, output, doc):
            source = doc["source"]
            return (
                run.get("reader"),
                run["tool"],
                output.get("family"),
                source.get("reader_table") or Path(output["csv"]).name,
                source.get("sha256"),
                tuple(source["headers"]),
                source["rows"],
            )

        retained = {}
        for run in previous.get("runs", []):
            for output in run.get("outputs", []):
                if doc := live.get(output.get("analysis")):
                    retained.setdefault(identity(run, output, doc), []).append(output)
        reused = set()
        for run in entry.get("runs", []):
            for index, output in enumerate(run.get("outputs", [])):
                if not (doc := incoming.get(output.get("analysis"))):
                    continue
                matches = retained.get(identity(run, output, doc), [])
                if len(matches) == 1 and matches[0]["analysis"] not in reused:
                    old = matches[0]
                    run["outputs"][index] = old
                    reused.add(old["analysis"])
                    del incoming[doc["path"]]
                    Path(doc["path"]).unlink(missing_ok=True)
        for run in previous.get("runs", []):
            # A selected additional reader or a failed repair can leave a
            # surviving analysis without a counterpart in this automatic read.
            remaining = [
                output
                for output in run.get("outputs", [])
                if output.get("analysis") in live and output["analysis"] not in reused
            ]
            if remaining:
                entry.setdefault("runs", []).append(dict(run, outputs=remaining))
        previous.clear()
        previous.update(entry)
        return list(incoming.values())

    def _merge(self, entry, documents):
        """Append one file's analyses, in file order, and publish them."""
        self.report["progress"] = self.progress_state.snapshot()
        previous = getattr(self, "_repair_entries", {}).get(entry["path"])
        if previous is not None:
            documents = self._merge_repair(previous, entry, documents)
        start = len(self.report["documents"])
        self.report["documents"].extend(documents)
        self.publish_results(start, entry)
        if time.monotonic() - self._last_checkpoint >= self._checkpoint_interval:
            self.save()

    def _run_entries(self, pending):
        """Parse every inventoried file, on one thread or on several.

        Files are independent — each has its own output folder and its own analysis —
        so the only shared state is the report, and it is written by this thread alone.
        """
        from fireblade.core import native_batches

        self._native_prepared.clear()
        plans = native_batches.plan(
            pending,
            self._source_folders,
            native_batches.qualified_tools(self.report.get("toolchain"))
            if self.deduplicate_content
            else set(),
            check_cancel,
            archive_roots=self._fresh_archive_roots,
        )
        workers = self.workers()
        early = _early_large_member(pending, self._fresh_archive_roots, plans, workers)
        self._fresh_archive_roots.clear()

        def prepare(source):
            if group := plans.pop(source, None):
                for member, _entry in group.members:
                    plans.pop(member, None)
                self._native_prepared.update(native_batches.prepare(self, group))

        if workers <= 1 or len(pending) < 2:
            for source, entry in pending:
                self.progress_state.begin(self.label_for(source), self._weight(entry))
                prepare(source)
                self._merge(entry, self.safe_parse(source, entry))
                self.progress_state.finish_current()
            return
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fireblade-parse") as pool:
            # The cancellation flag lives in a ContextVar, and a fresh thread starts
            # with an empty context: without this copy, a worker never sees the stop.
            import contextvars

            context = contextvars.copy_context()
            budget = self.settings or Settings()
            context.run(
                self._file_budget.set,
                replace(
                    budget,
                    threads=1,
                    memory_mb=max(64, budget.memory_mb // workers),
                ),
            )
            # Keep only a small window of private entries and futures in flight.
            # Submitting the full tree made even a 100,000-file inventory allocate
            # 100,000 futures, context copies and duplicate receipts up front.
            # A bounded lookahead still allows several small files to run while
            # the first large file is being parsed, without abandoning file order.
            entries = iter(pending)
            inflight = deque()

            def submit(source, entry):
                parsed = copy.deepcopy(entry)
                future = pool.submit(context.copy().run, self._parse_entry, source, parsed)
                return source, entry, parsed, future

            early_task = submit(*early) if early else None

            def schedule():
                nonlocal early_task
                for source, entry in entries:
                    if early_task is not None and source == early_task[0]:
                        # The task already occupies a slot. Put its result in its
                        # original position before consuming the next free slot.
                        inflight.append(early_task)
                        early_task = None
                        continue
                    prepare(source)
                    inflight.append(submit(source, entry))
                    break

            merged = 0
            try:
                for _ in range(workers * 4 - int(early_task is not None)):
                    schedule()
                while inflight:
                    # A worker sees the stop through its copied context, but a file that
                    # finished before the request never raises: before publishing the next
                    # one, this thread honours the stop itself. What is already merged stays.
                    if merged:
                        check_cancel()
                    source, entry, parsed, future = inflight[0]
                    self.progress_state.begin(self.label_for(source), self._weight(entry))
                    documents = self._future_documents(future, source, parsed)
                    inflight.popleft()
                    entry.update(parsed)
                    self._merge(entry, documents)
                    self.progress_state.finish_current()
                    merged += 1
                    schedule()
            except OperationCancelled:
                if early_task is not None:
                    # This member lies beyond the current window and follows
                    # every entry already queued, including during cancellation.
                    inflight.append(early_task)
                for _source, _entry, _parsed, future in inflight:
                    future.cancel()
                # A cancelled collection keeps what it had already finished: the files
                # that completed are published, in file order, before the stop is reported.
                for source, entry, parsed, future in inflight:
                    if future.cancelled():
                        continue
                    try:
                        documents = self._future_documents(future, source, parsed)
                    except OperationCancelled:
                        # Keep the source identity even when the worker stopped before
                        # indexing. Replay must compare against the original acquisition.
                        entry.update(parsed, status="cancelled")
                        continue
                    entry.update(parsed)
                    self._merge(entry, documents)
                raise

    def _future_documents(self, future, source, entry):
        """The worker's documents, or the row that says why there are none."""
        try:
            return future.result()
        except OperationCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - one file may not end the operation
            message = (str(exc) or exc.__class__.__name__)[:400]
            entry.update(status="error", reason=message, error=message)
            self.event("file.crashed", path=str(source), reason=message)
            return []

    def parse(self, *, restart_inventory=False):
        self.report["read_options"] = dict(
            delimiter=self.delimiter, encoding=self.encoding, read_everything=self.read_everything
        )
        if restart_inventory:
            self._inventory_previous = {
                entry["path"]: {
                    key: entry[key]
                    for key in (
                        "sha256",
                        "companions",
                        "size",
                        "collected",
                        "created",
                        "modified",
                        "accessed",
                        "changed",
                    )
                    if key in entry
                }
                for entry in self.report.get("files", [])
                if entry.get("path")
                and entry.get("sha256")
                and not entry.get("container")
                and not entry.get("generated")
            }
            self.report["files"] = []
            self.report["inventory_complete"] = False
            # Interrupted inventory has no published members. Rebuild that staging area
            # before using exclusive creates, including any interrupted member copies.
            extracted = self.output / "extracted"
            if extracted.is_dir():
                shutil.rmtree(extracted)
        else:
            self.prepare_output()
        (self.output / "analyses").mkdir(exist_ok=restart_inventory)
        (self.output / "results").mkdir(exist_ok=restart_inventory)
        self.report["status"] = "running"
        self.event(
            "operation.started",
            sources=[str(item) for item in self.sources],
            organization=self.report.get("organization"),
            threads=self.workers(),
            memory_mb=getattr(self.settings, "memory_mb", None),
        )
        self.save()
        pending = []
        try:
            # os.walk does not follow directory symlinks. Every inaccessible entry is reported.
            def walk_error(error):
                message = str(error)
                entry = dict(
                    path=str(getattr(error, "filename", None) or self.root),
                    status="error",
                    error=message,
                    reason=message,
                    tools=[],
                )
                self.report["files"].append(entry)
                self.event("file.done", path=entry["path"], status="error", reason=message)

            self.progress_state.reset()
            pending = self.inventorize(walk_error)
            self.progress_state.inventory([self._weight(entry) for _source, entry in pending])
            self.report["progress"] = self.progress_state.snapshot()
            self.event("inventory.done", files=len(self.report["files"]), to_read=len(pending))
            self.report["inventory_complete"] = True
            self.save()
            self._run_entries(pending)
            from fireblade.core.collection_organization import organize

            if self.report.get("organization") in ("artifacts", "combined"):
                # Merging the families takes minutes on a big collection: the bar must not
                # claim 100 % while it is still writing the merged grids.
                self.progress_state.phase(translate("Organisation des familles d’artefacts"))
                self.report["progress"] = self.progress_state.snapshot()
            organize(self)
            self.verify_documents()
            self.progress_state.done_all()
            self.report["progress"] = self.progress_state.snapshot()
            self.report["status"] = "complete"
        except OperationCancelled:
            self.report["status"] = "cancelled"
            self.progress_state.done_all()
            self.report["progress"] = self.progress_state.snapshot()
        except BaseException:
            self.report["status"] = "error"
            raise
        finally:
            if restart_inventory:
                # A second interruption during enumeration must not forget
                # an identity already recorded by an earlier inventory.
                if not self.report.get("inventory_complete"):
                    by_path = {entry.get("path"): entry for entry in self.report["files"]}
                    for path, fingerprint in self._inventory_previous.items():
                        if path in by_path:
                            for key, value in fingerprint.items():
                                by_path[path].setdefault(key, value)
                        else:
                            self.report["files"].append(
                                dict(path=path, status="pending", tools=[], **fingerprint)
                            )
                self._inventory_previous = {}
            self._finish_import()
        return self.report

    def resumable(self):
        """How many files a reopen would still have to read."""
        return sum(
            1
            for entry in self.report.get("files", [])
            if entry.get("status") in ("pending", "running", "cancelled")
            or (entry.get("status") in ("complete", "attention") and self._analyses_gone(entry))
        )

    @staticmethod
    def _analyses_gone(entry):
        """True when a row claims an analysis whose file no longer exists."""
        for run in entry.get("runs", []):
            for output in run.get("outputs", []):
                analysis = output.get("analysis")
                if analysis and not Path(analysis).is_file():
                    return True
        return False

    def resume(self, *, before_complete=None):
        """Continue an interrupted operation: keep what is done, read what is not.

        An operation that was stopped, or whose window was closed, left its report
        and its written analyses on disk. Rereading the whole folder to recover a
        handful of files is the cost this removes; a row whose analysis vanished is
        put back in the queue rather than trusted.
        """
        if not (self.output / "analyses").is_dir():
            (self.output / "analyses").mkdir(parents=True)
        (self.output / "results").mkdir(exist_ok=True)
        self.report["status"] = "running"
        self.event("resumed", files=len(self.report["files"]), pending=self.resumable())
        rejected = {}
        try:
            for index, entry in enumerate(self.report["files"]):
                check_cancel()
                if entry.get("status") in ("complete", "attention") and self._analyses_gone(entry):
                    try:
                        _verify_replay_source(entry)
                    except OperationCancelled:
                        raise
                    except (OSError, ValueError) as exc:
                        rejected[index] = str(exc)
        except OperationCancelled:
            self.report["status"] = "cancelled"
            self.progress_state.done_all()
            self.report["progress"] = self.progress_state.snapshot()
            self.event(
                "operation.finished",
                status="cancelled",
                resumed=True,
                reread=0,
                lost_analyses=0,
                files=len(self.report["files"]),
                analyses=len(self.report["documents"]),
            )
            self.save()
            return self.report
        self._repair_entries = {}
        pending = []
        missing = 0
        for index, entry in enumerate(self.report["files"]):
            status = entry.get("status")
            if status in ("pending", "running", "cancelled"):
                entry["status"] = "pending"
                pending.append((Path(entry["path"]), entry))
            elif status in ("complete", "attention") and self._analyses_gone(entry):
                # Preserve the old receipt and any still-present sibling analyses
                # if the original bytes have changed; this is not a new acquisition.
                if index in rejected:
                    reason = rejected[index]
                    entry.update(status="error", error=reason, reason=reason)
                    self.event("file.done", path=entry["path"], status="error", reason=reason)
                    continue
                # Keep the durable runs until the replacement finishes. A
                # stopped repair must still know which sibling grids survived.
                self._repair_entries[entry["path"]] = entry
                attempt = dict(entry, status="pending", runs=[])
                attempt.pop("error", None)
                attempt.pop("reason", None)
                pending.append((Path(entry["path"]), attempt))
                missing += 1
        # Seed de-duplication from durable outputs. A file being reread must not
        # be mistaken for a duplicate of its own earlier result. The key is
        # computed on a copy: seeding does not constitute a new historical read.
        self._seen = {
            _duplicate_key(dict(entry)): entry
            for entry in self.report["files"]
            if entry.get("sha256") and _successful_read(entry)
        }
        raw = self.report.get("raw_documents")
        keep_layout = (
            raw
            and not pending
            and not rejected
            and self.report["documents"]
            and all(Path(doc["path"]).is_file() for doc in self.report["documents"])
            and all(Path(doc["path"]).is_file() for doc in raw)
        )
        if raw and not keep_layout:
            self.report["documents"] = self.report.pop("raw_documents")
        self._drop_missing_documents()
        self.progress_state.reset()
        self.progress_state.inventory([self._weight(entry) for _source, entry in pending])
        self.save()
        try:
            self._run_entries(pending)
            from fireblade.core.collection_organization import organize

            if not keep_layout:
                outputs = (
                    output["analysis"]
                    for entry in self.report["files"]
                    for run in entry.get("runs", [])
                    for output in run.get("outputs", [])
                    if output.get("analysis")
                )
                positions = {path: index for index, path in enumerate(outputs)}
                self.report["documents"].sort(
                    key=lambda document: positions.get(document["path"], len(positions))
                )
                organize(self)
            self.verify_documents()
            if before_complete is not None:
                before_complete()
            self.report["status"] = "complete"
        except OperationCancelled:
            self.report["status"] = "cancelled"
        except BaseException:
            self.report["status"] = "error"
            raise
        finally:
            self.progress_state.done_all()
            self.report["progress"] = self.progress_state.snapshot()
            self._repair_entries.clear()
            self._finish_import(resumed=True, reread=len(pending), lost_analyses=missing)
        return self.report

    def _drop_missing_documents(self):
        """A document whose database is gone must not be offered to the workspace."""
        kept = []
        for document in self.report["documents"]:
            path = document.get("path")
            if path and Path(path).is_file():
                kept.append(document)
            else:
                self.event("analysis.missing", path=path)
        self.report["documents"] = kept

    def analyze(self, min_level="low", rules_base=None):
        """One Hayabusa run over verified EVTX copies, including cross-file context.

        ``rules_base`` is where the analyst's rule overrides live: the desktop keeps
        them in the user profile, a service keeps them on its own volume.
        """
        if min_level not in ("informational", "low", "medium", "high", "critical"):
            raise ValueError("Niveau Hayabusa invalide")
        evtx = [
            e for e in self.report["files"] if "EvtxECmd" in e.get("tools", []) and "sha256" in e
        ]
        if not evtx:
            raise ValueError("Aucun EVTX inventorié dans cette collecte")
        folder = self.output / "results" / ("hayabusa-" + uuid.uuid4().hex)
        inputs = folder / "inputs"
        inputs.mkdir(parents=True)
        detection = dict(status="running", files=len(evtx), min_level=min_level, outputs=[])
        self.report["detection"] = detection
        self.save()
        try:
            origins = {}
            for index, entry in enumerate(evtx):
                check_cancel()
                source = Path(entry["path"])
                if sha256(source) != entry["sha256"]:
                    raise ValueError(f"EVTX modifié depuis inventaire : {source}")
                self.progress(f"Préparation Hayabusa : {index + 1}/{len(evtx)} · {source.name}")
                copy = inputs / f"{index:06d}.evtx"
                with source.open("rb") as incoming, copy.open("wb") as outgoing:
                    while block := incoming.read(1024 * 1024):
                        check_cancel()
                        outgoing.write(block)
                if sha256(copy) != entry["sha256"] or sha256(source) != entry["sha256"]:
                    raise ValueError(f"EVTX modifié pendant copie : {source}")
                origins[copy.name] = str(source)
            target = folder / "hayabusa.csv"
            rules = Path(self.pack.root) / "Hayabusa" / "rules"
            try:
                from fireblade.core import hayabusa_rules

                if hayabusa_rules.has_changes(rules_base):
                    # The analyst edited or switched off rules: Hayabusa reads a folder built
                    # for this run, and the delivered pack stays untouched.
                    merged = folder / "effective-rules"
                    receipt = hayabusa_rules.effective_rules(rules, merged, rules_base)
                    self.progress(
                        "Règles Hayabusa : {} utilisateur · {} désactivées · {} liées".format(
                            receipt["overrides"], receipt["skipped"], receipt["linked"]
                        )
                    )
                    rules = Path(receipt["path"])
            except (OSError, ValueError) as exc:
                raise ValueError("Could not prepare the selected detection rules.") from exc
            command = self.pack.command("Hayabusa") + [
                "dfir-timeline",
                "-d",
                str(inputs),
                "-o",
                str(target),
                "-r",
                str(rules),
                "--no-wizard",
                "--min-level",
                min_level,
                "--profile",
                "verbose",
                "--iso-8601",
                "--no-color",
                "--scan-all-evtx-files",
            ]
            detection["command"] = command
            self.progress("Hayabusa : analyse de tous les EVTX vérifiés…")
            # Hayabusa writes ./logs/errorlog-*.log when it rejects a rule or event.
            # Keep those diagnostics inside this run; the tool pack can be read-only.
            execute(command, str(folder), folder / "hayabusa.log")
            if not target.exists():
                raise ValueError("Hayabusa n’a pas produit de CSV ; vérifier le journal")
            summary, warnings = {}, []
            with (folder / "hayabusa.log").open(encoding="utf-8", errors="replace") as log:
                for line in log:
                    if "Total | Unique detections:" in line:
                        match = re.search(r"detections:\s*([\d,]+)\s*\|", line)
                        if match:
                            summary["detections"] = int(match[1].replace(",", ""))
                    if (
                        re.search(
                            r"(?i)(?:\[error\]|\[warn\]|failed to|parse error|could not)", line
                        )
                        and len(warnings) < 100
                    ):
                        warnings.append(line.strip())
            for diagnostic in sorted((folder / "logs").glob("errorlog-*.log")):
                with diagnostic.open(encoding="utf-8", errors="replace") as stream:
                    for line in stream:
                        if len(warnings) >= 100:
                            break
                        if line.startswith(("[WARN]", "[ERROR]")):
                            warnings.append(line.strip())
            detection["summary"], detection["warnings"] = summary, warnings
            if target.stat().st_size == 0:
                if summary.get("detections") != 0:
                    raise ValueError(
                        "Sortie vide sans bilan explicite de zéro détection ; consulter le journal"
                    )
                columns = [
                    "Timestamp",
                    "RuleTitle",
                    "Level",
                    "Computer",
                    "Channel",
                    "EventID",
                    "MitreTactics",
                    "MitreTags",
                    "OtherTags",
                    "RecordID",
                    "Details",
                    "ExtraFieldInfo",
                    "RuleFile",
                    "RuleID",
                    "EvtxFile",
                ]
                with target.open("w", encoding="utf-8", newline="") as stream:
                    csv.writer(stream).writerow(columns)
            merged = folder / "Alertes Hayabusa.csv"
            count = 0
            with (
                target.open(encoding="utf-8-sig", newline="") as incoming,
                merged.open("w", encoding="utf-8", newline="") as outgoing,
            ):
                reader = csv.DictReader(incoming)
                if not reader.fieldnames or "EvtxFile" not in reader.fieldnames:
                    raise ValueError("CSV Hayabusa sans colonne EvtxFile ; profil verbose requis")
                writer = csv.DictWriter(
                    outgoing, fieldnames=reader.fieldnames + ["Fireblade_EVTX_Source"]
                )
                writer.writeheader()
                for row in reader:
                    check_cancel()
                    if None in row or any(v is None for v in row.values()):
                        raise ValueError("Ligne Hayabusa de largeur incorrecte")
                    mapped = []
                    for item in row["EvtxFile"].split(" ¦ "):
                        name = item.replace(chr(92), "/").rsplit("/", 1)[-1]
                        if name not in origins:
                            raise ValueError("Source EVTX Hayabusa non reconnue : " + item)
                        mapped.append(origins[name])
                    row["Fireblade_EVTX_Source"] = (
                        mapped[0] if len(mapped) == 1 else json.dumps(mapped, ensure_ascii=False)
                    )
                    writer.writerow(row)
                    count += 1
            detection["analysis"] = self.import_result(merged, "Hayabusa")
            detection["outputs"] = [dict(csv=str(merged), analysis=detection["analysis"])]
            detection.update(
                status="complete_with_warnings" if warnings else "complete", alerts=count
            )
        except OperationCancelled:
            detection["status"] = "cancelled"
        except Exception as exc:
            detection.update(status="error", error=str(exc))
        finally:
            shutil.rmtree(inputs)
            self.save()
        return self.report
