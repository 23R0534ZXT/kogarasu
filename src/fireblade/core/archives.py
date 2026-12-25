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
import time
import zipfile
import zlib
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_FLOOR, Decimal, localcontext
from pathlib import Path, PurePosixPath, PureWindowsPath

from zstandard import ZstdError

from fireblade.core import external_archives
from fireblade.core.errors import OperationCancelled
from fireblade.core.generic_files import MOZLZ4_MAGIC
from fireblade.core.paths import resolved_directory_inside
from fireblade.core.protected_zip import ZipMembers
from fireblade.core.timestamps import time_from_ns

SUFFIXES = (
    ".zip",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tbz",
    ".tbz2",
    ".tar.xz",
    ".txz",
    ".tar.lzma",
    ".tar.zst",
    ".tar.zstd",
    ".tzst",
    ".tar.lz4",
)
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
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".xltx": "xlsx",
    ".xltm": "xlsx",
    ".xlsb": "xlsb",
    ".docx": "docx",
    ".docm": "docx",
    ".dotx": "docx",
    ".pptx": "pptx",
    ".pptm": "pptx",
    ".odt": "odf",
    ".ods": "odf",
    ".odp": "odf",
    ".epub": "epub",
    ".jar": "jar",
    ".apk": "apk",
    ".whl": "whl",
}
# Count decoding stages: an unnamed compressed TAR can need both a stream and
# an archive hop. Keep room for ten such containers inside a ZIP, with a finite cap.
MAX_DEPTH = 32
MAX_MEMBERS = 500_000
MAX_BYTES = 64 * 1024**3  # shared across the inventory's nested archives
PARALLEL_ZIP_MIN_BYTES = 32 * 1024**2


def zip_document_kind(path):
    """Identify ZIP-based documents/packages using bounded member names only.

    The return value describes a known package structure, or None if it
    cannot be confirmed. No document content is extracted by this probe.
    """
    from fireblade.core.linux_streams import validate_zip

    try:
        with Path(path).open("rb") as source:
            validate_zip(source, MAX_MEMBERS, 64 * 1024**2)
            with zipfile.ZipFile(source) as archive:
                names = {item.filename for item in archive.infolist()}
    except OperationCancelled:
        raise
    except (OSError, ValueError, EOFError, RuntimeError, zipfile.BadZipFile):
        return None
    if {"[Content_Types].xml", "_rels/.rels"} <= names:
        for entry, kind in (
            ("xl/workbook.xml", "xlsx"),
            ("xl/workbook.bin", "xlsb"),
            ("word/document.xml", "docx"),
            ("ppt/presentation.xml", "pptx"),
        ):
            if entry in names:
                return kind
    if {"mimetype", "content.xml", "META-INF/manifest.xml"} <= names:
        return "odf"
    if {"mimetype", "META-INF/container.xml"} <= names:
        return "epub"
    if "AndroidManifest.xml" in names:
        return "apk"
    if "META-INF/MANIFEST.MF" in names or any(name.endswith(".class") for name in names):
        return "jar"
    if any(
        name.endswith(".dist-info/WHEEL") and name.removesuffix("WHEEL") + "METADATA" in names
        for name in names
    ):
        return "whl"
    return None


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


def compression_kind(prefix):
    """Identify a compression stream from bounded content, not its filename."""
    for magic, kind in STREAM_MAGIC:
        if prefix.startswith(magic):
            return kind
    # LZ4 and Zstandard use the same skippable metadata frame identifiers.
    # A subsequent normal frame identifies the format when present in our probe.
    offset = 0
    while len(prefix) >= offset + 8 and (prefix[offset] & 0xF0) == 0x50:
        if prefix[offset + 1 : offset + 4] != b"\x2a\x4d\x18":
            break
        size = int.from_bytes(prefix[offset + 4 : offset + 8], "little")
        offset += 8 + size
        for magic, kind in STREAM_MAGIC[-2:]:
            if prefix.startswith(magic, offset):
                return kind

    # LZMA-alone has no fixed magic. Recognize its conventional header only
    # when a bounded decoder can actually confirm data (or an empty stream).
    if len(prefix) >= 14 and prefix[0] < 225 and prefix[13] == 0:
        dictionary = int.from_bytes(prefix[1:5], "little")
        if any(dictionary in (1 << bit, 3 << (bit - 1)) for bit in range(12, 31)):
            try:
                remaining = prefix
                while remaining:
                    # Use the same decoder as the streaming reader. Forcing
                    # FORMAT_ALONE accepts ordinary Windows Jump List headers.
                    probe = lzma.LZMADecompressor(memlimit=64 * 1024**2)
                    if probe.decompress(remaining, max_length=512):
                        return "lzma"
                    if not probe.eof:
                        break
                    remaining = probe.unused_data
                    if not remaining:
                        return "lzma"
                    # Windows MeasuredBoot records can look like a zero-byte
                    # stream. Require remaining bytes to start a real frame.
            except lzma.LZMAError:
                pass
    return None


