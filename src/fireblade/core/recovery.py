"""Read-only deleted-entry extraction and bounded signature candidate carving.

Recovered bytes are evidence candidates: neither a byte count nor a signature
terminator establishes that old data is intact, contiguous, or authentic.
"""

import contextlib
import hashlib
import importlib.metadata
import importlib.util
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from fireblade.core.carving_formats import (
    FORMAT_CATALOG,
    FORMAT_FAMILIES,
    MAX_FORMAT_METADATA,
    MAX_GZIP_EXPANDED_BYTES,
    SIGNATURE_OVERLAP,
    SIGNATURES,
    SUPPORTED_FORMATS,
    InvalidHeader,
    create_frame,
)
from fireblade.core.errors import OperationCancelled, job_cancelled

CHUNK_BYTES = 64 * 1024
MAX_SCAN_BYTES = 16 * 1024**3
MAX_DECODE_BYTES = 8 * 1024**3
MAX_RUN_SECONDS = 600
PROCESS_SECONDS = 120
MAX_METADATA_BYTES = 8 * 1024**2
MAX_STDERR_BYTES = 16 * 1024
MAX_ENTRIES = 20_000
_CANDIDATE_WARNING = (
    "Format framing only; content integrity, continuity and completeness are unverified."
)
_DELETED_WARNING = (
    "Deleted-entry metadata and extracted length do not verify original file content; "
    "clusters may have been reused."
)


class _BudgetReached(RuntimeError):
    pass


class _CommandFailure(RuntimeError):
    def __init__(self, message, *, returncode=None, stderr=""):
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


def _check(deadline):
    if job_cancelled():
        raise OperationCancelled()
    if time.monotonic() >= deadline:
        raise _BudgetReached("The recovery time limit was reached.")


def _tool(name):
    found = shutil.which(name)
    if not found:
        raise RuntimeError(
            f"Sleuth Kit command '{name}' is missing. Install the sleuthkit package "
            "and make its commands available on PATH, or use native RAW carving."
        )
    return found


def _kill(process):
    if process.poll() is None:
        with contextlib.suppress(OSError):
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=2)


