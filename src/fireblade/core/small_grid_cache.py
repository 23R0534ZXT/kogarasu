"""Optional, bounded row blocks for combining thousands of tiny verified analyses."""

import hashlib
import json
import os
import re
import stat
import uuid
import zlib
from pathlib import Path

import duckdb

from fireblade.core.models import View

PACK_LIMIT = 128 * 1024**2
BLOCK_LIMIT = 2 * 1024**2
PACK_NAME = re.compile(r"\.layout-rows-[0-9a-f]{32}\.bin")


def _signature(collection, document):
    path = Path(document["path"])
    if path.parent != collection.output / "analyses" or path.parent.is_symlink():
        return None
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or os.path.lexists(str(path) + ".wal"):
        return None
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _digest(document, payload, base_clock=None):
    description = [1, document["source"], document.get("view")]
    if base_clock is not None:
        description.append(base_clock)
    metadata = json.dumps(
        description,
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode()
    checksum = hashlib.sha256(metadata)
    checksum.update(payload)
    return checksum.hexdigest()


def _eligible(document):
    info = document["source"]
    count = int(info["rows"])
    width = len(info["headers"])
    if not (
        document.get("verification", {}).get("status") == "ok"
        and 0 < count <= 2048
        and 0 < width <= 128
        and count * width <= 16384
    ):
        return False
    if info.get("size", BLOCK_LIMIT) <= 256 * 1024:
        return True
    # Parser output can be a few KiB even when the collected evidence was
    # several MiB. Its actual table and the cell/character budgets below
    # bound the optional block independently of the size of the acquisition.
    working = info.get("working_path")
    if working and working != info.get("path"):
        try:
            return Path(working).stat().st_size <= 256 * 1024
        except OSError:
            pass
    return False


def capture_rows(case, document):
    """Read the exact imported strings and the timeline's chosen clock on its existing writer."""
    if not _eligible(document) or case.sparse:
        return None
    from fireblade.core.sparse_union import _time_sql

    try:
        info = document["source"]
        count, width = int(info["rows"]), len(info["headers"])
        view = document.get("view") or {}
        view = View.from_json(view if isinstance(view, str) else json.dumps(view))
        clock = _time_sql(case, view)
        columns = [case.column(i) for i in range(width)]
        # A small collected file can expand substantially in a parser. Never
        # materialize an oversized row in Python, or more than one bounded
        # block across all rows. Missing or excluded rows invalidate the block.
        lengths = "+".join(f"coalesce(length({column}),0)" for column in columns)
        fields = ",".join(columns)
        cursor = case.db.execute(
            f"SELECT __row_id,{clock},{fields} FROM events WHERE {lengths} <= 262144 "
            f"ORDER BY __row_id LIMIT {count + 1}"
        )
        rows, characters = [], 0
        while (row := cursor.fetchone()) is not None:
            characters += sum(len(value) for value in row[1:] if value is not None)
            if characters > 256 * 1024 or row[0] != len(rows) + 1:
                return None
            rows.append(row)
        if len(rows) != count:
            return None
        data = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
        # A dense family can reproduce the selected clock from its stored
        # original fields only when the verified input had no derived fields.
        return (
            (zlib.compress(data, level=1), not case.derived) if len(data) <= BLOCK_LIMIT else None
        )
    except (OSError, ValueError, TypeError, duckdb.Error):
        return None


def store_rows(collection, document, block, expected_signature=None):
    """Append a complete block before publishing its pointer in the collection receipt."""
    if block is None:
        return
    payload, base_clock = block
    try:
        signature = _signature(collection, document)
        if signature is None or expected_signature is not None and signature != expected_signature:
            return
        checksum = _digest(document, payload, base_clock)
        with collection._case_lock:
            pack = getattr(collection, "_layout_row_pack", None)
            if pack is None:
                used = sum(p.stat().st_size for p in collection.output.glob(".layout-rows-*.bin"))
                path = collection.output / f".layout-rows-{uuid.uuid4().hex}.bin"
            else:
                path, used, identity, known_size = pack
            if used + len(payload) > PACK_LIMIT:
                return
            if pack is not None and not stat.S_ISREG(path.lstat().st_mode):
                return
            with path.open("r+b" if pack else "xb") as handle:
                status = os.fstat(handle.fileno())
                current = (status.st_dev, status.st_ino)
                if (
                    status.st_nlink != 1
                    or pack
                    and (current != identity or status.st_size != known_size)
                ):
                    return
                offset = handle.seek(0, os.SEEK_END)
                if handle.write(payload) != len(payload):
                    return
            collection._layout_row_pack = path, used + len(payload), current, offset + len(payload)
            document["layout_rows"] = dict(
                pack=path.name,
                offset=offset,
                size=len(payload),
                signature=signature,
                sha256=checksum,
                base_clock=base_clock,
            )
    except (OSError, ValueError, TypeError):
        # A full volume or lost optional cache must leave the canonical analysis usable.
        return


def remember_existing(collection, case, document):
    """Amortize an older case's first merge while its verified original is already open."""
    try:
        if not _eligible(document) or case.sparse:
            return
        signature = _signature(collection, document)
        if signature and case.matches_source_info(document["source"]):
            store_rows(collection, document, capture_rows(case, document), signature)
    except (OSError, ValueError, TypeError):
        return


def read_rows(collection, document):
    """A missing, damaged, relocated or stale block falls back to the original database."""
    block = document.get("layout_rows")
    if not isinstance(block, dict):
        return None
    try:
        name, size, offset = block["pack"], block["size"], block["offset"]
        if (
            not isinstance(name, str)
            or not PACK_NAME.fullmatch(name)
            or type(size) is not int
            or not 0 < size <= BLOCK_LIMIT
            or type(offset) is not int
            or not 0 <= offset < PACK_LIMIT
        ):
            return None
        if not block.get("signature") or _signature(collection, document) != block["signature"]:
            return None
        path = collection.output / name
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        with path.open("rb") as handle:
            handle.seek(offset)
            payload = handle.read(size)
        base_clock = block.get("base_clock")
        if base_clock is not None and type(base_clock) is not bool:
            return None
        if len(payload) != size or _digest(document, payload, base_clock) != block["sha256"]:
            return None
        decoder = zlib.decompressobj()
        decoded = decoder.decompress(payload, BLOCK_LIMIT + 1)
        if len(decoded) > BLOCK_LIMIT or not decoder.eof or decoder.unused_data:
            return None
        rows = json.loads(decoded)
        width = len(document["source"]["headers"]) + 2
        if len(rows) != document["source"]["rows"] or any(
            not isinstance(row, list)
            or len(row) != width
            or type(row[0]) is not int
            or row[0] != i
            or any(value is not None and not isinstance(value, str) for value in row[1:])
            for i, row in enumerate(rows, 1)
        ):
            return None
        return rows if _signature(collection, document) == block["signature"] else None
    except (KeyError, OSError, TypeError, ValueError, OverflowError, zlib.error):
        return None