@contextmanager
def compressed_stream(path, kind):
    """The same bounded, integrity-checking stream readers used by Linux logs."""
    from fireblade.core.linux_streams import StrictBlocks, StrictZstd

    with Path(path).open("rb") as source:
        if kind == "gzip":
            # GzipFile accepts a physically empty source as an empty decoded
            # stream. A valid empty GZIP still has its own header and footer.
            if not source.read(1):
                raise ValueError("Empty GZIP source")
            source.seek(0)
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


def archive_kind(path, *, prefix=None):
    """Recognize evidence containers by signature or name, not ZIP-based documents.

    A named but damaged archive remains a candidate so the import can report it.
    A nameless TAR or ZIP discovered inside another archive gets the same treatment.
    """
    path = Path(path)
    document_kind = ZIP_DOCUMENT_SUFFIXES.get(path.suffix.casefold())
    # Multi-volume ZIP/7z/RAR need the external decoder, not a partial native ZIP.
    if volume := external_archives.volume_kind(path):
        return volume
    declared = named_archive_kind(path)
    try:
        if prefix is None:
            with path.open("rb") as stream:
                prefix = stream.read(4096)
        if prefix.startswith(MOZLZ4_MAGIC):
            # Firefox uses a sized LZ4 block for JSON, including files named *.lz4.
            return None
        if prefix.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            if document_kind is not None and zip_document_kind(path) == document_kind:
                return None
            return "zip"
        if tar_header(prefix, named=declared == "tar"):
            return "tar"
        if stream_kind := compression_kind(prefix):
            # A compressed stream may contain a CSV, another archive, or any
            # other file. Do not make its filename the format decision.
            try:
                with compressed_stream(path, stream_kind) as stream:
                    if tar_header(stream.read(512), named=declared == "tar"):
                        return "tar"
            except OperationCancelled:
                raise
            except (
                OSError,
                EOFError,
                ValueError,
                RuntimeError,
                zlib.error,
                lzma.LZMAError,
                ZstdError,
            ):
                # The signature remains evidence even if we cannot decode
                # the probe. Let the actual reader report corruption.
                pass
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
    return declared


def is_archive(path):
    """A TAR or ZIP candidate confirmed by its content."""
    kind = archive_kind(path)
    try:
        if kind == "zip":
            return zipfile.is_zipfile(path)
        if kind == "tar":
            with Path(path).open("rb") as source:
                compression = compression_kind(source.read(4096))
            if compression:
                with compressed_stream(path, compression) as stream:
                    return tar_header(stream.read(512), named=True)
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


class ArchiveMemberProblem(str):
    """Keep the diagnostic text and the location of the affected member."""

    def __new__(cls, name, message):
        problem = super().__new__(cls, message)
        problem.name = name
        return problem


@dataclass
class ExtractionBudget:
    members: int = 0
    bytes: int = 0
    tar_bytes: int = 0  # Also bound TAR traversal, including padding and refused members.


@dataclass
class _Extraction:
    files: list
    problems: list
    times: dict | None
    budget: ExtractionBudget


def _independent_zip_members(group, result):
    """Limit parallel writes to distinct regular targets and native, unencrypted streams.

    The work directory was created exclusively for this call. Unusual path spellings,
    file/directory conflicts and incomplete central timestamps take the ordered serial path.
    """
    paths = []
    for info in group:
        target = _safe(info.filename)
        if (
            target is None
            or info.is_dir()
            or info.flag_bits & (1 | 64)
            or info.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
            or (
                info.create_system == 3
                and stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
            )
            or (result.times is not None and len(_zip_extra_times(info.extra, local=False)[1]) != 3)
            or any(
                not part.isascii()
                or part.endswith((" ", "."))
                or any(ord(c) < 32 or c in '~:*?<>|"' for c in part)
                or PureWindowsPath(part).is_reserved()
                for part in target.parts
            )
        ):
            return False
        parts = tuple(p.casefold() for p in target.parts)
        if any(parts[: len(other)] == other or other[: len(parts)] == parts for other in paths):
            return False
        paths.append(parts)
    return True


