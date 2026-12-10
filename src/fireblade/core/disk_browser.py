"""Read-only navigation of supported disk images."""

import io
import os
import re
from bisect import bisect_right
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, timedelta, timezone
from heapq import nlargest, nsmallest
from itertools import islice
from pathlib import Path

from fireblade.core.disk import image_segments, open_device
from fireblade.core.timestamps import stat_time, time_from_ns

BITLOCKER_LOCKED = "This BitLocker volume requires its 48-digit recovery key."
BITLOCKER_REJECTED = "The recovery key did not unlock this BitLocker volume."
VIRTUAL_DISK_EXTENSIONS = {
    ".vhd": "vhd",
    ".vhdx": "vhdx",
    ".vdi": "vdi",
    ".qcow2": "qcow2",
    ".vmdk": "vmdk",
}
STANDALONE_REQUIRED = (
    "Cannot read this as a standalone disk image. "
    "Export a complete RAW or standalone virtual disk without parent or external dependencies."
)
NTFS_ARTIFACT_STREAMS = {
    "/$extend/$usnjrnl": ("$UsnJrnl-streams", "$J"),
    "/$secure": ("$Secure-streams", "$SDS"),
}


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
    by_partition: dict
    bitlocker: set
    incomplete: dict

    @property
    def filesystems(self):
        """Ordered filesystem sequence, including locked slots, for existing callers."""
        return list(self.by_partition.values())

    def partitions(self):
        result = []
        for index, fs in self.by_partition.items():
            kind = (
                fs.__type__
                if fs is not None
                else "BitLocker"
                if index in self.bitlocker
                else "Unavailable"
            )
            item = {"index": index, "type": kind}
            if index in self.incomplete:
                item["incomplete"] = True
            if index in self.bitlocker:
                item["bitlocker"] = True
                if fs is None:
                    item["locked"] = True
            result.append(item)
        return result


def _prepare_gpt_disk(disk):
    """Use the GPT header's logical sector geometry and inclusive LBA extents."""
    from dissect.target.volume import VolumeSystem
    from dissect.target.volumes.disk import DissectVolumeSystem
    from dissect.volume.disk import Disk

    disk.seek(0)
    mbr = disk.read(512)
    if mbr[510:512] != b"\x55\xaa" or 0xEE not in mbr[450:512:16]:
        return
    for sector_size in (512, 4096):
        disk.seek(sector_size)
        if disk.read(8) == b"EFI PART":
            break
    else:
        return

    class GptVolumeSystem(DissectVolumeSystem):
        def __init__(self, stream):
            stream.seek(0)
            self._disk = Disk(stream, sector_size=sector_size)
            for part in self._disk.partitions:
                entry = part.raw
                if hasattr(entry, "last_lba"):
                    # Dissect Volume 3.18 excludes the final LBA.
                    part.size = (entry.last_lba - entry.first_lba + 1) * sector_size
            VolumeSystem.__init__(self, stream, serial=self._disk.serial)

    disk.vs = GptVolumeSystem(disk)


def _number_mbr_volumes(disk):
    """MBR slots 1–4 are primary; extended-chain logical volumes start at 5."""
    from dissect.volume.disk.schemes import MBR

    scheme = getattr(getattr(disk.vs, "_disk", None), "scheme", None)
    if not isinstance(scheme, MBR):
        return
    primary = {
        entry.sector_ofs * scheme.sector_size: index
        for index, entry in enumerate(scheme.mbr.part, 1)
        if entry.type
    }
    logical = 5
    for volume in disk.vs.volumes:
        if volume.offset in primary:
            volume.number = primary[volume.offset]
        else:
            volume.number = logical
            logical += 1


