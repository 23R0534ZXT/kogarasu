"""Read-only navigation of supported disk images."""

import re
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from heapq import nlargest, nsmallest
from itertools import islice
from pathlib import Path

from fireblade.core.disk import image_segments, open_device

BITLOCKER_LOCKED = "This BitLocker volume requires its 48-digit recovery key."
BITLOCKER_REJECTED = "The recovery key did not unlock this BitLocker volume."


def recovery_password(value):
    """Normalize a numerical recovery password without including it in diagnostics."""
    if value in ("", None):
        return ""
    if not isinstance(value, str) or len(value) > 80:
        raise ValueError("Invalid BitLocker recovery key format.")
    value = value.strip()
    if re.fullmatch(r"[0-9]{48}", value):
        value = "-".join(value[i : i + 6] for i in range(0, 48, 6))
    if not re.fullmatch(r"[0-9]{6}(?:-[0-9]{6}){7}", value):
        raise ValueError("Use eight groups of six digits for the BitLocker recovery key.")
    return value


@dataclass
class DiskView:
    disks: list
    filesystems: list
    bitlocker: set

    def partitions(self):
        result = []
        for index, fs in enumerate(self.filesystems, 1):
            item = {"index": index, "type": fs.__type__ if fs is not None else "BitLocker"}
            if index in self.bitlocker:
                item["bitlocker"] = True
                if fs is None:
                    item["locked"] = True
            result.append(item)
        return result


def _resolve_filesystems(target, recovery_key, resources, empty_error):
    """Keep regular filesystems and stable slots for each BitLocker partition.

    Dissect's automatic encrypted-volume manager uses a process-wide keychain.
    Open these partitions directly so a key belongs only to its caller.
    """
    from dissect.fve import bde
    from dissect.fve.exception import Error as FveError
    from dissect.target import filesystem

    target.disks.apply()
    encrypted = []
    regular = []
    for volume in target.volumes:
        if volume.size >= 512 and bde.is_bde_volume(volume):
            encrypted.append(volume)
        else:
            regular.append(volume)
    target.volumes.entries[:] = regular
    target.volumes.apply()
    target.filesystems.apply()
    slots = list(target.filesystems)
    bitlocker = set()
    unlocked = 0
    for volume in encrypted:
        bitlocker.add(len(slots) + 1)
        fs = None
        if recovery_key:
            volume.seek(0)
            try:
                reader = bde.BDE(volume)
            except (FveError, EOFError, ValueError):
                raise ValueError("Cannot read the BitLocker volume metadata.") from None
            try:
                reader.unlock_with_recovery_password(recovery_key)
            except ValueError:
                pass  # Another BitLocker partition on this disk may have its own protector.
            else:
                decrypted = resources.enter_context(reader.open())
                fs = filesystem.open(decrypted)
                unlocked += 1
        slots.append(fs)
    if encrypted and recovery_key and not unlocked:
        raise ValueError(BITLOCKER_REJECTED)
    if not any(fs is not None for fs in slots):
        raise ValueError(BITLOCKER_LOCKED if encrypted else empty_error)
    return DiskView(list(target.disks), slots, bitlocker)


@contextmanager
def open_ewf_disk(source):
    from dissect.target import container

    with ExitStack() as resources:
        segments = image_segments(source)
        handles = [resources.enter_context(segment.open("rb")) for segment in segments]
        disk = container.open(handles if len(handles) > 1 else handles[0])
        resources.callback(disk.close)
        if disk.__type__ != "ewf":
            raise ValueError("The selected file is not an EWF image.")
        ewf = disk.ewf
        total = 0
        for index in range(len(segments)):
            segment = ewf.segment(index)
            expected = b"done" if index == len(segments) - 1 else b"next"
            if (
                segment.ewfheader.segment_number != index + 1
                or segment.sections[-1].type != expected
            ):
                raise ValueError("Invalid or incomplete EWF segment sequence.")
            total += segment.chunk_count
        if total != ewf.volume.chunk_count:
            raise ValueError("The EWF segments do not contain the full image.")
        yield disk