def _ordered_zip_batches(members, workers, unpack_one, result, check):
    from concurrent.futures import ThreadPoolExecutor, wait
    from contextvars import copy_context

    budget = result.budget
    with ThreadPoolExecutor(workers, thread_name_prefix="fireblade-unzip") as pool:
        for start in range(0, len(members), workers):
            check()
            group = members[start : start + workers]
            declared = sum(m.file_size for m in group)
            if (
                len(group) < 2
                or len(group) > MAX_MEMBERS - budget.members
                or declared > MAX_BYTES - budget.bytes
                or not _independent_zip_members(group, result)
            ):
                for info in group:
                    if not unpack_one(info):
                        return
                    yield None
                continue
            # Charge the entire group to the shared, nested-archive budget before any
            # worker starts. An unreadable or corrupt regular member remains charged.
            budget.members += len(group)
            budget.bytes += declared
            partials = [
                _Extraction([], [], {} if result.times is not None else None, ExtractionBudget())
                for _ in group
            ]
            futures = []
            published = 0
            try:
                for info, part in zip(group, partials):
                    futures.append(pool.submit(copy_context().run, unpack_one, info, part))
                wait(futures)
                for future, part in zip(futures, partials):
                    future.result()
                    result.files.extend(part.files)
                    result.problems.extend(part.problems)
                    if result.times is not None:
                        result.times.update(part.times)
                    published += 1
                    yield None
                # Containment is checked again by each writer. A target refused before
                # reading its payload consumes only the member count, as in serial mode.
                budget.bytes -= declared - sum(p.budget.bytes for p in partials)
            finally:
                wait(futures)
                for part in partials[published:]:
                    for path in part.files:
                        path.unlink(missing_ok=True)


def _extra_fields(extra):
    offset = 0
    while offset + 4 <= len(extra):
        kind, length = struct.unpack_from("<HH", extra, offset)
        offset += 4
        if offset + length > len(extra):
            return
        yield kind, extra[offset : offset + length]
        offset += length


def _zip_external_codec(info):
    """ZIP codecs handled by the external reader when the native reader needs it."""
    methods = (9, 93, 98)  # Deflate64, Zstandard, PPMd
    if info.compress_type == 93 and getattr(zipfile, "zstd", None) is not None:
        # Python 3.14+ can decode ordinary Zstandard ZIPs when built with zstd.
        return False
    if info.flag_bits & (1 << 6):
        return False  # let the native reader report unsupported strong encryption
    if info.compress_type in methods:
        return True
    if info.compress_type == 99:
        for kind, field in _extra_fields(info.extra):
            if kind == 0x9901 and len(field) == 7:
                version, vendor, strength, method = struct.unpack("<H2sBH", field)
                return (
                    version in (1, 2)
                    and vendor == b"AE"
                    and strength in (1, 2, 3)
                    and method in methods
                )
    return False


class ArchiveZipMembers(ZipMembers):
    """Use the native ZIP index, delegating individual additional codecs to 7zz."""

    def __init__(
        self, stream, label, request_password, *, check, original=None, consume=lambda size: None
    ):
        super().__init__(stream, label, request_password, check=check, consume=consume)
        self.stream, self.original = stream, original
        self.external_reader = None

    def decodes_before_read(self, info):
        return _zip_external_codec(info) or self.uses_zipcrypto(info)

    @contextmanager
    def open(self, info):
        if not _zip_external_codec(info):
            with super().open(info) as incoming:
                yield incoming
            return
        if self.external_reader is None:
            # Check availability before making a private on-disk copy of a nested ZIP.
            external_archives.tool("7zz")
            if self.original is None:
                position = self.stream.tell()
                self.stream.seek(0)
                try:
                    local = self.enter_context(
                        external_archives.source_path(self.stream, self.consume, self.check)
                    )
                finally:
                    self.stream.seek(position)
            else:
                local = self.enter_context(
                    external_archives.volume_source(self.original, self.check)
                )
            self.external_reader = external_archives.ExternalArchive(
                local, self.label, self.passwords, self.check, MAX_MEMBERS, kind="7zip"
            )
        # The external decoder verifies and spools the entire member before yielding it.
        self.consume(info.file_size)
        member = external_archives.Member(
            info.filename, info.file_size, bool(info.flag_bits & 1), False, True, {}
        )
        with self.external_reader.open(member) as incoming:
            yield incoming


