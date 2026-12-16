"""Inspect captured archives and acquire one explicitly selected memory image."""

import hashlib
import io
import json
import stat
import tarfile
import unicodedata
import zipfile
import zlib
from contextlib import contextmanager, nullcontext
from pathlib import PurePosixPath

from fireblade.core import archives
from fireblade.core.catscale import CheckedTarInfo, check_tar_end, safe_member
from fireblade.core.collection import check_cancel
from fireblade.core.linux_streams import validate_zip
from fireblade.web.memory_sources import (
    BLOCK_BYTES,
    HEX,
    MAX_SYMBOL_BYTES,
    SYMBOL_SUFFIXES,
    _fingerprint,
)

MAX_ARCHIVE_MEMBERS = 4096
MAX_ARCHIVE_BYTES = archives.MAX_BYTES
MAX_METADATA_BYTES = 8 * 1024**2
MAX_TAR_HEADER_BYTES = 64 * 1024
MAX_EXPANSION_RATIO = 1024
COMPRESSION_GRACE_BYTES = 64 * 1024**2
ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
GZIP_SIGNATURE = b"\x1f\x8b"
MEMORY_SUFFIXES = frozenset(
    {
        "",
        ".bin",
        ".core",
        ".dmp",
        ".dump",
        ".elf",
        ".img",
        ".lime",
        ".mddramimage",
        ".mem",
        ".ram",
        ".raw",
        ".vmem",
        ".vmsn",
        ".vmss",
    }
)


def _member_id(source, format, index, name, size):
    fields = [source["id"], source["sha256"], format, index, name, size]
    identity = json.dumps(fields, separators=(",", ":"))
    return hashlib.sha256(identity.encode("ascii")).hexdigest()


def _member_name(name, directory):
    if directory and name in (".", "./"):
        return None
    if (
        not safe_member(name)
        or any(ord(char) < 32 or ord(char) == 127 or char in "\\:" for char in name)
        or len(name.encode("utf-8", errors="surrogatepass")) > 768
    ):
        raise ValueError("Unsafe memory archive member path.")
    path = PurePosixPath(name)
    if len(path.name.encode("utf-8", errors="surrogatepass")) > 255:
        raise ValueError("Memory archive member path has an overlong file name.")
    return path


def _expanded_limit(compressed_bytes):
    return min(
        MAX_ARCHIVE_BYTES, max(COMPRESSION_GRACE_BYTES, compressed_bytes * MAX_EXPANSION_RATIO)
    )


class _BoundedTarStream:
    def __init__(self, stream, limit):
        self.stream = stream
        self.remaining = limit

    def read(self, size):
        check_cancel()
        block = self.stream.read(min(size, self.remaining + 1))
        self.remaining -= len(block)
        if self.remaining < 0:
            raise ValueError("Memory archive expansion limit reached.")
        return block


class _SingleGzip(io.RawIOBase):
    """Bound the real expansion and let zlib check the CRC and modulo ISIZE."""

    def __init__(self, stream, limit):
        super().__init__()
        self.stream = stream
        self.remaining = limit
        self.decoder = zlib.decompressobj(wbits=31)
        self.pending = b""

    def readable(self):
        return True

    def readinto(self, destination):
        if self.decoder.eof or not destination:
            return 0
        written = 0
        while written < len(destination) and not self.decoder.eof:
            check_cancel()
            incoming = self.pending or self.stream.read(64 * 1024)
            maximum = min(len(destination) - written, self.remaining + 1)
            block = self.decoder.decompress(incoming, maximum)
            self.pending = self.decoder.unconsumed_tail
            if not incoming and not block and not self.decoder.eof:
                raise EOFError("Truncated GZIP memory archive")
            self.remaining -= len(block)
            if self.remaining < 0:
                raise ValueError("Memory archive expansion limit reached.")
            destination[written : written + len(block)] = block
            written += len(block)
        if self.decoder.eof and (self.decoder.unused_data or self.stream.read(1)):
            raise ValueError(
                "GZIP memory archives with multiple members or trailing data are unsupported."
            )
        return written


class _MemoryTarInfo(CheckedTarInfo):
    def _proc_member(self, archive):
        if self.type == tarfile.GNUTYPE_SPARSE:
            raise ValueError("Sparse memory archive members are unsupported.")
        if self.type not in (
            tarfile.GNUTYPE_LONGNAME,
            tarfile.GNUTYPE_LONGLINK,
            tarfile.XHDTYPE,
            tarfile.XGLTYPE,
            tarfile.SOLARIS_XHDTYPE,
        ):
            return super()._proc_member(archive)
        depth = getattr(archive, "_memory_header_depth", 0)
        if not 0 <= self.size <= MAX_TAR_HEADER_BYTES or depth >= 4:
            raise ValueError("Memory archive extended header limit reached.")
        archive._memory_header_depth = depth + 1
        try:
            return super()._proc_member(archive)
        finally:
            archive._memory_header_depth = depth

    def _proc_gnusparse_00(self, *_):
        raise ValueError("Sparse memory archive members are unsupported.")

    _proc_gnusparse_01 = _proc_gnusparse_00
    _proc_gnusparse_10 = _proc_gnusparse_00


