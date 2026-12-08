"""Archives met inside a collection: a zip, a tar, a compressed tar, nested as deep as they go.

An analyst gives a folder — a ``/var/log`` with sub-folders, and here and there an archive of older
logs — and expects every file of it to be read. An archive is opened into the collection's own work
folder (the evidence is never written to), its members join the inventory like any other file, and an
archive inside an archive is opened in turn. What cannot be opened safely is said, never skipped silently.
"""

import bz2
import gzip
import io
import lzma
import os
import re
import stat
import struct
import tarfile
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

from zstandard import ZstdError

from fireblade.core import external_archives
from fireblade.core.errors import OperationCancelled
from fireblade.core.protected_zip import ZipMembers

SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".tar.lzma")
STREAM_SUFFIXES = {
    ".gz": "gzip",
    ".bz2": "bzip2",
    ".xz": "xz",
    ".lzma": "lzma",
    ".zst": "zstd",
    ".zstd": "zstd",
    ".lz4": "lz4",
}
STREAM_MAGIC = (
    (b"\x1f\x8b", "gzip"),
    (b"BZh", "bzip2"),
    (b"\xfd7zXZ\0", "xz"),
    (b"\x28\xb5\x2f\xfd", "zstd"),
    (b"\x04\x22\x4d\x18", "lz4"),
)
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
    return STREAM_SUFFIXES.get(Path(name).suffix) or external_archives.detect(b"", name)


def tar_header(prefix, *, named=False):
    """Confirm a TAR header without allocating an unbounded decompressor."""
    if len(prefix) < 512:
        return False
    if prefix[257:262] == b"ustar":
        return True
    if not any(prefix[:512]):
        return named  # an empty TAR is two zero records; don't guess without a name
    try:
        tarfile.TarInfo.frombuf(prefix[:512], "utf-8", "surrogateescape")
        return True
    except tarfile.HeaderError:
        return False


@contextmanager
def compressed_stream(path, kind):
    """The same bounded, integrity-checking stream readers used by Linux logs."""
    from fireblade.core.linux_streams import StrictBlocks, StrictZstd

    with Path(path).open("rb") as source:
        if kind == "gzip":
            decoder = gzip.GzipFile(fileobj=source)
        elif kind == "bzip2":
            decoder = io.BufferedReader(StrictBlocks(source, bz2.BZ2Decompressor, "BZip2"))
        elif kind in ("xz", "lzma"):
            from fireblade.core.linux_logs import BoundedLzma

            decoder = io.BufferedReader(BoundedLzma(source, xz=kind == "xz"))
        elif kind == "zstd":
            decoder = io.BufferedReader(StrictZstd(source))
        elif kind == "lz4":
            import lz4.frame

            decoder = io.BufferedReader(StrictBlocks(source, lz4.frame.LZ4FrameDecompressor, "LZ4"))
        else:
            raise ValueError("Unsupported compression format")
        with decoder:
            yield decoder


def archive_kind(path):
    """Recognize evidence containers by signature or name, not ZIP-based documents.

    A named but damaged archive remains a candidate so the import can report it.
    A nameless TAR or ZIP discovered inside another archive gets the same treatment.
    """
    path = Path(path)
    if path.suffix.casefold() in ZIP_DOCUMENT_SUFFIXES:
        return None
    # Multi-volume ZIP/7z/RAR need the external decoder, not a partial native ZIP.
    if external_archives.split_kind(path.name):
        return external_archives.split_kind(path.name)
    if path.suffix.casefold() == ".zip" and external_archives.volume_paths(path):
        return "7zip"
    try:
        with path.open("rb") as stream:
            prefix = stream.read(4096)
        declared = named_archive_kind(path)
        if prefix.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            return "zip"
        if tar_header(prefix, named=declared == "tar"):
            return "tar"
        for magic, stream_kind in STREAM_MAGIC:
            if not prefix.startswith(magic):
                continue
            # A compressed stream may contain a CSV, another archive, or any
            # other file. Do not make its filename the format decision.
            with compressed_stream(path, stream_kind) as stream:
                header = stream.read(512)
            if stream_kind in ("gzip", "bzip2", "xz") and tar_header(
                header, named=declared == "tar"
            ):
                return "tar"
            return stream_kind
        if external := external_archives.detect(prefix, path.name):
            return external
    except OperationCancelled:
        raise
    except (
        OSError,
        EOFError,
        ValueError,
        RuntimeError,
        tarfile.TarError,
        zlib.error,
        lzma.LZMAError,
        ZstdError,
    ):
        pass
    return named_archive_kind(path)


def is_archive(path):
    """A TAR or ZIP candidate confirmed by its content."""
    kind = archive_kind(path)
    try:
        if kind == "zip":
            return zipfile.is_zipfile(path)
        if kind == "tar":
            return tarfile.is_tarfile(path)
        if kind in STREAM_SUFFIXES.values():
            with compressed_stream(path, kind) as stream:
                stream.read(1)
            return True
        if kind in external_archives.KINDS:
            return True
        return False
    except OperationCancelled:
        raise
    except (
        OSError,
        EOFError,
        ValueError,
        RuntimeError,
        tarfile.TarError,
        zlib.error,
        lzma.LZMAError,
        ZstdError,
    ):
        return False


def _safe(name):
    path = PurePosixPath(name.replace("\\", "/"))
    parts = path.parts
    if (
        not parts
        or path.is_absolute()
        or ".." in parts
        or re.match(r"^[A-Za-z]:", parts[0])
        # Colons are valid POSIX filename characters (e.g. timestamped logs),
        # but on Windows could address an alternate data stream.
        or (os.name == "nt" and any(":" in part for part in parts))
    ):
        return None
    return Path(*parts)