def _pax_clock(value):
    """POSIX pax clocks are signed decimal seconds, including before the epoch."""
    text = str(value)
    if not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", text):
        return None
    with localcontext() as context:
        context.prec = max(28, len(text) + 1)
        stamp = Decimal(text)
        seconds = stamp.to_integral_value(rounding=ROUND_FLOOR)
        try:
            whole = datetime(1970, 1, 1) + timedelta(seconds=int(seconds))
        except (OverflowError, ValueError):
            return None
        fraction = format(stamp - seconds, "f").partition(".")[2]
    return whole.isoformat() + ("." + fraction if fraction else "") + "+00:00"


def _zip_local_extra(stream, member):
    # Info-ZIP stores access/creation clocks only in the local extra field.
    position = stream.tell()
    try:
        stream.seek(member.header_offset)
        header = stream.read(30)
        if len(header) != 30 or header[:4] != b"PK\x03\x04":
            return b""
        name_size, extra_size = struct.unpack_from("<HH", header, 26)
        stream.seek(name_size, 1)
        return stream.read(extra_size)
    finally:
        stream.seek(position)


def _zip_extra_times(extra, *, local):
    fields = ("modified", "accessed", "created")
    unix, ntfs = {}, {}
    for kind, field in _extra_fields(extra):
        if kind == 0x5455 and field:
            offset = 1
            for bit, key in enumerate(fields if local else fields[:1]):
                if field[0] & (1 << bit):
                    if len(field) < offset + 4:
                        break
                    stamp = struct.unpack_from("<i", field, offset)[0]
                    unix[key] = time_from_ns(stamp * 1_000_000_000)
                    offset += 4
        elif kind == 0x000A:
            for tag, data in _extra_fields(field[4:]):
                if tag == 1 and len(data) == 24:
                    for key, ticks in zip(fields, struct.unpack("<QQQ", data)):
                        if ticks:
                            try:
                                ntfs[key] = time_from_ns((ticks - 116_444_736_000_000_000) * 100)
                            except (OverflowError, ValueError):
                                continue
    return unix, ntfs