def _resolve_filesystems(target, recovery_key, resources, empty_error):
    """Keep regular filesystems and stable slots for each BitLocker partition.

    Dissect's automatic encrypted-volume manager uses a process-wide keychain.
    Open these partitions directly so a key belongs only to its caller.
    """
    from dissect.fve import bde
    from dissect.fve.exception import Error as FveError
    from dissect.target import filesystem

    for disk in target.disks:
        _prepare_gpt_disk(disk)
        disk.seek(0)
    target.disks.apply()
    for disk in target.disks:
        _number_mbr_volumes(disk)
    original_volumes = list(target.volumes)
    encrypted = []
    regular = []
    short_volumes = {}
    for volume in original_volumes:
        available = max(0, volume.disk.size - volume.offset)
        if volume.size > available:
            short_volumes[id(volume)] = (
                "Incomplete disk image: partition extends beyond the available bytes."
            )
            if available < 512:
                continue
        if volume.size >= 512 and bde.is_bde_volume(volume):
            encrypted.append(volume)
        else:
            regular.append(volume)
    target.volumes.entries[:] = regular
    target.volumes.apply()
    target.filesystems.apply()
    resolved = {}
    unlocked = 0
    for volume in encrypted:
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
        resolved[id(volume)] = fs
    # Keep the original partition order. Appending all encrypted volumes
    # after clear ones mislabels an earlier BitLocker partition as the later
    # clear filesystem in both collection provenance and explorer selection.
    slots = {}
    # Only actual partition tables reserve numbers. Dissect also creates a
    # synthetic whole-disk volume for a standalone LVM physical volume.
    next_index = max((vol.number or 0 for vol in original_volumes if vol.vs), default=0) + 1
    bitlocker = set()
    incomplete = {}
    seen = set()
    for volume in original_volumes:
        index = volume.number
        if not index or index in slots:
            index = next_index
            next_index += 1
        if id(volume) in short_volumes:
            incomplete[index] = short_volumes[id(volume)]
            slots[index] = None
        if id(volume) in resolved:
            bitlocker.add(index)
            slots[index] = resolved[id(volume)]
            continue
        fs = getattr(volume, "fs", None)
        if fs is not None and id(fs) not in seen:
            if fs.__type__ == "fat" and fs.fatfs.total_sectors * fs.fatfs.sector_size > volume.size:
                reason = "Incomplete disk image: FAT volume exceeds the available bytes."
                if volume.vs is None:
                    raise ValueError(reason)
                incomplete[index] = reason
            slots[index] = fs
            seen.add(id(fs))
    # Dissect may also have found logical volumes or nested filesystems that
    # do not have a filesystem directly attached to the original volume.
    next_index = max(next_index, max(slots, default=0) + 1)
    for fs in target.filesystems:
        if id(fs) not in seen:
            slots[next_index] = fs
            next_index += 1
            seen.add(id(fs))
    if encrypted and recovery_key and not unlocked:
        raise ValueError(BITLOCKER_REJECTED)
    if not any(fs is not None for fs in slots.values()):
        raise ValueError(BITLOCKER_LOCKED if encrypted else empty_error)
    return DiskView(list(target.disks), slots, bitlocker, incomplete)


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


class _StandaloneImageStream(io.BufferedReader):
    @property
    def name(self):
        # The Dissect virtual-disk readers use a stream's pathname to locate
        # parent images or external extents implicitly. This operation records
        # only the selected image, so it accepts self-contained files only.
        return None


@contextmanager
def open_file_disk(source):
    """Open one self-contained disk file, owning the read-only media handle."""
    from dissect.target import container
    from dissect.target.exceptions import ContainerError

    source = Path(source)
    expected = VIRTUAL_DISK_EXTENSIONS.get(source.suffix.casefold())
    with ExitStack() as resources:
        handle = resources.enter_context(source.open("rb", buffering=0))
        stream = resources.enter_context(_StandaloneImageStream(handle))
        try:
            disk = container.open(stream)
        except ContainerError as exc:
            raise ValueError(STANDALONE_REQUIRED) from exc
        resources.callback(disk.close)
        kind = disk.__type__
        if expected and expected != kind:
            raise ValueError(f"The selected file is not a {expected.upper()} disk image.")
        if kind == "ewf":
            raise ValueError("Select the first EWF segment (.E01).")
        if kind == "vhd" and disk.vhd.disk.footer.disk_type not in (2, 3):
            raise ValueError(STANDALONE_REQUIRED)
        if kind == "vdi" and int(disk.vdi.type) not in (1, 2):
            raise ValueError(STANDALONE_REQUIRED)
        if kind == "vmdk":
            disks = disk.vmdk.disks
            descriptor = getattr(disks[0], "descriptor", None) if len(disks) == 1 else None
            if (
                descriptor is None
                or len(descriptor.extents) != 1
                or descriptor.attr.get("parentCID") != "ffffffff"
                or descriptor.extents[0].sectors != disks[0].sector_count
            ):
                raise ValueError(STANDALONE_REQUIRED)
        yield disk


def _numbered_split_disk(handles):
    from dissect.target.containers.split import SplitContainer

    class NumberedSplitContainer(SplitContainer):
        def read(self, length=-1):
            if length < 0:
                length = self.size - self.tell()
            return super().read(length)

        def _read_partial(self, length):
            # Dissect Target 3.25.1 advances to the next segment one byte
            # before its start. Resolve the actual logical offset instead.
            index = bisect_right(self.offsets, self._roffset) - 1
            stream = self._fhs[index]
            stream.seek(self._roffset - self.offsets[index])
            return stream.read(length)

    return NumberedSplitContainer(handles)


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
                segments = image_segments(source)
                if len(segments) > 1:
                    if not source.suffix[1:].isdigit():
                        raise ValueError("Select the first EWF segment (.E01).")
                    # Dissect's split container does not own/close its backing
                    # files. Keep every numbered segment in this read-only
                    # context, in numeric order, so a gap cannot truncate it.
                    target = Target()
                    handles = [resources.enter_context(segment.open("rb")) for segment in segments]
                    disk = _numbered_split_disk(handles)
                    resources.callback(disk.close)
                    target.disks.add(disk)
                else:
                    target = Target()
                    target.disks.add(resources.enter_context(open_file_disk(source)))
        yield _resolve_filesystems(target, recovery_key, resources, empty_error)