def _zip_entries(container):
    for member in container.infolist():
        if member.flag_bits & (0x01 | 0x40 | 0x2000):
            raise ValueError("Encrypted ZIP members are unsupported for memory analysis.")
        if member.flag_bits & 0x20:
            raise ValueError("ZIP members using compressed patched data are unsupported.")
        if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError("Memory analysis supports ZIP stored and deflated members.")
        kind = stat.S_IFMT(member.external_attr >> 16) if member.create_system == 3 else 0
        directory = member.is_dir()
        if kind not in (0, stat.S_IFDIR if directory else stat.S_IFREG):
            raise ValueError("Memory archives cannot contain links or special files.")
        if member.file_size > _expanded_limit(member.compress_size):
            raise ValueError("Memory archive expansion limit reached.")
        yield member.orig_filename, member.file_size, directory, member


def _tar_entries(container):
    for member in container:
        if member.issparse():
            raise ValueError("Sparse memory archive members are unsupported.")
        if not member.isfile() and not member.isdir():
            raise ValueError("Memory archives cannot contain links or special files.")
        yield member.name, member.size, member.isdir(), member
    check_tar_end(container)


def _is_memory_image(path):
    return path.suffix.casefold() in MEMORY_SUFFIXES


def _candidates(source, format, entries, accepts=_is_memory_image):
    seen = {}
    expanded = 0
    for index, (name, size, directory, member) in enumerate(entries):
        check_cancel()
        if index >= MAX_ARCHIVE_MEMBERS:
            raise ValueError("Memory archive member limit reached.")
        if size < 0 or size > MAX_ARCHIVE_BYTES - expanded:
            raise ValueError("Memory archive expansion limit reached.")
        expanded += size
        path = _member_name(name, directory)
        if path is None:
            continue
        label = path.as_posix()
        key = unicodedata.normalize("NFC", label).casefold()
        if key in seen and not (directory and seen[key]):
            raise ValueError("Memory archive contains a duplicate member path.")
        seen[key] = directory
        if not directory and size and accepts(path):
            yield (
                {
                    "id": _member_id(source, format, index, label, size),
                    "name": label,
                    "size": size,
                    "index": index,
                },
                member,
            )


@contextmanager
def _open_zip(stream):
    validate_zip(stream, MAX_ARCHIVE_MEMBERS, MAX_METADATA_BYTES)
    try:
        with zipfile.ZipFile(stream) as container:
            yield container
    except (zipfile.BadZipFile, EOFError, zlib.error) as exc:
        raise ValueError(f"Invalid or incomplete ZIP archive: {exc}") from exc


@contextmanager
def _contents(stream, size):
    prefix = stream.read(tarfile.BLOCKSIZE)
    stream.seek(0)
    try:
        if prefix.startswith(ZIP_SIGNATURES):
            with _open_zip(stream) as container:
                yield "zip", _zip_entries(container), container.open
            return
        compressed = prefix.startswith(GZIP_SIGNATURE)
        if not compressed and not archives.tar_header(prefix):
            raise ValueError(
                "Memory analysis supports ZIP, TAR, TAR.GZ and single-member GZIP archives."
            )
        maximum = _expanded_limit(size) if compressed else MAX_ARCHIVE_BYTES
        context = (
            io.BufferedReader(_SingleGzip(stream, maximum)) if compressed else nullcontext(stream)
        )
        with context as payload:
            if compressed and not archives.tar_header(
                payload.peek(tarfile.BLOCKSIZE)[: tarfile.BLOCKSIZE]
            ):
                yield "gzip", payload, None
                return
            with tarfile.open(
                fileobj=_BoundedTarStream(payload, maximum), mode="r|", tarinfo=_MemoryTarInfo
            ) as container:
                yield (
                    "tar.gz" if compressed else "tar",
                    _tar_entries(container),
                    container.extractfile,
                )
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, zlib.error) as exc:
        raise ValueError(f"Invalid or incomplete memory archive: {exc}") from exc


def _check_unchanged(stream, verified):
    if _fingerprint(stream) != verified:
        raise ValueError("The memory archive changed during member inspection.")


def _blocks(stream):
    while block := stream.read(BLOCK_BYTES):
        check_cancel()
        yield block


