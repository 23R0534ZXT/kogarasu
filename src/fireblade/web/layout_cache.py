"""Reuse materialized layouts while their original and generated files are unchanged.

The cache is an optimization, not a collection receipt. It is local to a collection,
bounded to one entry per merged mode and deliberately invalidated by relocation,
file replacement, a changed source manifest or additional reader output.
"""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from fireblade.core.collection_annotations import source_ranges
from fireblade.core.collection_organization import source_groups
from fireblade.core.sessions import MAX_SESSION_BYTES
from fireblade.core.sparse_union import sparse

_MODES = {"artifacts", "combined"}
_VERSION = 1


def _write_entry(path, entry):
    # The generated metadata can itself be large. Stream compact per-document
    # JSON from the C encoder and stop at the exact sidecar memory limit.
    temporary = None
    written = 0
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
    try:
        with tempfile.NamedTemporaryFile(
            "wb", dir=path.parent, suffix=".partial", delete=False
        ) as stream:
            temporary = Path(stream.name)

            def write(fragment):
                nonlocal written
                encoded = fragment.encode("utf-8", errors="backslashreplace")
                written += len(encoded)
                if written > MAX_SESSION_BYTES:
                    raise ValueError("Layout cache exceeds its memory budget")
                stream.write(encoded)

            write("{")
            for i, (key, value) in enumerate(entry.items()):
                write(("," if i else "") + encoder.encode(key) + ":")
                if key == "documents":
                    write("[")
                    for j, doc in enumerate(value):
                        write(("," if j else "") + encoder.encode(doc))
                    write("]")
                else:
                    write(encoder.encode(value))
            write("}")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _update(digest, value):
    digest.update(
        json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
    )
    digest.update(b"\n")


def _stamp(path, root):
    candidate = Path(path)
    resolved = candidate.resolve(strict=True)
    if (
        not resolved.is_relative_to(root)
        or candidate.is_symlink()
        or not resolved.is_file()
        or Path(str(resolved) + ".wal").exists()
    ):
        raise ValueError("Unstable layout file")
    info = resolved.stat()
    return [
        str(resolved),
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    ]


def _input_key(collection, raw):
    # A different family assignment or parser provenance can change the merged
    # values even if the raw analysis itself has not changed.
    origins = {
        output["analysis"]: [
            entry.get("path"),
            run.get("tool"),
            output.get("family"),
            output.get("csv"),
        ]
        for entry in collection.report.get("files", [])
        for run in entry.get("runs", [])
        for output in run.get("outputs", [])
        if output.get("analysis")
    }
    root = collection.output.resolve()
    digest = hashlib.sha256()
    _update(digest, _VERSION)
    for document in raw:
        path = document["path"]
        _update(digest, [path, document["source"], document.get("view"), origins.get(path)])
        _update(digest, _stamp(path, root))
    return digest.hexdigest()