def _valid_data_stream(stream, size, valid, filesystem):
    """Uninitialized allocations read as zeroes through the logical file."""
    from dissect.util.stream import RangeStream

    if not 0 <= valid <= size:
        raise ValueError(f"Invalid {filesystem} valid data length.")

    class LogicalStream(RangeStream):
        def _read(self, offset, length):
            length = min(length, self.size - offset)
            initialized = max(0, min(length, valid - offset))
            data = super()._read(offset, initialized) if initialized else b""
            if len(data) != initialized:
                raise EOFError(f"Incomplete initialized {filesystem} file data.")
            return data + bytes(length - initialized)

    return LogicalStream(stream, 0, size)


def image_root(fs):
    if fs.__type__ == "ntfs":
        from dissect.ntfs.c_ntfs import ATTRIBUTE_TYPE_CODE
        from dissect.target.filesystems.ntfs import NtfsFilesystemEntry
        from dissect.target.helpers.fsutil import TargetPath

        class NtfsFile(NtfsFilesystemEntry):
            def open(self, name=""):
                stream = super().open(name)
                if self.is_symlink():
                    return stream
                attrs = self.entry.attributes.find(name or self.ads, ATTRIBUTE_TYPE_CODE.DATA)
                if attrs.header.resident:
                    return stream
                # Only the extent starting at VCN zero carries the stream sizes.
                base = next((a.header for a in attrs if a.header.lowest_vcn == 0), None)
                if base is None:
                    raise ValueError("Missing initial NTFS data extent.")
                valid = base.header.Form.Nonresident.ValidDataLength
                if valid == base.size:
                    return stream
                return _valid_data_stream(stream, base.size, valid, "NTFS")

        class NtfsPath(TargetPath):
            def get(self):
                entry = super().get()
                if type(entry) is NtfsFilesystemEntry:
                    self._entry = NtfsFile(fs, str(self), entry.entry)
                return self._entry

        return NtfsPath(fs, "/")

    if fs.__type__ != "exfat":
        return fs.path("/")

    from dissect.target.filesystems.exfat import ExfatFilesystemEntry
    from dissect.target.helpers.fsutil import TargetPath

    class ExfatFile(ExfatFilesystemEntry):
        def open(self):
            valid = self.entry[0].stream.valid_data_length
            return _valid_data_stream(super().open(), self.size, valid, "exFAT")

    class ExfatPath(TargetPath):
        def get(self):
            entry = super().get()
            if type(entry) is ExfatFilesystemEntry and entry.is_file():
                if entry.entry[0].stream.valid_data_length < entry.size:
                    self._entry = ExfatFile(fs, entry.path, entry.entry)
            return self._entry

    return ExfatPath(fs, "/")


def image_entry(target, partition, path):
    if partition not in target.by_partition:
        raise ValueError("Unknown file system.")
    fs = target.by_partition[partition]
    if fs is None:
        raise ValueError(
            BITLOCKER_LOCKED if partition in target.bitlocker else target.incomplete[partition]
        )
    node = image_root(fs)
    if path == "/":
        return node
    if not path.startswith("/") or "\\" in path or "\x00" in path:
        raise ValueError("Invalid image path.")
    for name in path[1:].split("/"):
        if name in ("", ".", ".."):
            raise ValueError("Invalid image path.")
        node = node / name
        if is_volume_label(node):
            raise ValueError("A FAT volume label is not a regular file or directory.")
        if node.is_symlink():
            raise ValueError("Links and reparse points cannot be followed.")
    return node


def is_volume_label(node):
    """Dissect 3.25.1 exposes FAT volume-ID directory entries as regular files."""
    return (
        getattr(getattr(node, "_fs", None), "__type__", None) == "fat"
        and node.get().entry.is_volume_id()
    )


def ntfs_artifact_stream(node):
    """Known NTFS metadata streams that have independent built-in readers."""
    if getattr(getattr(node, "_fs", None), "__type__", None) != "ntfs":
        return None
    named = NTFS_ARTIFACT_STREAMS.get(str(node).casefold())
    if not named or node.is_symlink():
        return None
    directory, attribute = named
    return node.with_name(node.name + ":" + attribute), directory, attribute


