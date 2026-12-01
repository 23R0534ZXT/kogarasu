"""Read-only navigation of supported disk images."""

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from heapq import nlargest, nsmallest
from itertools import islice
from pathlib import Path

from fireblade.core.disk import image_segments


@contextmanager
def open_image(source, *, empty_error="No supported file system was found in this image."):
    from dissect.target import Target, container

    source = Path(source)
    segments = image_segments(source)
    if not source.is_file():
        raise ValueError("The image must be a file mounted inside Host.")
    is_ewf = source.suffix.casefold() == ".e01"
    if not is_ewf and len(segments) > 1:
        raise ValueError("Select the first EWF segment (.E01).")
    with ExitStack() as resources:
        handles = [resources.enter_context(segment.open("rb")) for segment in segments]
        disk = container.open(handles if len(handles) > 1 else handles[0])
        resources.callback(disk.close)
        if is_ewf:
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
        target = Target()
        target.disks.add(disk)
        target.apply()
        if not target.filesystems:
            raise ValueError(empty_error)
        yield target


def image_entry(target, partition, path):
    if not 1 <= partition <= len(target.filesystems):
        raise ValueError("Unknown file system.")
    node = target.filesystems[partition - 1].path("/")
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
    source, partition=0, path="/", offset=0, *, query="", kind="", sort="", descending=False
):
    if offset < 0:
        raise ValueError("Invalid directory offset.")
    if sort and sort not in SORT_FIELDS:
        raise ValueError("Unknown directory sort column.")
    with open_image(source) as target:
        partitions = [
            {"index": index, "type": fs.__type__} for index, fs in enumerate(target.filesystems, 1)
        ]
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