def _generated_key(collection, raw, mode, documents, *, check_age=False):
    """Verify these grids cover each raw analysis exactly once, in their manifest.

    Stamp their own databases and manifest/CSV files, too: a cache cannot mask
    missing, replaced or modified layout data.
    """
    root = collection.output.resolve()
    report = {**collection.report, "organization": mode}
    expected = source_groups(report, raw)
    raw = {doc["path"]: doc for doc in raw}
    if not documents or len(documents) != len(expected):
        raise ValueError("Incomplete merged layout")
    digest = hashlib.sha256()
    _update(digest, [_VERSION, mode])
    covered = set()
    for doc in documents:
        if (
            doc["path"] in raw
            or doc.get("verification", {}).get("status") != "ok"
            or Path(doc["path"]).resolve().parent != root / "analyses"
        ):
            raise ValueError("Incomplete merged layout")
        info = doc["source"]
        source = Path(info["path"])
        if source.parent.parent != root / "results":
            raise ValueError("Unexpected merged layout provenance path")
        _update(digest, doc)
        _update(digest, _stamp(doc["path"], root))
        source_stamp = _stamp(source, root)
        _update(digest, source_stamp)
        if source.suffix.casefold() == ".json" and not sparse(info):
            # Recent dense grids also carry a compact hashed provenance
            # manifest. Legacy CSV unions can be larger than the investigation;
            # their cache is stamp-validated without re-reading the CSV.
            with source.open("rb") as stream:
                content = stream.read(MAX_SESSION_BYTES + 1)
            if len(content) > MAX_SESSION_BYTES or hashlib.sha256(content).hexdigest() != info.get(
                "sha256"
            ):
                raise ValueError("Merged layout provenance manifest changed")
        first = 1
        for ref in source_ranges(report, doc, raw):
            path = ref["path"]
            original = raw[path]["source"]
            if (
                path in covered
                or ref["first_row"] != first
                or ref["rows"] != original["rows"]
                or ("source_sha256" in ref and ref["source_sha256"] != original["sha256"])
            ):
                raise ValueError("Merged layout has changed record references")
            if check_age and Path(path).stat().st_mtime_ns > source_stamp[4]:
                # A legacy current layout can be adopted, but not if its raw
                # database was changed after the union's provenance was written.
                raise ValueError("A raw analysis changed after layout creation")
            covered.add(path)
            first += ref["rows"]
        if first - 1 != info["rows"]:
            raise ValueError("Merged layout has inconsistent row count")
    if covered != raw.keys():
        raise ValueError("Merged layout does not cover the current raw analyses")
    return digest.hexdigest()


class LayoutCache:
    def __init__(self, collection, raw):
        self.collection = collection
        self.raw = raw
        try:
            self.input_key = _input_key(collection, raw)
        except (OSError, ValueError, KeyError, TypeError):
            self.input_key = None

    def _path(self, mode):
        return self.collection.output / f".host-layout-cache-{mode}.json"

    def _read(self, mode):
        path = self._path(mode)
        try:
            if path.is_symlink() or path.stat().st_size > MAX_SESSION_BYTES:
                return None
            with path.open("rb") as stream:
                payload = stream.read(MAX_SESSION_BYTES + 1)
            if len(payload) > MAX_SESSION_BYTES:
                return None
            return json.loads(payload)
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def load(self, mode):
        if not self.input_key or mode not in _MODES:
            return None
        try:
            entry = self._read(mode)
            if not isinstance(entry, dict):
                return None
            if (
                entry["version"] != _VERSION
                or entry["input_key"] != self.input_key
                or entry["generated_key"]
                != _generated_key(self.collection, self.raw, mode, entry["documents"])
            ):
                return None
            return entry
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # An optional, stale, absent or moved cache must not stop the import.
            return None

    def remember_current(self, *, new_layout=False):
        report = self.collection.report
        mode = report.get("organization")
        if (
            not self.input_key
            or mode not in _MODES
            or report.get("split_grids")
            or report.get("organization_failures")
            or any("laid out as" in note for note in report.get("organization_notes") or [])
        ):
            return
        try:
            previous = self._read(mode)
            if (
                isinstance(previous, dict)
                and previous.get("version") == _VERSION
                and previous.get("input_key") != self.input_key
                and not new_layout
            ):
                # Never give a previously built union a new identity merely
                # because some of its original inputs were replaced or edited.
                return
            documents = report["documents"]
            entry = {
                "version": _VERSION,
                "input_key": self.input_key,
                "generated_key": _generated_key(
                    self.collection,
                    self.raw,
                    mode,
                    documents,
                    check_age=not new_layout and not isinstance(previous, dict),
                ),
                "documents": documents,
                "notes": report.get("organization_notes") or [],
            }
            if entry == previous:
                return
            # A sidecar never increases the session/collection metadata limits.
            # Cap each layout independently; an oversized cache simply isn't used.
            _write_entry(self._path(mode), entry)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass  # optional acceleration, never a publication requirement
