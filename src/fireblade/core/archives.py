"""Archives met inside a collection: a zip, a tar, a compressed tar, nested as deep as they go.

An analyst gives a folder — a ``/var/log`` with sub-folders, and here and there an archive of older
logs — and expects every file of it to be read. An archive is opened into the collection's own work
folder (the evidence is never written to), its members join the inventory like any other file, and an
archive inside an archive is opened in turn. What cannot be opened safely is said, never skipped silently.
"""

import lzma
import stat
import struct
import tarfile
import zipfile
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

from fireblade.core.errors import OperationCancelled
from fireblade.core.protected_zip import ZipMembers

SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".tar.lzma")
ZIP_DOCUMENT_SUFFIXES = {
    ".xlsx",
    ".xlsm",
    ".xltx",
    ".xltm",
    ".xlsb",
    ".docx",
    ".docm",
    ".dotx",
    ".pptx",
    ".pptm",
    ".odt",
    ".ods",
    ".odp",
    ".epub",
    ".jar",
    ".apk",
    ".whl",
}
MAX_DEPTH = 8
MAX_MEMBERS = 500_000
MAX_BYTES = 64 * 1024**3  # shared across the inventory's nested archives


def named_archive_kind(path):
    name = Path(path).name.casefold()
    if name.endswith(".zip"):
        return "zip"
    if name.endswith(SUFFIXES):
        return "tar"
    return None


def archive_kind(path):
    """Recognize evidence containers by signature or name, not ZIP-based documents.

    A named but damaged archive remains a candidate so the import can report it.
    A nameless TAR or ZIP discovered inside another archive gets the same treatment.
    """
    path = Path(path)
    name = path.name.casefold()
    if path.suffix.casefold() in ZIP_DOCUMENT_SUFFIXES:
        return None
    try:
        with path.open("rb") as stream:
            prefix = stream.read(512)
        if prefix.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            return "zip"
        if prefix[257:262] == b"ustar":
            return "tar"
        if (
            not name.endswith(SUFFIXES)
            and prefix.startswith((b"\x1f\x8b", b"BZh", b"\xfd7zXZ\0"))
            and tarfile.is_tarfile(path)
        ):
            return "tar"
    except (OSError, EOFError, ValueError, tarfile.TarError, zlib.error, lzma.LZMAError):
        pass
    return named_archive_kind(path)


def is_archive(path):
    """A TAR or ZIP candidate confirmed by its content."""
    kind = archive_kind(path)
    try:
        return bool(
            kind and (zipfile.is_zipfile(path) if kind == "zip" else tarfile.is_tarfile(path))
        )
    except (OSError, EOFError, ValueError, tarfile.TarError, zlib.error, lzma.LZMAError):
        return False


def _safe(name):
    path = PurePosixPath(name.replace("\\", "/"))
    parts = path.parts
    if not parts or path.is_absolute() or any(part == ".." or ":" in part for part in parts):
        return None
    return Path(*parts)


@dataclass
class ExtractionBudget:
    members: int = 0
    bytes: int = 0


def _extra_fields(extra):
    offset = 0
    while offset + 4 <= len(extra):
        kind, length = struct.unpack_from("<HH", extra, offset)
        offset += 4
        if offset + length > len(extra):
            return
        yield kind, extra[offset : offset + length]
        offset += length


def _recorded_times(member):
    result = {"modified": None, "created": None}
    try:
        if isinstance(member, tarfile.TarInfo):
            result["modified"] = datetime.fromtimestamp(member.mtime, UTC).isoformat()
            return result
        # A ZIP's DOS time has no timezone. NTFS and extended timestamps do.
        for kind, field in _extra_fields(member.extra):
            if kind == 0x5455 and len(field) >= 5 and field[0] & 1:
                stamp = struct.unpack_from("<i", field, 1)[0]
                result["modified"] = datetime.fromtimestamp(stamp, UTC).isoformat()
            elif kind == 0x000A:
                for tag, data in _extra_fields(field[4:]):
                    if tag == 1 and len(data) == 24:
                        modified, _, created = struct.unpack("<QQQ", data)
                        for key, ticks in (("modified", modified), ("created", created)):
                            if ticks:
                                utc = datetime(1601, 1, 1, tzinfo=UTC) + timedelta(
                                    microseconds=ticks // 10
                                )
                                result[key] = utc.isoformat()
        result["archive_modified_local"] = datetime(*member.date_time).isoformat()
    except (ValueError, OverflowError, OSError):
        pass  # Leave an invalid or unrepresentable archive date unset.
    return result


def extract(
    archive,
    destination,
    check=lambda: None,
    *,
    budget=None,
    request_password=None,
    label=None,
    member_times=None,
):
    """Unpack `archive` under `destination`. Returns (files, problems).

    Links, devices, absolute names and names that climb out are refused and reported; the size and
    the member count are bounded.
    """
    archive, destination = Path(archive), Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    files, problems = [], []
    budget = budget or ExtractionBudget()

    def unpack(name, size, regular, directory, open_member, member):
        check()
        budget.members += 1
        if budget.members > MAX_MEMBERS or size > MAX_BYTES - budget.bytes:
            problems.append("Archive extraction limit reached: the rest was not unpacked")
            return False
        if directory:
            return True
        target = _safe(name)
        if target is None or not regular or size < 0:
            problems.append(f"Unsafe name, link or special file refused: {name}")
            return True
        out = destination / target
        if destination.resolve() not in out.resolve().parents:
            problems.append(f"Path outside the extraction folder refused: {name}")
            return True
        # Reserve even a corrupt member's declared size: repeated failed copies
        # must not reset the decompression budget.
        budget.bytes += size
        created = False
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            with open_member() as incoming, out.open("xb") as outgoing:
                created = True
                remaining = size
                while True:
                    check()
                    block = incoming.read(min(1024 * 1024, remaining + 1))
                    if not block:
                        if remaining:
                            raise ValueError("Truncated archive member")
                        break
                    remaining -= len(block)
                    if remaining < 0:
                        raise ValueError("Archive member exceeds its declared size")
                    outgoing.write(block)
            files.append(out)
            if member_times is not None:
                member_times[out] = _recorded_times(member)
        except OperationCancelled:
            if created:
                out.unlink(missing_ok=True)
            raise
        except (
            RuntimeError,
            ValueError,
            tarfile.TarError,
            zipfile.BadZipFile,
            zlib.error,
            EOFError,
            OSError,
        ) as exc:
            if created:
                out.unlink(missing_ok=True)
            problems.append(f"{name}: {exc}")
        return True

    if archive_kind(archive) == "zip":
        from fireblade.core.linux_streams import validate_zip

        with archive.open("rb") as source:
            validate_zip(source, MAX_MEMBERS - budget.members, 64 * 1024**2)
            with ZipMembers(source, label or archive.name, request_password) as zipped:
                for info in zipped.archive.infolist():
                    mode = stat.S_IFMT(info.external_attr >> 16) if info.create_system == 3 else 0
                    if not unpack(
                        info.filename,
                        info.file_size,
                        mode in (0, stat.S_IFREG),
                        info.is_dir(),
                        lambda info=info: zipped.open(info),
                        info,
                    ):
                        break
        return files, problems
    with tarfile.open(archive, mode="r:*") as tarred:
        for member in tarred:
            if not unpack(
                member.name,
                member.size,
                member.isfile() and not member.issparse(),
                member.isdir(),
                lambda member=member: tarred.extractfile(member),
                member,
            ):
                break
    return files, problems
