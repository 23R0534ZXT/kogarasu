"""Validate named CAB and solid 7-Zip members in bounded linear decoding passes."""

import os
import shutil
import tarfile
import tempfile
import zlib
from contextlib import ExitStack, contextmanager
from pathlib import Path

from fireblade.core import external_archives
from fireblade.core.errors import OperationCancelled


def _configured_bsdtar():
    # This optional Windows backend is an administrator-selected executable,
    # never discovered beside evidence or through the current directory/PATH.
    configured = os.environ.get("FIREBLADE_BSDTAR")
    if configured:
        path = Path(configured)
        try:
            if path.is_absolute() and path.name.casefold() == "bsdtar.exe" and path.is_file():
                return path.resolve()
        except (OSError, ValueError):
            pass
    return None


def _system_bsdtar(kind=None):
    if os.name == "nt":
        if kind == "7zip" and (configured := _configured_bsdtar()) is not None:
            return configured
        root = os.environ.get("SystemRoot")
        if root and Path(root).is_absolute():
            path = Path(root) / "System32" / "tar.exe"
            if path.is_file():
                return path
        return None
    return next((p for p in (Path("/usr/bin/bsdtar"), Path("/bin/bsdtar")) if p.is_file()), None)


def _verified_members(reader, members, remaining, safe, stack):
    # Avoid a second large in-memory directory for exceptionally large archives.
    if reader.header_encrypted or not 16 <= len(members) <= 32768:
        return None
    tar = _system_bsdtar(reader.kind)
    if tar is None:
        return None
    total = sum(member.size for member in members)
    if total > min(remaining, 512 * 1024**2) or not total:
        return None
    names = []
    for member in members:
        reader.check()
        name = member.name.replace("\\", "/")
        target = safe(name)
        if (
            (not member.regular and not member.directory)
            or (member.directory and member.size != 0)
            or member.encrypted
            or target is None
            or target.as_posix() != name
            or len(name.encode("utf-8")) > 1024
        ):
            return None
        names.append(name)
    if len(set(name.casefold() for name in names)) != len(names):
        return None
    with open(reader.source, "rb") as source:
        header = source.read(36)
    if reader.kind == "cab":
        if len(header) != 36 or not header.startswith(b"MSCF") or (header[30] & 3):
            return None  # Split cabinets need their normal volume/individual-reader handling.
    elif reader.kind == "7zip":
        if not header.startswith(b"7z\xbc\xaf\x27\x1c") or external_archives.split_kind(
            Path(reader.source).name
        ):
            return None
        blocks = [member.block for member in members if member.regular and member.size]
        if (
            any(member.crc32 is None for member in members if member.regular and member.size)
            or not all(block is not None and block.isdigit() for block in blocks)
            or len(set(blocks)) == len(blocks)
        ):
            return None
    else:
        return None

    # Each decoder emits at most one bounded anonymous spool. No archive-supplied
    # name is given to an extracting program as a filesystem destination.
    tar_limit = total + min(external_archives.MAX_METADATA, 10240 + len(names) * 3072)
    if shutil.disk_usage(tempfile.gettempdir()).free < total + tar_limit:
        return None

    def decode(args, limit):
        rc, _errors, spool = external_archives._run(args, limit, reader.check)
        stack.enter_context(spool)
        if rc:
            raise ValueError("Batch decoder did not verify the archive")
        return spool

    # CAB has no per-file CRC field. System bsdtar supplies the member identities
    # and boundaries. Independently validate every named byte against 7-Zip's
    # tested block output in its listed order before publishing the first file.
    labelled = decode(
        [str(tar), "--format=gnutar", "-cf", "-", "--", "@" + reader.source], tar_limit
    )
    table = stack.enter_context(tarfile.open(fileobj=labelled, mode="r:"))
    index = {}
    for item in table:
        reader.check()
        if (
            item.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
            or item.name in index
            or len(index) >= len(names)
        ):
            return None
        index[item.name] = item
    if set(index) != set(names):
        return None
    canonical = decode(
        [reader.command, "x", "-so", "-bso0", "-bsp0", "-bse2", "--", reader.source], total
    )
    for name, member in zip(names, members):
        item = index[name]
        if item.size != member.size or item.isdir() != member.directory:
            return None
        if member.directory:
            continue
        crc = 0
        with table.extractfile(item) as incoming:
            while block := incoming.read(1024 * 1024):
                reader.check()
                if canonical.read(len(block)) != block:
                    return None
                if member.crc32 is not None:
                    crc = zlib.crc32(block, crc)
        if member.crc32 is not None and crc != member.crc32:
            return None
    if canonical.read(1):
        return None
    canonical.close()
    return lambda member: table.extractfile(index[member.name.replace("\\", "/")])


@contextmanager
def open_members(reader, members, remaining, safe):
    with ExitStack() as stack:
        try:
            verified = _verified_members(reader, members, remaining, safe, stack)
        except OperationCancelled:
            raise
        except (OSError, EOFError, ValueError, tarfile.TarError):
            verified = None
        if verified is None:
            stack.close()
        yield verified or reader.open