@contextmanager
def open_image(
    source,
    *,
    recovery_key="",
    physical=False,
    empty_error="No supported file system was found in this image.",
):
    from dissect.target import Target
    from dissect.target.containers.raw import RawContainer

    recovery_key = recovery_password(recovery_key)
    source = Path(source)
    with ExitStack() as resources:
        if physical:
            try:
                handle = resources.enter_context(open_device(source))
            except PermissionError:
                raise ValueError(
                    "Read access to the physical device was denied. Check device permissions or use an acquired image."
                ) from None
            target = Target()
            disk = RawContainer(handle)
            resources.callback(disk.close)
            target.disks.add(disk)
        else:
            if not source.is_file():
                raise ValueError("The image must be a file mounted inside Host.")
            if source.suffix.casefold() == ".e01":
                target = Target()
                target.disks.add(resources.enter_context(open_ewf_disk(source)))
            else:
                if len(image_segments(source)) > 1:
                    raise ValueError("Select the first EWF segment (.E01).")
                target = Target.open(source, apply=False)
                for disk in target.disks:
                    resources.callback(disk.close)
        yield _resolve_filesystems(target, recovery_key, resources, empty_error)


def image_entry(target, partition, path):
    if not 1 <= partition <= len(target.filesystems):
        raise ValueError("Unknown file system.")
    fs = target.filesystems[partition - 1]
    if fs is None:
        raise ValueError(BITLOCKER_LOCKED)
    node = fs.path("/")
    if path == "/":
        return node
    if not path.startswith("/") or "\\" in path or "\x00" in path:
        raise ValueError("Invalid image path.")
    for name in path[1:].split("/"):
        if name in ("", ".", ".."):
            raise ValueError("Invalid image path.")
        node = node / name
        if node.is_symlink():
            raise ValueError("Links and reparse points cannot be followed.")
    return node


def entry_info(node):
    if node.is_symlink():
        return {"name": node.name, "kind": "link"}
    info = node.stat()

    def date(field):
        value = getattr(info, field, None)
        return datetime.fromtimestamp(value, UTC).isoformat() if value is not None else None

    return {
        "name": node.name,
        "kind": "directory" if node.is_dir() else "file" if node.is_file() else "special",
        "size": info.st_size,
        "created": date("st_birthtime"),
        "modified": date("st_mtime"),
    }


DIRECTORY_PAGE = 200
SORT_FIELDS = {"name", "kind", "size", "created", "modified"}


def browse(
    source,
    partition=0,
    path="/",
    offset=0,
    *,
    query="",
    kind="",
    sort="",
    descending=False,
    recovery_key="",
):
    if offset < 0:
        raise ValueError("Invalid directory offset.")
    if sort and sort not in SORT_FIELDS:
        raise ValueError("Unknown directory sort column.")
    with open_image(source, recovery_key=recovery_key) as target:
        partitions = target.partitions()
        if partition == 0:
            return {"partitions": partitions, "entries": []}
        directory = image_entry(target, partition, path)
        if not directory.is_dir():
            raise ValueError("Select a directory.")

        def children():
            for node in directory.iterdir():
                yield node
                if (
                    partitions[partition - 1]["type"] == "ntfs"
                    and path.casefold() == "/$extend"
                    and node.name.casefold() == "$usnjrnl"
                    and not node.is_symlink()
                ):
                    stream = node.with_name(node.name + ":$J")
                    try:
                        stream.stat()
                    except OSError:
                        continue
                    yield stream

        def matching_entries(nodes):
            term = query.casefold()
            for node in nodes:
                if term and term not in node.name.casefold():
                    continue
                try:
                    if kind == "directory" and (node.is_symlink() or not node.is_dir()):
                        continue
                    entry = entry_info(node)
                except (OSError, ValueError, OverflowError):
                    entry = {"name": node.name, "kind": "unreadable"}
                if not kind or entry["kind"] == kind:
                    yield entry

        stop = offset + DIRECTORY_PAGE + 1
        if sort:

            def key(entry):
                value = entry.get(sort)
                if isinstance(value, str):
                    value = value.casefold()
                directory = entry["kind"] == "directory"
                present = value is not None
                return (
                    directory if descending else not directory,
                    present if descending else not present,
                    value,
                    entry["name"].casefold(),
                    entry["name"],
                )

            select = nlargest if descending else nsmallest
            entries = select(stop, matching_entries(children()), key=key)[offset:]
        elif query or kind:
            entries = list(islice(matching_entries(children()), offset, stop))
        else:
            # The default listing can skip earlier entries without reading their metadata.
            entries = list(matching_entries(islice(children(), offset, stop)))
        return {
            "partitions": partitions,
            "entries": entries[:DIRECTORY_PAGE],
            "next": offset + DIRECTORY_PAGE if len(entries) > DIRECTORY_PAGE else None,
        }