def disk_entry_times(node, info):
    """Keep the media timestamp precision, not the adapter's rounded float."""
    fs = getattr(node, "_fs", None)
    if getattr(fs, "__type__", None) == "ext":
        # Linux ext inodes use a signed 32-bit seconds field, plus two epoch
        # bits and nanoseconds when the inode actually contains the extra field.
        inode = node.get().entry.inode
        extra_bytes = min(fs.extfs.sb.s_inode_size - 128, inode.i_extra_isize)

        def inode_clock(low, extra):
            seconds = low - (1 << 32) if low & (1 << 31) else low
            seconds += (extra & 3) << 32
            return time_from_ns(seconds * 1_000_000_000 + (extra >> 2))

        return {
            "modified": inode_clock(inode.i_mtime, inode.i_mtime_extra if extra_bytes >= 12 else 0),
            "accessed": inode_clock(inode.i_atime, inode.i_atime_extra if extra_bytes >= 16 else 0),
            "changed": inode_clock(inode.i_ctime, inode.i_ctime_extra if extra_bytes >= 8 else 0),
            "created": (
                inode_clock(inode.i_crtime, inode.i_crtime_extra if extra_bytes >= 24 else 0)
                if extra_bytes >= 20
                else None
            ),
        }
    if getattr(fs, "__type__", None) == "fat":
        from dissect.util.ts import dostimestamp

        # FAT stores local clocks without an offset. Zero dates indicate absent
        # fields, while a zero time on a recorded date means midnight.
        entry = getattr(node.get().entry, "dirent", None)
        return {
            "accessed": (
                dostimestamp(entry.DIR_LstAccDate << 16).date().isoformat()
                if entry and entry.DIR_LstAccDate
                else None
            ),
            "created": (
                dostimestamp(
                    entry.DIR_CrtDate << 16 | entry.DIR_CrtTime, entry.DIR_CrtTimeTenth
                ).isoformat()
                if entry and entry.DIR_CrtDate
                else None
            ),
            "modified": (
                dostimestamp(entry.DIR_WrtDate << 16 | entry.DIR_WrtTime).isoformat()
                if entry and entry.DIR_WrtDate
                else None
            ),
        }
    if getattr(fs, "__type__", None) == "exfat":
        # The Dissect exFAT stat adapter exposes creation as ctime and converts
        # its centisecond-resolution clocks through floating-point seconds.
        # Read the already-decoded directory metadata directly so a recorded
        # creation time is not lost and 10 ms does not gain invented nanoseconds.
        from dissect.util.ts import dostimestamp

        metadata = node.get().entry[0].metadata

        def clock(value, centiseconds, zone):
            if not value:
                return None
            instant = dostimestamp(value, centiseconds)
            if not zone & 0x80:
                # An absent timezone-valid flag means the recorded clock is
                # local with an unknown offset, not UTC. Retain that evidence
                # as offset-free ISO rather than inventing a timezone.
                return instant.isoformat()
            offset = fs.exfat._utc_timezone(zone)["offset"]
            instant = instant.replace(tzinfo=timezone(timedelta(minutes=offset)))
            return instant.astimezone(UTC).isoformat()

        clocks = {
            "created": clock(
                metadata.create_time, metadata.create_offset, metadata.create_timezone
            ),
            "modified": clock(
                metadata.modified_time, metadata.modified_offset, metadata.modified_timezone
            ),
        }
        if hasattr(metadata, "access_time"):
            clocks["accessed"] = clock(metadata.access_time, 0, metadata.access_timezone)
        return clocks
    clocks = {
        "created": stat_time(info, "st_birthtime"),
        "modified": stat_time(info, "st_mtime"),
        "accessed": stat_time(info, "st_atime"),
    }
    if getattr(fs, "__type__", None) == "ntfs":
        # Dissect's stat ctime aliases creation. The MFT records inode change
        # separately in the STANDARD_INFORMATION attribute.
        stdinfo = node.get().entry.attributes.STANDARD_INFORMATION
        clocks["changed"] = time_from_ns(stdinfo.last_change_time_ns)
    elif fs is None and os.name == "posix":
        clocks["changed"] = stat_time(info, "st_ctime")
    return clocks


def entry_info(node):
    if node.is_symlink():
        return {"name": node.name, "kind": "link"}
    info = node.stat()

    return {
        "name": node.name,
        "kind": "directory" if node.is_dir() else "file" if node.is_file() else "special",
        "size": info.st_size,
        **disk_entry_times(node, info),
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
                try:
                    if is_volume_label(node):
                        continue
                except (OSError, ValueError, OverflowError):
                    # Let the entry metadata path below report an unreadable
                    # item, rather than hiding it as a volume label.
                    pass
                yield node
                named = ntfs_artifact_stream(node)
                if named:
                    stream, _directory, _attribute = named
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