def _command_chunks(command, *, byte_limit, deadline):
    """Drain both pipes with bounded buffers while the caller remains cancellable."""
    _check(deadline)
    deadline = min(deadline, time.monotonic() + PROCESS_SECONDS)
    process = subprocess.Popen(
        [str(value) for value in command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=os.name == "posix",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    messages = queue.Queue(maxsize=4)
    stopped = threading.Event()
    errors = bytearray()

    def enqueue(value):
        while not stopped.is_set():
            try:
                messages.put(value, timeout=0.05)
                return
            except queue.Full:
                continue

    def stdout_reader():
        try:
            while not stopped.is_set():
                data = process.stdout.read1(CHUNK_BYTES)
                if not data:
                    break
                enqueue(data)
        except (OSError, ValueError):
            pass
        finally:
            enqueue(None)

    def stderr_reader():
        try:
            while data := process.stderr.read1(CHUNK_BYTES):
                errors.extend(data[: max(0, MAX_STDERR_BYTES - len(errors))])
        except (OSError, ValueError):
            pass

    readers = [
        threading.Thread(target=target, daemon=True) for target in (stdout_reader, stderr_reader)
    ]
    for reader in readers:
        reader.start()
    seen = 0
    try:
        while True:
            _check(deadline)
            try:
                chunk = messages.get(timeout=0.05)
            except queue.Empty:
                continue
            if chunk is None:
                break
            remaining = byte_limit - seen
            if len(chunk) > remaining:
                if remaining:
                    yield chunk[:remaining]
                raise _BudgetReached("The command output byte limit was reached.")
            seen += len(chunk)
            yield chunk
        while process.poll() is None:
            _check(deadline)
            try:
                process.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                continue
        readers[1].join(timeout=0.5)
        if process.returncode:
            detail = errors.decode("utf-8", "replace").strip()[:2000]
            raise _CommandFailure(
                f"{Path(str(command[0])).name} failed (exit {process.returncode}). "
                + (detail or "Check the image format, partition offset and filesystem support."),
                returncode=process.returncode,
                stderr=detail,
            )
    finally:
        stopped.set()
        _kill(process)
        for reader in readers:
            reader.join(timeout=0.5)
        process.stdout.close()
        process.stderr.close()


def _capture(command, *, deadline):
    return b"".join(_command_chunks(command, byte_limit=MAX_METADATA_BYTES, deadline=deadline))


def _version():
    try:
        result = _capture([_tool("fls"), "-V"], deadline=time.monotonic() + 3)
        return result.decode("utf-8", "replace").strip()[:200] or "unknown"
    except (RuntimeError, OSError):
        return "unavailable"


def _ewf_available():
    try:
        return importlib.util.find_spec("dissect.target") is not None
    except (ImportError, ValueError):
        return False


def capabilities():
    tools = {name: bool(shutil.which(name)) for name in ("fls", "icat", "mmls")}
    available = tools["fls"] and tools["icat"]
    return {
        "available": available,
        "deleted": available,
        "partitions": tools["mmls"],
        "raw_carving": True,
        "formats": list(SUPPORTED_FORMATS),
        "format_catalog": list(FORMAT_CATALOG.values()),
        "families": list(FORMAT_FAMILIES),
        "image_types": ["raw", "ewf"] if _ewf_available() else ["raw"],
        "tools": tools,
        "engine": "Sleuth Kit / native signature carver",
        "version": _version() if available else "unavailable",
        "carving_scope": "whole-logical-image",
        "ewf_decoder": "dissect.target (bounded RAW spool for Sleuth Kit)",
        "limits": {
            "max_scan_bytes": MAX_SCAN_BYTES,
            "max_decode_bytes": MAX_DECODE_BYTES,
            "max_seconds": MAX_RUN_SECONDS,
            "max_entries": MAX_ENTRIES,
            "max_format_metadata_bytes": MAX_FORMAT_METADATA,
            "max_gzip_expanded_bytes": MAX_GZIP_EXPANDED_BYTES,
        },
        "warnings": [] if available else ["Install Sleuth Kit for deleted-entry recovery."],
    }


def _no_symlinks(path):
    path = Path(os.path.abspath(path))
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError("Recovery source and output paths must not contain a symlink.")
    return path


def _source(source):
    from fireblade.core.disk import image_segments

    source = _no_symlinks(source)
    if not source.is_file() or not stat.S_ISREG(source.stat().st_mode):
        raise ValueError(
            "Recovery requires an acquired RAW or EWF image file; devices are refused."
        )
    with source.open("rb") as stream:
        header = stream.read(512)
        stream.seek(max(0, source.stat().st_size - 512))
        footer = stream.read(512)
    virtual_extensions = {
        ".vhd",
        ".vhdx",
        ".vdi",
        ".qcow",
        ".qcow2",
        ".vmdk",
        ".aff",
        ".aff4",
        ".ad1",
        ".zip",
        ".gz",
        ".xz",
        ".bz2",
        ".ex01",
        ".l01",
    }
    forbidden_headers = (
        b"QFI\xfb",
        b"vhdxfile",
        b"KDMV",
        b"# Disk DescriptorFile",
        b"AFF",
        b"LVF",
        b"\x1f\x8b",
        b"PK\x03\x04",
        b"\xfd7zXZ",
        b"BZh",
    )
    if (
        source.suffix.casefold() in virtual_extensions
        or header.startswith(forbidden_headers)
        or header[64:68] == b"\x7f\x10\xda\xbe"
        or footer.startswith(b"conectix")
    ):
        raise ValueError(
            "Recovery supports acquired RAW or EWF images only. Export this image to RAW."
        )
    ewf = header.startswith(b"EVF\x09\x0d\x0a\xff\x00")
    if ewf or re.fullmatch(r"(?i)\.e\d\d", source.suffix):
        if source.suffix.casefold() != ".e01":
            raise ValueError("Select the first EWF segment (.E01).")
        if not ewf:
            raise ValueError("The selected .E01 file does not have a supported EWF header.")
        if not _ewf_available():
            raise RuntimeError(
                "EWF recovery requires dissect.target. Install project dependencies."
            )
    segments = [_no_symlinks(segment) for segment in image_segments(source)]
    if any(not stat.S_ISREG(segment.stat().st_mode) for segment in segments):
        raise ValueError("Every image segment must be a regular file.")
    return source, segments, "ewf" if ewf else "raw"


def _geometry(offset, sector_size):
    if type(offset) is not int or offset < 0 or offset > 2**63 - 1:
        raise ValueError("The partition offset must be a non-negative sector number.")
    if type(sector_size) is not int or sector_size not in (512, 1024, 2048, 4096):
        raise ValueError("Sector size must be 512, 1024, 2048 or 4096 bytes.")


@contextmanager
def _tsk_source(source, segments, image_type, output, deadline):
    """Avoid libewf auto-detection: decode EWF with the existing validated reader."""
    if image_type == "raw":
        yield segments
        return
    from fireblade.core.disk_browser import open_ewf_disk

    if output is not None:
        output = _no_symlinks(output)
        if output in segments or source.is_relative_to(output):
            raise ValueError(
                "The recovery scratch directory must be separate from the source image."
            )
        output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix=".recovery-decoded-", dir=output) as directory:
        decoded = Path(directory) / "logical.raw"
        with open_ewf_disk(source) as disk:
            if disk.size > MAX_DECODE_BYTES:
                raise ValueError(
                    f"EWF deleted-entry recovery is limited to {MAX_DECODE_BYTES} decoded bytes. "
                    "Export the complete image to RAW for larger images."
                )
            copied = 0
            with decoded.open("xb") as stream:
                while True:
                    _check(deadline)
                    chunk = disk.read(CHUNK_BYTES)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > MAX_DECODE_BYTES:
                        raise _BudgetReached("The EWF decoded-byte limit was reached.")
                    stream.write(chunk)
            if copied != disk.size:
                raise ValueError("The EWF logical stream is truncated; recovery was refused.")
        yield [decoded]


def partitions(source, *, sector_size=512, output=None):
    _geometry(0, sector_size)
    source, segments, image_type = _source(source)
    tool = _tool("mmls")
    deadline = time.monotonic() + PROCESS_SECONDS
    # EWF metadata decoding is bounded and transient, never written beside evidence.
    with _tsk_source(source, segments, image_type, output, deadline) as images:
        try:
            data = _capture([tool, "-i", "raw", "-b", str(sector_size), *images], deadline=deadline)
        except _CommandFailure as exc:
            if "Cannot determine partition type" in str(exc) or (
                exc.returncode == 1 and not exc.stderr
            ):
                return [
                    {
                        "offset": 0,
                        "description": "Whole logical image; no partition table identified (sector 0)",
                    }
                ]
            raise RuntimeError(str(exc)) from exc
    result = []
    for line in data.decode("utf-8", "replace").splitlines():
        match = re.match(r"^\s*\d+:\s+\d+:\d+\s+(\d+)\s+\d+\s+\d+\s+(.+)$", line)
        if match:
            result.append({"offset": int(match[1]), "description": match[2].strip()[:500]})
        if len(result) > 1024:
            raise ValueError("The image has too many partition entries.")
    return result or [{"offset": 0, "description": "Whole image / filesystem at sector 0"}]


class _Output:
    def __init__(self, output, extension, **provenance):
        output = _no_symlinks(output)
        identifier = uuid.uuid4().hex
        self.path = output / f"{identifier}.{extension}"
        self.partial = output / f"{identifier}.partial"
        self.stream = self.partial.open("xb")
        self.digest = hashlib.sha256()
        self.record = dict(
            id=identifier,
            name=provenance.pop("name", self.path.name),
            path=self.path.name,
            size=0,
            **provenance,
        )

    def write(self, data):
        self.stream.write(data)
        self.digest.update(data)
        self.record["size"] += len(data)

    def finish(self, report, status, warning):
        self.stream.close()
        self.partial.replace(self.path)
        self.record.update(status=status, sha256=self.digest.hexdigest(), warnings=[warning])
        report["files"].append(self.record)

    def discard(self):
        self.stream.close()
        self.partial.unlink(missing_ok=True)


def _limited(report, warning):
    report["status"] = "limited"
    if len(report["warnings"]) < 200 and warning not in report["warnings"]:
        report["warnings"].append(warning)


def _notify(progress, message):
    if progress is not None:
        progress(message)


def _raw_chunks(segments, deadline):
    scanned = 0
    for segment in segments:
        with segment.open("rb") as stream:
            while True:
                _check(deadline)
                chunk = stream.read(min(CHUNK_BYTES, MAX_SCAN_BYTES - scanned + 1))
                if not chunk:
                    break
                allowed = MAX_SCAN_BYTES - scanned
                if len(chunk) > allowed:
                    if allowed:
                        yield chunk[:allowed]
                    raise _BudgetReached("The logical image scan-byte limit was reached.")
                scanned += len(chunk)
                yield chunk


def _logical_chunks(source, segments, image_type, deadline):
    if image_type == "raw":
        yield from _raw_chunks(segments, deadline)
        return
    from fireblade.core.disk_browser import open_ewf_disk

    with open_ewf_disk(source) as disk:
        scanned = 0
        while True:
            _check(deadline)
            chunk = disk.read(min(CHUNK_BYTES, MAX_SCAN_BYTES - scanned + 1))
            if not chunk:
                if scanned != disk.size:
                    raise ValueError("The EWF logical image is truncated.")
                return
            allowed = MAX_SCAN_BYTES - scanned
            if len(chunk) > allowed:
                if allowed:
                    yield chunk[:allowed]
                raise _BudgetReached("The logical image scan-byte limit was reached.")
            scanned += len(chunk)
            yield chunk


def _carve(chunks, output, formats, report, deadline, progress):
    limits = report["limits"]
    buffer = bytearray()
    logical_offset = 0
    total = 0
    active = None
    frame = None
    pending = None

    def start(kind):
        if len(report["files"]) >= limits["max_files"]:
            raise _BudgetReached("The recovered-file count limit was reached.")
        if total >= limits["max_total_bytes"]:
            raise _BudgetReached("The total recovered-byte limit was reached.")
        return _Output(
            output,
            FORMAT_CATALOG[kind]["extension"],
            method="carve",
            offset=logical_offset,
            name=f"Carved {kind.upper()} at byte {logical_offset}",
            format=kind,
            family=FORMAT_CATALOG[kind]["family"],
        )

    def finish(status, warning=""):
        nonlocal active, frame, pending
        warnings = [warning] if warning else []
        if frame is not None:
            warnings.extend(frame.warnings)
        warnings.append(_CANDIDATE_WARNING)
        active.finish(report, status, " ".join(warnings))
        active = None
        frame = None
        pending = None
        _notify(progress, f"Carved candidate {len(report['files'])}; {total} bytes retained.")

    def retain_tail(reason):
        nonlocal active, total
        if active is None and pending is not None:
            active = start(pending)
        if active is None:
            return
        allowance = min(
            limits["max_file_bytes"] - active.record["size"],
            limits["max_total_bytes"] - total,
        )
        data = buffer[:allowance]
        active.write(data)
        total += len(data)
        finish("partial", reason)

    try:
        for chunk in chunks:
            _check(deadline)
            buffer.extend(chunk)
            while buffer:
                _check(deadline)
                if active is None:
                    if pending is None:
                        found = []
                        for kind in formats:
                            for signature in SIGNATURES[kind]:
                                index = buffer.find(signature)
                                if index >= 0:
                                    found.append((index, kind))
                        if not found:
                            discard = max(0, len(buffer) - SIGNATURE_OVERLAP)
                            logical_offset += discard
                            del buffer[:discard]
                            break
                        index, pending = min(found)
                        logical_offset += index
                        del buffer[:index]
                    try:
                        frame = create_frame(pending, buffer)
                    except InvalidHeader:
                        # A short magic hit alone is not a framed candidate.  Move
                        # one byte so an overlapping, stronger signature survives.
                        pending = None
                        logical_offset += 1
                        del buffer[:1]
                        continue
                    if frame is None:
                        break
                    active = start(pending)
                allowance = min(
                    limits["max_file_bytes"] - active.record["size"],
                    limits["max_total_bytes"] - total,
                )
                # Passing only the remaining allowance prevents a parser from
                # reading or decompressing past a retained-byte limit.
                step = frame.feed(bytes(buffer[:allowance]))
                if not 0 <= step.count <= min(len(buffer), allowance):
                    raise RuntimeError("Invalid carving framer consumption.")
                if step.count:
                    active.write(buffer[: step.count])
                    del buffer[: step.count]
                    logical_offset += step.count
                    total += step.count
                if step.done:
                    status = "partial" if step.warning else "candidate"
                    finish(status, step.warning)
                    if status == "partial":
                        _limited(
                            report,
                            "One or more candidates have unsupported or malformed framing metadata.",
                        )
                    continue
                if not step.count and not step.again and len(buffer) >= allowance:
                    # A delimiter or record header may require more lookahead
                    # than the remaining retained-byte allowance.  Flush that
                    # allowance now, rather than accumulating image data forever.
                    active.write(buffer[:allowance])
                    del buffer[:allowance]
                    logical_offset += allowance
                    total += allowance
                if (
                    active.record["size"] >= limits["max_file_bytes"]
                    or total >= limits["max_total_bytes"]
                ):
                    finish("partial", "Candidate truncated by a recovered-byte limit.")
                    _limited(report, "One or more candidates reached a recovered-byte limit.")
                    if total >= limits["max_total_bytes"]:
                        raise _BudgetReached("The total recovered-byte limit was reached.")
                    continue
                if not step.count and not step.again:
                    break
            _notify(progress, f"Scanned {logical_offset + len(buffer)} logical image bytes.")
        if active is not None or pending is not None:
            retain_tail("No complete format boundary before the end of the image.")
            _limited(report, "One or more candidates have no complete format boundary.")
    except _BudgetReached:
        retain_tail("Candidate interrupted by a scan or time limit.")
        raise
    finally:
        if active is not None:
            active.discard()
        close = getattr(chunks, "close", None)
        if close:
            close()


def _deleted(images, output, offset, sector_size, report, deadline, progress):
    geometry = ["-i", "raw", "-b", str(sector_size), "-o", str(offset)]
    listing = _capture([_tool("fls"), "-r", "-d", "-p", *geometry, *images], deadline=deadline)
    total = 0
    candidates = []
    skipped_non_data = 0
    for entries, line in enumerate(listing.decode("utf-8", "replace").splitlines(), 1):
        _check(deadline)
        if entries > MAX_ENTRIES:
            raise _BudgetReached("The filesystem metadata-entry limit was reached.")
        match = re.match(r"^r/\S\s+\*\s+(\d+(?:-\d+-\d+)?)(?:\(realloc\))?:\s*(.+)$", line)
        if not match:
            if line.strip() and not line.startswith("d/"):
                _limited(
                    report,
                    "Some deleted metadata entries were unsupported or malformed and were skipped.",
                )
            continue
        inode, original = match[1], match[2]
        selector = inode.split("-")
        if len(selector) == 3 and selector[1] != "128":
            skipped_non_data += 1
            continue
        candidates.append((inode, original))
    if skipped_non_data:
        _limited(
            report,
            f"Skipped {skipped_non_data} non-DATA attribute entries; filesystem metadata is not recovered file content.",
        )
    for inode, original in candidates:
        _check(deadline)
        if len(report["files"]) >= report["limits"]["max_files"]:
            raise _BudgetReached("The recovered-file count limit was reached.")
        allowance = min(
            report["limits"]["max_file_bytes"], report["limits"]["max_total_bytes"] - total
        )
        if allowance <= 0:
            raise _BudgetReached("The total recovered-byte limit was reached.")
        active = _Output(
            output,
            "bin",
            method="deleted",
            inode=inode,
            original_path=original,
            name=original.rsplit("/", 1)[-1][:255],
        )
        status, warning = "unverified", _DELETED_WARNING
        stream = _command_chunks(
            [_tool("icat"), "-r", *geometry, *images, inode],
            byte_limit=allowance + 1,
            deadline=deadline,
        )
        try:
            try:
                for chunk in stream:
                    remaining = allowance - active.record["size"]
                    active.write(chunk[:remaining])
                    if len(chunk) > remaining:
                        status, warning = (
                            "partial",
                            "Extraction reached a recovered-byte limit. " + _DELETED_WARNING,
                        )
                        _limited(
                            report, "One or more deleted entries reached a recovered-byte limit."
                        )
                        break
            except _CommandFailure as exc:
                status, warning = "partial", str(exc) + " " + _DELETED_WARNING
                _limited(report, "Sleuth Kit could not extract all bytes for a deleted entry.")
            except _BudgetReached as exc:
                status, warning = "partial", str(exc) + " " + _DELETED_WARNING
                _limited(report, str(exc))
            total += active.record["size"]
            active.finish(report, status, warning)
            active = None
            _notify(
                progress, f"Recovered deleted entry {len(report['files'])}; {total} bytes retained."
            )
        finally:
            stream.close()
            if active is not None:
                active.discard()


def run_recovery(
    source,
    output,
    *,
    operation,
    offset=0,
    sector_size=512,
    formats=None,
    max_files=1000,
    max_file_bytes=67108864,
    max_total_bytes=536870912,
    progress=None,
    deadline=None,
):
    if operation not in ("deleted", "carve"):
        raise ValueError("Recovery operation must be 'deleted' or 'carve'.")
    _geometry(offset, sector_size)
    if operation == "carve" and offset:
        raise ValueError(
            "Carving scans the whole logical image; its partition offset must be zero."
        )
    for name, value, ceiling in (
        ("max_files", max_files, 10_000),
        ("max_file_bytes", max_file_bytes, 1024**3),
        ("max_total_bytes", max_total_bytes, 8 * 1024**3),
    ):
        if type(value) is not int or not 1 <= value <= ceiling:
            raise ValueError(f"{name} must be an integer between 1 and {ceiling}.")
    formats = list(SUPPORTED_FORMATS) if formats is None else list(formats)
    if (
        not formats
        or len(formats) > len(SUPPORTED_FORMATS)
        or any(not isinstance(value, str) or value not in FORMAT_CATALOG for value in formats)
        or len(set(formats)) != len(formats)
    ):
        raise ValueError("Supported carving formats are " + ", ".join(SUPPORTED_FORMATS) + ".")
    source, segments, image_type = _source(source)
    output = _no_symlinks(output)
    if output in segments or source.is_relative_to(output):
        raise ValueError("The recovery output must be separate from the source image.")
    if operation == "deleted":
        _tool("fls")
        _tool("icat")
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    report = {
        "files": [],
        "warnings": [],
        "status": "complete",
        "engine": {
            "name": "Sleuth Kit" if operation == "deleted" else "native signature carver",
            "version": _version() if operation == "deleted" else "2",
            "image_type": image_type,
            "segments": [segment.name for segment in segments],
            "extraction": "fls -r -d -p / icat -r; explicit RAW image type"
            if operation == "deleted"
            else "bounded streaming format framing; no content validation",
        },
        "scope": {
            "kind": "filesystem-deleted" if operation == "deleted" else "whole-logical-image",
            "offset": offset,
            "sector_size": sector_size,
        },
        "limits": {
            "max_files": max_files,
            "max_file_bytes": max_file_bytes,
            "max_total_bytes": max_total_bytes,
            "max_scan_bytes": MAX_SCAN_BYTES,
            "max_decode_bytes": MAX_DECODE_BYTES,
            "max_seconds": MAX_RUN_SECONDS,
            "process_seconds": PROCESS_SECONDS,
            "max_metadata_bytes": MAX_METADATA_BYTES,
            "max_entries": MAX_ENTRIES,
            "max_format_metadata_bytes": MAX_FORMAT_METADATA,
            "max_gzip_expanded_bytes": MAX_GZIP_EXPANDED_BYTES,
        },
    }
    if image_type == "ewf":
        report["engine"]["decoder"] = "dissect.target"
        report["engine"]["decoder_version"] = importlib.metadata.version("dissect.target")
        if operation == "deleted":
            report["engine"]["extraction"] += "; EWF decoded to bounded transient RAW"
    if image_type == "raw" and source.suffix[1:].isdigit():
        report["warnings"].append(
            "Numbered RAW segments are contiguous; the final segment cannot be inferred without an acquisition manifest."
        )
    deadline = min(
        deadline if deadline is not None else float("inf"),
        time.monotonic() + MAX_RUN_SECONDS,
    )
    try:
        _check(deadline)
        if operation == "carve":
            report["warnings"].append(
                "Carving scans the whole logical image, including allocated data; it does not identify filesystem-unallocated space."
            )
            _carve(
                _logical_chunks(source, segments, image_type, deadline),
                output,
                formats,
                report,
                deadline,
                progress,
            )
        else:
            with _tsk_source(source, segments, image_type, output, deadline) as images:
                _deleted(images, output, offset, sector_size, report, deadline, progress)
        _check(deadline)
    except OperationCancelled:
        report["status"] = "cancelled"
        report["warnings"].append("Recovery cancelled; completed outputs were retained.")
    except _BudgetReached as exc:
        _limited(report, str(exc))
    except _CommandFailure as exc:
        if not report["files"]:
            raise RuntimeError(str(exc)) from exc
        _limited(report, str(exc))
    return report