def _recorded_times(member, zip_source=None):
    if isinstance(member, external_archives.Member):
        return member.times.copy()
    result = {"modified": None, "created": None, "accessed": None}
    if isinstance(member, tarfile.TarInfo):
        pax = member.pax_headers
        result["modified"] = _pax_clock(pax.get("mtime", member.mtime))
        for key, name in (
            ("accessed", "atime"),
            ("changed", "ctime"),
            ("created", "LIBARCHIVE.creationtime"),
        ):
            if name in pax:
                result[key] = _pax_clock(pax[name])
        return result

    # Central NTFS clocks take precedence over local NTFS clocks, then Unix
    # seconds. A complete central triple already determines the final result.
    unix, ntfs = _zip_extra_times(member.extra, local=False)
    if zip_source is not None and len(ntfs) < 3:
        local_unix, local_ntfs = _zip_extra_times(_zip_local_extra(zip_source, member), local=True)
        result.update(local_unix)
        result.update(unix)
        result.update(local_ntfs)
    else:
        result.update(unix)
    result.update(ntfs)
    try:
        result["archive_modified_local"] = datetime(*member.date_time).isoformat()
    except ValueError:
        pass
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
    directories=None,
    progress=None,
    workers=1,
):
    """Unpack `archive` under `destination`. Returns (files, problems).

    Links, devices, absolute names and names that climb out are refused and reported; the size and
    the member count are bounded.
    """
    archive, destination = Path(archive), Path(destination)
    try:
        destination.mkdir(parents=True)
        fresh = True
    except FileExistsError:
        destination.mkdir(parents=True, exist_ok=True)
        fresh = False
    files, problems = [], []
    budget = budget or ExtractionBudget()
    result = _Extraction(files, problems, member_times, budget)

    def tracked(members, total=None):
        if progress is None:
            yield from members
            return
        last_update, last_count, count = time.monotonic(), 0, 0
        for member in members:
            yield member
            count += 1
            now = time.monotonic()
            if now - last_update >= 1:
                progress(count, total)
                last_update, last_count = now, count
        if last_count and last_count != count:
            progress(count, total)

    def unpack(
        name, size, regular, directory, open_member, member, *, zip_source=None, into=result
    ):
        budget, files, problems, member_times = into.budget, into.files, into.problems, into.times
        check()
        budget.members += 1
        if budget.members > MAX_MEMBERS or size > MAX_BYTES - budget.bytes:
            problems.append("Archive extraction limit reached: the rest was not unpacked")
            return False
        target = _safe(name)
        if directory:
            if directories is not None and target is not None:
                directories.append(target.as_posix())
            elif directories is not None and PurePosixPath(name.replace("\\", "/")).parts:
                problems.append(
                    ArchiveMemberProblem(name, f"Unsafe directory name refused: {name}")
                )
            return True
        if target is None or not regular or size < 0:
            problems.append(
                ArchiveMemberProblem(name, f"Unsafe name, link or special file refused: {name}")
            )
            return True
        out = destination / target
        if not resolved_directory_inside(out.resolve().parent, destination.resolve()):
            problems.append(
                ArchiveMemberProblem(name, f"Path outside the extraction folder refused: {name}")
            )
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
            if member_times is not None:
                try:
                    member_times[out] = _recorded_times(member, zip_source)
                except OSError as exc:
                    member_times[out] = {"modified": None, "created": None, "accessed": None}
                    problems.append(
                        ArchiveMemberProblem(name, f"{name}: timestamps unavailable: {exc}")
                    )
            files.append(out)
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
            lzma.LZMAError,
            EOFError,
            OSError,
        ) as exc:
            if created:
                out.unlink(missing_ok=True)
            problems.append(ArchiveMemberProblem(name, f"{name}: {exc}"))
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
                kind=kind,
            )
            members = reader.members()
            scope = nullcontext(reader.open)
            if kind in ("cab", "7zip"):
                from fireblade.core import solid_archives

                scope = solid_archives.open_members(
                    reader, members, MAX_BYTES - budget.bytes, _safe
                )
            with scope as open_member:
                for member in tracked(members, len(members)):
                    if not unpack(
                        member.name,
                        member.size,
                        member.regular,
                        member.directory,
                        lambda member=member: open_member(member),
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
            trailing = validate_zip(
                source, MAX_MEMBERS - budget.members, 64 * 1024**2, allow_zip64_trailer=True
            )
            if trailing:
                problems.append(
                    ArchiveCaution(
                        f"{trailing} trailing bytes after the verified ZIP64 directory "
                        "are preserved in the original archive and were not interpreted."
                    )
                )
            with ArchiveZipMembers(
                source, label or archive.name, request_password, check=check, original=archive
            ) as zipped:
                members = zipped.archive.infolist()

                def unpack_one(info, into=result):
                    mode = stat.S_IFMT(info.external_attr >> 16) if info.create_system == 3 else 0
                    return unpack(
                        info.filename,
                        info.file_size,
                        mode in (0, stat.S_IFREG),
                        info.is_dir(),
                        lambda info=info: zipped.open(info),
                        info,
                        # Parallel entries have complete central times. Never reposition
                        # the ZipFile's shared stream while its readers are running.
                        zip_source=source if into is result else None,
                        into=into,
                    )

                if (
                    fresh
                    and workers > 1
                    and sum(i.file_size for i in members) >= PARALLEL_ZIP_MIN_BYTES
                ):
                    for _ in tracked(
                        _ordered_zip_batches(members, min(workers, 4), unpack_one, result, check),
                        len(members),
                    ):
                        pass
                else:
                    for info in tracked(members, len(members)):
                        if not unpack_one(info):
                            break
        return files, problems
    # Streaming TAR traversal must check the compression footer as well as its
    # members: tarfile normally stops at the first TAR end marker.
    from fireblade.core.catscale import CheckedTarInfo, check_tar_end

    with archive.open("rb") as source:
        prefix = source.read(4096)
    compression = compression_kind(prefix)
    if compression is None and archive.name.casefold().endswith(".lzma"):
        compression = "lzma"
    context = compressed_stream(archive, compression) if compression else archive.open("rb")
    try:
        with context as payload:
            gzip_payload = isinstance(payload, gzip.GzipFile)
            # A large read() can reach a bad footer before returning otherwise
            # valid bytes. read1() lets TAR consume those bytes before the next
            # read reports the error, while avoiding many TAR-sized copies.
            read_payload = payload.read1 if gzip_payload else payload.read

            class Counted:
                def read(self, size):
                    check()
                    remaining = MAX_BYTES - budget.tar_bytes
                    # Hand the remaining bytes to TAR before probing for overflow.
                    # A probe at the boundary also lets an exact-budget stream end.
                    data = read_payload(min(size, max(1, remaining)))
                    budget.tar_bytes += len(data)
                    if budget.tar_bytes > MAX_BYTES:
                        raise ValueError("Archive traversal limit reached")
                    return data

            counted = Counted()
            stopped = False
            with tarfile.open(
                fileobj=counted,
                mode="r|",
                bufsize=256 * 1024 if gzip_payload else tarfile.RECORDSIZE,
                tarinfo=CheckedTarInfo,
            ) as tarred:
                for member in tracked(tarred):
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
                    check_tar_end(tarred)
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
