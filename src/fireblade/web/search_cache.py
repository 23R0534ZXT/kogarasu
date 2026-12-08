"""A bounded, process-local cache of read-only search result pages."""

import json
import threading
from collections import OrderedDict
from pathlib import Path


def file_identity(path):
    """Notice replacement, removal, and checkpointed writes."""
    try:
        stat = Path(path).stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
    except OSError:
        return None


def search_identity(record, entries):
    return (
        record.get("id"),
        record.get("revision"),
        record.get("name"),
        tuple(
            (
                item["index"],
                item.get("closed", False),
                item["recorded_path"],
                item["label"],
                file_identity(item["path"]) if item["found"] else None,
                # Reading a row may create its index, and saving bookmarks/layouts also
                # writes a WAL. Neither changes the searchable source values. The Host's
                # explicit derived-column mutation invalidates its case cache instead.
            )
            for item in entries
        ),
    )


class SearchCache:
    """Bound by both entry count and serialized bytes; return independent snapshots."""

    def __init__(self, max_entries=64, max_bytes=24 * 1024 * 1024):
        self.entries = OrderedDict()
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.size = 0
        self.lock = threading.RLock()

    def get(self, key):
        with self.lock:
            value = self.entries.get(key)
            if value is None:
                return None
            self.entries.move_to_end(key)
        return json.loads(value)

    def put(self, key, result):
        value = json.dumps(result, ensure_ascii=True).encode("ascii")
        if len(value) > self.max_bytes:
            return
        with self.lock:
            self.size -= len(self.entries.pop(key, b""))
            self.entries[key] = value
            self.size += len(value)
            while len(self.entries) > self.max_entries or self.size > self.max_bytes:
                self.size -= len(self.entries.popitem(last=False)[1])

    def invalidate_case(self, identifier):
        with self.lock:
            for key in list(self.entries):
                if key[0][0] == identifier:
                    self.size -= len(self.entries.pop(key))