class ArchiveCaution(str):
    """A nonfatal integrity caveat, never an unread or refused member."""


@dataclass
class ExtractionBudget:
    members: int = 0
    bytes: int = 0
    tar_bytes: int = 0  # Also bound TAR traversal, including padding and refused members.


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
    if isinstance(member, external_archives.Member):
        return member.times.copy()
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

    kind = archive_kind(archive)
    if kind in external_archives.ARCHIVE_KINDS:
        with (
            external_archives.password_cache(request_password) as passwords,
            external_archives.volume_source(archive, check) as volume,
        ):
            reader = external_archives.ExternalArchive(
                volume,
                label or archive.name,
                passwords,
                check,
                MAX_MEMBERS - budget.members,
            )
            for member in reader.members():
                if not unpack(
                    member.name,
                    member.size,
                    member.regular,
                    member.directory,
                    lambda member=member: reader.open(member),
                    member,
                ):
                    break
        return files, problems
    if kind in external_archives.ENCRYPTION_KINDS | external_archives.COMPRESSION_KINDS:
        budget.members += 1
        if budget.members > MAX_MEMBERS:
            return [], ["Archive extraction limit reached: the rest was not unpacked"]
        name = external_archives.decoded_name(archive.name)
        safe = _safe(name)
        out = destination / (
            safe if safe is not None and len(safe.parts) == 1 else Path("decrypted")
        )
        created = False
        try:
            with (
                external_archives.password_cache(request_password) as passwords,
                external_archives.decrypted(
                    archive, kind, label or archive.name, passwords, MAX_BYTES - budget.bytes, check
                ) as incoming,
                out.open("xb") as outgoing,
            ):
                created = True
                while block := incoming.read(1024 * 1024):
                    check()
                    budget.bytes += len(block)
                    outgoing.write(block)
            files.append(out)
            if member_times is not None:
                member_times[out] = {"modified": None, "created": None}
            if kind == "openssl":
                problems.append(
                    ArchiveCaution(
                        "OpenSSL enc is unauthenticated; verify the decrypted payload against the acquisition checksum"
                    )
                )
        except OperationCancelled:
            if created:
                out.unlink(missing_ok=True)
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            if created:
                out.unlink(missing_ok=True)
            problems.append(str(exc))
        return files, problems
    if kind in STREAM_SUFFIXES.values():
        # No uncompressed size is trustworthy for a single compression stream.
        # Charge actual bytes to the same recursive budget and keep no partial file.
        budget.members += 1
        if budget.members > MAX_MEMBERS:
            return [], ["Archive extraction limit reached: the rest was not unpacked"]
        name = archive.name
        suffix = Path(name).suffix.casefold()
        if named_archive_kind(archive) == "tar":
            compound = next((value for value in SUFFIXES if name.casefold().endswith(value)), "")
            name = name[: -len(compound)] if compound else name
        elif suffix in STREAM_SUFFIXES:
            name = name[: -len(suffix)]
        else:
            name += ".decompressed"
        safe_name = _safe(name)
        out = destination / (
            safe_name if safe_name is not None and len(safe_name.parts) == 1 else Path("content")
        )
        created = False
        try:
            with compressed_stream(archive, kind) as incoming, out.open("xb") as outgoing:
                created = True
                while True:
                    check()
                    block = incoming.read(min(1024 * 1024, max(0, MAX_BYTES - budget.bytes) + 1))
                    if not block:
                        break
                    budget.bytes += len(block)
                    if budget.bytes > MAX_BYTES:
                        raise ValueError(
                            "Archive extraction limit reached: compressed file was not unpacked"
                        )
                    outgoing.write(block)
            files.append(out)
            if member_times is not None:
                member_times[out] = {"modified": None, "created": None}
        except OperationCancelled:
            if created:
                out.unlink(missing_ok=True)
            raise
        except (
            OSError,
            ValueError,
            RuntimeError,
            EOFError,
            lzma.LZMAError,
            zlib.error,
            ZstdError,
        ) as exc:
            if created:
                out.unlink(missing_ok=True)
            problems.append(str(exc))
        return files, problems
    if kind == "zip":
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
    # Streaming TAR traversal must check the compression footer as well as its
    # members: tarfile normally stops at the first TAR end marker.
    from fireblade.core.catscale import CheckedTarInfo

    with archive.open("rb") as source:
        prefix = source.read(8)
    compression = next((kind for magic, kind in STREAM_MAGIC if prefix.startswith(magic)), None)
    if compression is None and archive.name.casefold().endswith(".lzma"):
        compression = "lzma"
    context = compressed_stream(archive, compression) if compression else archive.open("rb")
    try:
        with context as payload:

            class Counted:
                def read(self, size):
                    check()
                    data = payload.read(size)
                    budget.tar_bytes += len(data)
                    if budget.tar_bytes > MAX_BYTES:
                        raise ValueError("Archive traversal limit reached")
                    return data

            counted = Counted()
            stopped = False
            with tarfile.open(fileobj=counted, mode="r|", tarinfo=CheckedTarInfo) as tarred:
                for member in tarred:
                    if not unpack(
                        member.name,
                        member.size,
                        member.isfile() and not member.issparse(),
                        member.isdir(),
                        lambda member=member: tarred.extractfile(member),
                        member,
                    ):
                        stopped = True
                        break
            if not stopped:
                while counted.read(1024 * 1024):
                    pass
    except OperationCancelled:
        raise
    except (
        OSError,
        RuntimeError,
        ValueError,
        EOFError,
        tarfile.TarError,
        lzma.LZMAError,
        ZstdError,
        zlib.error,
    ) as exc:
        # The already recovered regular members remain evidence. The container
        # is partial, never an integrity-verified success.
        problems.append(str(exc))
    return files, problems
