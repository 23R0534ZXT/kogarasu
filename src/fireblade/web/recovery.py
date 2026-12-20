"""Case-owned recovery receipts and verified, inert recovered content."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from fireblade.core import recovery
from fireblade.core.carving_formats import FORMAT_CATALOG
from fireblade.core.collection import atomic_json
from fireblade.core.disk import image_segments
from fireblade.core.errors import OperationCancelled, job_cancelled
from fireblade.core.recovery_manifest import MAX_RECORD_BYTES, validate_entry, validate_record
from fireblade.web.memory_sources import _open_file
from fireblade.web.service import _case_operation

KEY = re.compile(r"[0-9a-f]{32}")
MAX_RECORD = MAX_RECORD_BYTES
ACTIVE = {"running", "queued"}
FILE_KINDS = ("images", "documents", "archives", "executables", "artifacts", "other")
FILE_EXTENSIONS = {
    "images": frozenset("png jpg jpeg gif bmp tif tiff webp ico".split()),
    "documents": frozenset(
        "pdf txt log csv json xml html htm doc docx odt rtf xls xlsx eml".split()
    ),
    "archives": frozenset("zip rar 7z sevenzip gz gzip tar bz2 xz tgz".split()),
    "executables": frozenset("exe dll sys elf so".split()),
    "artifacts": frozenset("evtx regf hive sqlite sqlite3 prefetch pf lnk".split()),
}
REGISTRY_NAMES = frozenset(
    ("system", "software", "sam", "security", "default", "ntuser.dat", "usrclass.dat")
)
MAX_THUMBNAIL_BYTES = 16 * 1024**2
MAX_THUMBNAIL_PIXELS = 16_000_000
# Acquisition has its own 600 s budget. Final verification/copying gets at most
# another two minutes so a scan reaching its limit can retain completed files.
MAX_PUBLICATION_SECONDS = 120


def now():
    return datetime.now(UTC).isoformat()


def options(payload):
    """Validate before creating a task, without coercing booleans to limits."""
    allowed = {
        "source",
        "operation",
        "offset",
        "sector_size",
        "formats",
        "max_files",
        "max_file_bytes",
        "max_total_bytes",
    }
    if set(payload) - allowed:
        raise ValueError("Unknown recovery option.")
    source = payload.get("source")
    if not isinstance(source, str) or not source.strip() or len(source) > 4096 or "\0" in source:
        raise ValueError("Choose an acquired image file mounted on Host.")
    source = Path(source).expanduser().absolute()
    if source.resolve() != source:
        raise ValueError("The image path must not contain symbolic links or parent traversal.")
    with _open_file(source):
        pass
    result = {"source": str(source), "operation": payload.get("operation", "deleted")}
    if result["operation"] not in ("deleted", "carve"):
        raise ValueError("Choose deleted-file recovery or signature carving.")
    for key, default, minimum, maximum in (
        ("offset", 0, 0, 2**53 - 1),
        ("sector_size", 512, 512, 4096),
        ("max_files", 1000, 1, 10000),
        ("max_file_bytes", 64 * 1024**2, 1, 1024**3),
        ("max_total_bytes", 512 * 1024**2, 1, 8 * 1024**3),
    ):
        value = payload.get(key, default)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"Invalid recovery {key}: expected {minimum} to {maximum}.")
        result[key] = value
    if result["sector_size"] not in (512, 4096):
        raise ValueError("Sector size must be 512 or 4096 bytes.")
    supported = FORMAT_CATALOG
    formats = payload.get("formats", list(supported))
    if result["operation"] == "deleted" and formats == []:
        # A previous carving selection has no bearing on filesystem recovery.
        formats = list(supported)
    if (
        not isinstance(formats, list)
        or not 1 <= len(formats) <= len(supported)
        or any(not isinstance(item, str) or item not in supported for item in formats)
    ):
        raise ValueError("Choose one or more supported carving signatures.")
    result["formats"] = list(dict.fromkeys(formats))
    if result["operation"] == "carve" and result["offset"]:
        raise ValueError(
            "Signature carving scans the whole logical image; its offset must be zero."
        )
    return result


def checked_directory(path, *, create=False):
    if path.resolve() != path:
        raise ValueError("Recovery directories must not contain symbolic links.")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    if path.exists() and not path.is_dir():
        raise ValueError("Invalid recovery directory.")
    return path


def root(library, identifier, *, create=False):
    library.library.read(identifier)
    folder = library.library.folder(identifier)
    return checked_directory(folder / "recovery", create=create)


def run_folder(library, identifier, run):
    if not KEY.fullmatch(run):
        raise ValueError("Invalid recovery run identifier.")
    return checked_directory(root(library, identifier) / run)


def read_record(folder):
    with _open_file(folder / "manifest.json") as stream:
        raw = stream.read(MAX_RECORD + 1)
    if len(raw) > MAX_RECORD:
        raise ValueError("The recovery receipt exceeds its size limit.")
    record = json.loads(raw)
    return validate_record(record, folder.name)


def current_record(library, identifier, run):
    record = read_record(run_folder(library, identifier, run))
    if record.get("status") in ACTIVE:
        with library._lock:
            active = any(
                job.get("identifier") == identifier
                and job.get("kind") == "recovery"
                and job.get("recovery_run") == run
                and not job.get("finished")
                for job in library._jobs.values()
            )
        if not active:
            record["status"] = "interrupted"
            record["warnings"] = [
                *record.get("warnings", []),
                "Host stopped before this run finished. Start a new run to retry.",
            ]
    return record


def summary(record):
    return {key: value for key, value in record.items() if key != "files"} | {
        "total_files": len(record.get("files", [])),
        "total_bytes": sum(item.get("size", 0) for item in record.get("files", [])),
    }


@_case_operation
def catalogue(library, identifier):
    directory = root(library, identifier)
    runs = []
    if directory.exists():
        for path in directory.iterdir():
            if KEY.fullmatch(path.name):
                try:
                    runs.append(summary(current_record(library, identifier, path.name)))
                except (OSError, ValueError):
                    runs.append(
                        {
                            "id": path.name,
                            "status": "unavailable",
                            "total_files": 0,
                            "warnings": ["This recovery receipt is unavailable or invalid."],
                        }
                    )
    from fireblade.core.case_workspace import load

    images = [
        {"source": item["source"], "name": item["name"]}
        for item in load(library.library.folder(identifier)).get("disk_images", [])
    ]
    available = recovery.capabilities()
    available["limits"]["max_publication_seconds"] = MAX_PUBLICATION_SECONDS
    return {
        "capabilities": available,
        "images": images,
        "runs": sorted(runs, key=lambda row: row.get("created") or "", reverse=True),
    }


def identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def fingerprints(source, progress=None, *, cancel=True, deadline=None):
    records = []
    for path in image_segments(source):
        digest = hashlib.sha256()
        with _open_file(path) as stream:
            before = os.fstat(stream.fileno())
            while block := stream.read(1024**2):
                if cancel and job_cancelled():
                    raise OperationCancelled()
                if deadline is not None and time.monotonic() >= deadline:
                    raise RecoveryLimit(
                        "The recovery time limit was reached while fingerprinting the source."
                    )
                digest.update(block)
                if progress:
                    progress(
                        f"Fingerprinting {path.name}…", done=stream.tell(), total=before.st_size
                    )
            if identity(before) != identity(os.fstat(stream.fileno())):
                raise ValueError("The source image changed during recovery.")
        if identity(before) != identity(path.stat()):
            raise ValueError("The source image changed during recovery.")
        records.append(
            {
                "path": str(path),
                "size": before.st_size,
                "sha256": digest.hexdigest(),
                "identity": list(identity(before)),
            }
        )
    return records


def same_source(source, recorded):
    paths = image_segments(source)
    if [str(path) for path in paths] != [item["path"] for item in recorded]:
        raise ValueError("The source image segments changed during recovery.")
    for path, entry in zip(paths, recorded):
        if path.resolve() != path or list(identity(path.stat())) != entry["identity"]:
            raise ValueError("The source image changed during recovery.")


@_case_operation
def execute(library, identifier, given, progress=None):
    """Hold the case lifecycle gate until the receipt and verified outputs settle."""
    library._require_live_case(identifier)
    requested = options(given)
    source = Path(requested.pop("source"))
    store = root(library, identifier, create=True)
    # Evidence under a previous recovery run could be removed during failed publication.
    if source.is_relative_to(store):
        raise ValueError("Choose an original image outside the recovery output directory.")
    run = uuid.uuid4().hex
    with library._lock:
        for job in library._jobs.values():
            if job.get("thread") is threading.current_thread():
                job["recovery_run"] = run
                break
    deadline = time.monotonic() + recovery.MAX_RUN_SECONDS
    folder = checked_directory(store / run, create=True)
    staging = store / f".{run}.tmp"
    receipt = {
        "version": 1,
        "id": run,
        "created": now(),
        "finished": None,
        "status": "running",
        "operation": requested["operation"],
        "source": {"path": str(source), "segments": []},
        "files": [],
        "warnings": [],
        "requested": requested,
    }
    atomic_json(folder / "manifest.json", receipt)
    publication_error = None
    try:
        try:
            receipt["source"]["segments"] = fingerprints(source, progress, deadline=deadline)
            atomic_json(folder / "manifest.json", receipt)
            result = recovery.run_recovery(
                source, staging, **requested, progress=progress, deadline=deadline
            )
            same_source(source, receipt["source"]["segments"])
            receipt.update({key: value for key, value in result.items() if key != "files"})
            receipt["limits"]["max_publication_seconds"] = MAX_PUBLICATION_SECONDS
            publication_deadline = time.monotonic() + MAX_PUBLICATION_SECONDS
            if progress:
                progress("Verifying and retaining completed recovery outputs…")
            # Copy from the verified descriptor. Add a reference only after the
            # durable copy has also passed its entire size/fingerprint check.
            for entry in result["files"]:
                with verified_file(
                    staging,
                    entry,
                    deadline=publication_deadline,
                    cancel=result.get("status") != "cancelled",
                ) as stream:
                    with (folder / entry["path"]).open("xb") as target:
                        while block := stream.read(1024**2):
                            if result.get("status") != "cancelled" and job_cancelled():
                                raise OperationCancelled()
                            if time.monotonic() >= publication_deadline:
                                raise RecoveryLimit(
                                    "The recovery publication time limit was reached."
                                )
                            target.write(block)
                with verified_file(
                    folder,
                    entry,
                    deadline=publication_deadline,
                    cancel=result.get("status") != "cancelled",
                ):
                    pass
                receipt["files"].append(entry)
            if job_cancelled() and result.get("status") != "cancelled":
                receipt["status"] = "cancelled"
                receipt["warnings"].append(
                    "Stopped after verification; completed outputs were retained."
                )
        except RecoveryLimit as exc:
            receipt["status"] = "limited"
            receipt["warnings"].append(str(exc))
        except OperationCancelled:
            receipt["status"] = "cancelled"
            receipt["warnings"].append("Stopped; only fully verified outputs were retained.")
        except OSError as exc:
            receipt["status"] = "failed"
            receipt["error"] = str(exc)[:2000]
            publication_error = exc
        # A stop during copying must never bypass the final evidence check.
        if receipt["source"]["segments"]:
            same_source(source, receipt["source"]["segments"])
    except Exception as exc:
        receipt["status"] = "failed"
        receipt["error"] = str(exc)[:2000]
        receipt["files"] = []
        for item in folder.iterdir():
            if item.name != "manifest.json" and item.is_file():
                item.unlink()
        raise
    finally:
        receipt["finished"] = now()
        atomic_json(folder / "manifest.json", receipt)
        retained = {entry["path"] for entry in receipt["files"]}
        for item in folder.iterdir():
            if item.name != "manifest.json" and item.name not in retained and item.is_file():
                item.unlink()
        if staging.is_dir() and not staging.is_symlink():
            shutil.rmtree(staging)
    if publication_error is not None:
        raise publication_error
    return summary(receipt)


@contextmanager
def verified_file(folder, entry, *, deadline=None, cancel=False):
    validate_entry(entry)
    relative = entry["path"]
    checked_directory(folder)
    with _open_file(folder / relative) as stream:
        before = os.fstat(stream.fileno())
        if before.st_size != entry["size"]:
            raise RecoveryChanged("The recovered file differs from its recorded fingerprint.")
        digest = hashlib.sha256()
        while block := stream.read(1024**2):
            if cancel and job_cancelled():
                raise OperationCancelled()
            if deadline is not None and time.monotonic() >= deadline:
                raise RecoveryLimit("The recovery time limit was reached while verifying outputs.")
            digest.update(block)
        if digest.hexdigest() != entry["sha256"] or identity(before) != identity(
            os.fstat(stream.fileno())
        ):
            raise RecoveryChanged("The recovered file differs from its recorded fingerprint.")
        stream.seek(0)
        yield stream


class RecoveryChanged(ValueError):
    pass


class RecoveryLimit(RuntimeError):
    pass


class ThumbnailUnsupported(ValueError):
    pass


class ThumbnailTooLarge(ValueError):
    pass


class ThumbnailInvalid(ValueError):
    pass


def file_type(entry):
    """Classify receipt metadata without opening or trusting recovered content."""
    explicit = entry.get("format")
    explicit = explicit.casefold() if isinstance(explicit, str) else ""
    family = FORMAT_CATALOG.get(explicit, {}).get("family")
    if family in FILE_KINDS:
        return family
    if explicit in ("pe", "elf"):
        return "executables"
    for kind, extensions in FILE_EXTENSIONS.items():
        if explicit in extensions:
            return kind
    name = entry.get("name", "")
    # Both separators may occur in historical names; they are metadata only.
    name = name.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    if name in REGISTRY_NAMES:
        return "artifacts"
    extension = Path(name).suffix.removeprefix(".")
    return next(
        (kind for kind, extensions in FILE_EXTENSIONS.items() if extension in extensions),
        "other",
    )


@_case_operation
def files(library, identifier, run, *, offset=0, limit=100, text="", kind="all"):
    if kind not in ("all", *FILE_KINDS):
        raise ValueError("Choose a supported recovered file type.")
    record = current_record(library, identifier, run)
    rows = record["files"]
    if text:
        rows = [
            entry
            for entry in rows
            if text.casefold()
            in " ".join(
                str(entry.get(key, ""))
                for key in ("name", "original_path", "inode", "sha256", "status", "method")
            ).casefold()
        ]
    rows = [dict(entry, kind=file_type(entry)) for entry in rows]
    counts = {"all": len(rows), **dict.fromkeys(FILE_KINDS, 0), "partial": 0}
    for entry in rows:
        counts[entry["kind"]] += 1
        counts["partial"] += entry.get("status") == "partial"
    if kind != "all":
        rows = [entry for entry in rows if entry["kind"] == kind]
    return {
        "files": rows[offset : offset + limit],
        "total": len(rows),
        "counts": counts,
        "offset": offset,
        "limit": limit,
    }


def find_file(library, identifier, run, file_id):
    if not KEY.fullmatch(file_id):
        raise ValueError("Invalid recovered file identifier.")
    record = current_record(library, identifier, run)
    entry = next((entry for entry in record["files"] if entry.get("id") == file_id), None)
    if entry is None:
        raise FileNotFoundError("The recovered file is not in this run.")
    return entry


@_case_operation
def thumbnail(library, identifier, run, file_id):
    """Decode one verified raster and return a fresh PNG without source metadata."""
    entry = find_file(library, identifier, run, file_id)
    if entry["size"] > MAX_THUMBNAIL_BYTES:
        raise ThumbnailTooLarge("Image preview input exceeds the 16 MiB limit.")
    folder = run_folder(library, identifier, run)
    with verified_file(folder, entry) as stream:
        data = stream.read(MAX_THUMBNAIL_BYTES)
        if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise RecoveryChanged("The recovered file differs from its recorded fingerprint.")
        # Reject known non-raster formats before involving an image decoder.
        if file_type(entry) not in ("images", "other"):
            raise ThumbnailUnsupported("Image previews support PNG, JPEG, GIF and BMP files only.")
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.format not in ("PNG", "JPEG", "GIF", "BMP"):
                    raise ThumbnailUnsupported(
                        "Image previews support PNG, JPEG, GIF and BMP files only."
                    )
                width, height = image.size
                if width <= 0 or height <= 0 or width * height > MAX_THUMBNAIL_PIXELS:
                    raise ThumbnailTooLarge(
                        "Image preview dimensions exceed the 16 million pixel limit."
                    )
                if image.format == "GIF":
                    image.seek(0)
                image.load()
                image.thumbnail((640, 480), Image.Resampling.LANCZOS)
                mode = "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
                with image.convert(mode) as pixels, Image.new(mode, image.size) as sanitized:
                    sanitized.paste(pixels)
                    output = io.BytesIO()
                    sanitized.save(output, format="PNG")
                    return output.getvalue()
        except Image.DecompressionBombError as exc:
            raise ThumbnailTooLarge(
                "Image preview dimensions exceed the safe decoding limit."
            ) from exc
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            if isinstance(exc, (ThumbnailUnsupported, ThumbnailTooLarge)):
                raise
            raise ThumbnailInvalid("This recovered image cannot be decoded safely.") from exc


@_case_operation
def discover_partitions(library, identifier, source, sector_size):
    """Keep decoded partition-discovery work inside the reserved case."""
    library._require_live_case(identifier)
    selected = options({"source": source, "sector_size": sector_size})
    store = root(library, identifier, create=True)
    staging = checked_directory(store / f".{uuid.uuid4().hex}.tmp", create=True)
    try:
        return {
            "partitions": recovery.partitions(
                Path(selected["source"]), sector_size=sector_size, output=staging
            )
        }
    finally:
        if staging.is_dir() and not staging.is_symlink():
            shutil.rmtree(staging)