def _gzip_member(source, size=None):
    name = source["name"]
    if name.casefold().endswith(".gz"):
        name = name[:-3]
    if not name.strip() or name in (".", ".."):
        name = "memory.raw"
    # The verified compressed SHA-256 binds the single member. It is not necessary
    # to expand the dump a second time just to learn its size before extracting it.
    # ISIZE wraps at 4 GiB, so the store checks space for each block during import.
    return {"id": _member_id(source, "gzip", 0, name, None), "name": name, "size": size, "index": 0}


def looks_like_archive(storage, source_id):
    """Inspect a prefix only. Full archive and digest checks belong to member operations."""
    with storage.open_source(source_id, verify=False) as (stream, identity):
        prefix = stream.read(tarfile.BLOCKSIZE)
        _check_unchanged(stream, identity)
    return prefix.startswith((*ZIP_SIGNATURES, GZIP_SIGNATURE)) or archives.tar_header(prefix)


def list_members(storage, source_id):
    """Identify the container by signature and list bounded candidate files."""
    source = storage.get_source(source_id)
    with storage.open_source(source_id, check=check_cancel) as (stream, verified):
        with _contents(stream, source["size"]) as (format, entries, _):
            if format == "gzip":
                size = sum(len(block) for block in _blocks(entries))
                members = [_gzip_member(source, size)] if size else []
            else:
                members = [info for info, _ in _candidates(source, format, entries)]
        check_cancel()
        _check_unchanged(stream, verified)
    return {"source_id": source_id, "format": format, "members": members}


def import_symbol_member(storage, stream, digest, os_family, member_id):
    """Inspect a verified local ZIP and import a single symbol file."""
    if not stream.read(4).startswith(ZIP_SIGNATURES):
        raise ValueError("A symbol package must be a ZIP archive.")
    stream.seek(0)
    source = {"id": digest, "sha256": digest}

    def accepts(path):
        families = {part.casefold() for part in path.parts[:-1]} & {"linux", "windows", "mac"}
        return path.name.casefold().endswith(SYMBOL_SUFFIXES) and families <= {os_family}

    with _open_zip(stream) as container:
        candidates = [
            (info, member)
            for info, member in _candidates(source, "zip", _zip_entries(container), accepts)
            if info["size"] <= MAX_SYMBOL_BYTES
        ]
        if member_id is None and len(candidates) > 1:
            return {"members": [info for info, _ in candidates]}
        if member_id is None and not candidates:
            raise ValueError(
                "The ZIP contains no supported symbol files for this operating system."
            )
        for info, member in candidates:
            if member_id is None or info["id"] == member_id:
                with container.open(member) as incoming:
                    return storage.add_symbols(
                        PurePosixPath(info["name"]).name,
                        os_family,
                        _blocks(incoming),
                        expected_size=info["size"],
                        archive={
                            "id": digest,
                            "sha256": digest,
                            "member": info["name"],
                            "index": info["index"],
                            "format": "zip",
                        },
                    )
    raise FileNotFoundError("The selected symbol package member is unavailable.")


def _store_member(storage, source, os_family, destination, format, info, chunks):
    return storage.add_source(
        PurePosixPath(info["name"]).name,
        os_family,
        chunks,
        expected_size=info["size"],
        destination=destination,
        archive={
            "id": source["id"],
            "sha256": source["sha256"],
            "member": info["name"],
            "index": info["index"],
            "format": format,
        },
    )


def import_member(storage, source_id, member_id, os_family, *, destination=""):
    """Publish the selected member only after its complete stream is validated."""
    if not isinstance(member_id, str) or not HEX.fullmatch(member_id):
        raise FileNotFoundError("The selected memory archive member is unavailable.")
    source = storage.get_source(source_id)
    with storage.open_source(source_id, check=check_cancel) as (stream, verified):
        with _contents(stream, source["size"]) as (format, entries, open_member):
            if format == "gzip":
                info = _gzip_member(source)
                if member_id == info["id"]:

                    def verified_gzip():
                        yield from _blocks(entries)
                        _check_unchanged(stream, verified)

                    return _store_member(
                        storage, source, os_family, destination, format, info, verified_gzip()
                    )
                raise FileNotFoundError("The selected memory archive member is unavailable.")
            candidates = _candidates(source, format, entries)
            for info, member in candidates:
                if info["id"] != member_id:
                    continue

                def verified_chunks(member=member):
                    with open_member(member) as incoming:
                        yield from _blocks(incoming)
                    # TAR and ZIP can have an unsafe or duplicate member after
                    # the selected member. Finish validation before publication.
                    for _ in candidates:
                        pass
                    _check_unchanged(stream, verified)

                return _store_member(
                    storage, source, os_family, destination, format, info, verified_chunks()
                )
            _check_unchanged(stream, verified)
    raise FileNotFoundError("The selected memory archive member is unavailable.")
