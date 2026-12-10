"""Keep row and cell annotations attached to raw records across grid layouts.

Layout row numbers are temporary. Canonical references use a raw analysis, its
original row number and an original column occurrence (or a common metadata field).
Notes on a field absent from another layout stay in the collection until that
field is displayed again; explicit deletions replace the previous annotation.
"""

import json
import threading
from bisect import bisect_right
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from itertools import islice
from pathlib import Path

from fireblade.core.analysis_storage import connect_analysis
from fireblade.core.collection_organization import (
    _split_too_wide,
    column_keys,
    source_groups,
)
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled, job_cancelled
from fireblade.core.sessions import MAX_SESSION_BYTES
from fireblade.core.sparse_union import FORMAT, PREFIX

ROW = ("row",)

_EMPTY_NOTES = OrderedDict()
_EMPTY_NOTES_LOCK = threading.Lock()
_EMPTY_NOTES_LIMIT = 65536
_EMPTY_NOTES_MAX_BYTES = 32 * 1024 * 1024
_EMPTY_NOTES_BYTES = 0


def _annotation_stamp(path):
    """A closed, checkpointed analysis can cache an empty annotation table."""
    path = Path(path)
    try:
        if Path(str(path) + ".wal").exists():
            return None
        info = path.stat()
        return str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    except OSError:
        return None


def _known_empty(stamp):
    with _EMPTY_NOTES_LOCK:
        if stamp not in _EMPTY_NOTES:
            return None
        _EMPTY_NOTES.move_to_end(stamp)
        return _EMPTY_NOTES[stamp][0]


def remember_empty_annotations(path, keys=(), *, identity=None, signature=None):
    """Seed the cache when a verified, newly created analysis is checkpointed.

    The caller has just acquired this grid on its own connection with no
    annotations. Still require the same file identity after closing it, and
    never infer emptiness from a receipt copied from another process.
    """
    global _EMPTY_NOTES_BYTES
    stamp = _annotation_stamp(path)
    if (
        stamp is None
        or (identity is not None and stamp[1:3] != identity)
        or (signature is not None and stamp != signature)
    ):
        return
    if sum(len(key[1]) for key in keys) > 1024:
        return
    # Approximate retained Python object cost conservatively; both entry
    # count and bytes are bounded even for 50k-grid collections.
    cost = 384 + 2 * len(stamp[0]) + sum(128 + 2 * len(key[1]) for key in keys)
    with _EMPTY_NOTES_LOCK:
        previous = _EMPTY_NOTES.pop(stamp, None)
        if previous:
            _EMPTY_NOTES_BYTES -= previous[1]
        _EMPTY_NOTES[stamp] = tuple(keys), cost
        _EMPTY_NOTES_BYTES += cost
        while len(_EMPTY_NOTES) > _EMPTY_NOTES_LIMIT or _EMPTY_NOTES_BYTES > _EMPTY_NOTES_MAX_BYTES:
            _, removed = _EMPTY_NOTES.popitem(last=False)
            _EMPTY_NOTES_BYTES -= removed[1]


def _read_annotations(path, settings):
    stamp = _annotation_stamp(path)
    empty = _known_empty(stamp)
    if empty is not None:
        return [], empty
    # connect_analysis verifies stored objects without loading the grid's
    # derived expression plug-ins or reading the source event table.
    with closing(connect_analysis(path, read_only=True)) as db:
        if settings:
            db.execute(f"SET memory_limit='{settings.memory_mb}MB'")
            db.execute(f"SET threads={settings.effective_threads}")
        result = db.execute("SELECT * FROM bookmarks")
        columns = [column[0] for column in result.description]
        notes = result.fetchall()
        derived = db.execute("SELECT value FROM metadata WHERE key='derived'").fetchone()
        keys = (
            tuple(("derived", item["name"]) for item in json.loads(derived[0])) if derived else ()
        )
    if "column_id" not in columns:
        notes = [(row, -1, note) for row, note in notes]
    if not notes and stamp is not None and _annotation_stamp(path) == stamp:
        remember_empty_annotations(path, keys, signature=stamp)
    return notes, keys


def _ranges(sources):
    result, first = [], 1
    for source in sources:
        count = source["source"]["rows"]
        result.append(dict(path=source["path"], first_row=first, rows=count))
        first += count
    return result


def source_ranges(report, document, raw):
    info = document["source"]
    if document["path"] in raw:
        return _ranges([document])
    if info.get("storage_format") == FORMAT:
        with Path(info["path"]).open("rb") as stream:
            content = stream.read(MAX_SESSION_BYTES + 1)
        if len(content) > MAX_SESSION_BYTES or sha256(content).hexdigest() != info.get("sha256"):
            raise ValueError(
                "The combined record references have changed or exceed their memory budget"
            )
        manifest = json.loads(content)
        if manifest.get("format") != FORMAT:
            raise ValueError("Invalid combined record references")
        # A portable import keeps the hashed source manifest byte-for-byte.
        # Its collection records the current path for each original database.
        relocation = report.get("portable_relocation", {})
        references = []
        for reference in manifest["sources"]:
            path = reference["path"]
            if path not in raw:
                path = relocation.get(path)
            if path not in raw:
                raise ValueError("The combined grid references an unknown source analysis")
            references.append(dict(reference, path=path))
        return references
    elif info.get("row_sources"):
        return info["row_sources"]
    else:
        # Legacy materialized CSV layouts use the same deterministic grouping
        # and source order. Refuse an unverifiable mapping rather than move a note
        # to a different record that happens to have the same displayed row ID.
        groups = source_groups(report, list(raw.values()))
        groups = _split_too_wide(groups, report.get("organization"), [])
        sources = groups.get(Path(info["path"]).stem)
        if sources is None:
            raise ValueError("Cannot resolve the original records of this older grid")
        return _ranges([source for source, _origin in sources])


def _layout(collection, document, raw):
    info = document["source"]
    references = source_ranges(collection.report, document, raw)
    if document["path"] in raw:
        return references, [("field", *key) for key in column_keys(info["headers"])]
    prefix = PREFIX if info.get("storage_format") == FORMAT else 3
    first, keys, known = 1, [("metadata", i) for i in range(prefix)], set()
    for reference in references:
        source = raw.get(reference.get("path"))
        if (
            source is None
            or reference.get("first_row") != first
            or reference.get("rows") != source["source"]["rows"]
        ):
            raise ValueError("Inconsistent original record references")
        first += reference["rows"]
        for key in column_keys(source["source"]["headers"]):
            if key not in known:
                known.add(key)
                keys.append(("field", *key))
    if first - 1 != info["rows"] or len(keys) != len(info["headers"]):
        raise ValueError("The grid's original records or columns do not match")
    return references, keys


def _annotation_tables(documents, settings):
    workers = (
        min(4, settings.effective_threads, max(1, settings.memory_mb // 128)) if settings else 1
    )
    if workers == 1 or len(documents) < 8:
        for document in documents:
            if job_cancelled():
                raise OperationCancelled()
            yield document, _read_annotations(document["path"], settings)
        return

    # On a cold restart each independent database needs its own validated
    # read-only handle. Limit both the handles and the outstanding note lists.
    bounded = replace(settings, threads=1, memory_mb=min(256, settings.memory_mb // workers))
    remaining = iter(documents)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="layout-notes") as pool:
        while batch := list(islice(remaining, workers)):
            if job_cancelled():
                raise OperationCancelled()
            futures = [pool.submit(_read_annotations, doc["path"], bounded) for doc in batch]
            for document, future in zip(batch, futures, strict=True):
                yield document, future.result()


def capture(collection, documents=None, progress=None):
    """Read only the annotation tables, not the grid's event data or derived plug-ins."""
    saved = {}
    for item in collection.report.get("row_annotations", []):
        saved.setdefault(item["source"], {})[(item["row"], tuple(item["field"]))] = item["note"]
    raw = {
        item["path"]: item
        for item in collection.report.get("raw_documents") or collection.report["documents"]
    }
    documents = collection.report["documents"] if documents is None else documents
    for index, (document, (notes, derived)) in enumerate(
        _annotation_tables(documents, collection.settings)
    ):
        if job_cancelled():
            raise OperationCancelled()
        if progress:
            progress(index, len(documents))
        if not notes and not saved:
            continue
        references, keys = _layout(collection, document, raw)
        keys += derived
        represented = set(keys) | {ROW}
        starts = [reference["first_row"] for reference in references]
        for reference in references:
            path = reference["path"]
            if path in saved:
                # A note absent from the current layout was explicitly deleted,
                # except when the original field is not represented in this view.
                saved[path] = {
                    key: note for key, note in saved[path].items() if key[1] not in represented
                }
                if not saved[path]:
                    del saved[path]
        for row, column, note in notes:
            if type(row) is not int or row < 1 or (column != -1 and not 0 <= column < len(keys)):
                raise ValueError("Invalid annotation record reference")
            position = bisect_right(starts, row) - 1
            if position < 0 or row >= starts[position] + references[position]["rows"]:
                raise ValueError("An annotated record is outside the original sources")
            field = ROW if column == -1 else keys[column]
            saved.setdefault(references[position]["path"], {})[
                (row - starts[position] + 1, field)
            ] = note
    return {
        (source, row, field): note
        for source, records in saved.items()
        for (row, field), note in records.items()
    }


def restore(collection, annotations, documents=None, progress=None, *, force=False):
    """Apply canonical references to the new layout, including deleted notes."""
    raw = {
        item["path"]: item
        for item in collection.report.get("raw_documents") or collection.report["documents"]
    }
    previous = {item["source"] for item in collection.report.get("row_annotations", [])}
    if not annotations and not previous and not force:
        return
    indexed = {}
    for (source, row, field), note in annotations.items():
        indexed.setdefault(source, []).append((row, field, note))
    documents = collection.report["documents"] if documents is None else documents
    for index, document in enumerate(documents):
        if progress:
            progress(index, len(documents))
        if job_cancelled():
            raise OperationCancelled()
        if (
            document["path"] in raw
            and document["path"] not in indexed
            and document["path"] not in previous
        ):
            continue
        references, keys = _layout(collection, document, raw)
        if (
            not any(reference["path"] in indexed for reference in references)
            and _known_empty(_annotation_stamp(document["path"])) is not None
        ):
            continue
        if (
            not force
            and document["path"] not in raw
            and not any(
                reference["path"] in indexed or reference["path"] in previous
                for reference in references
            )
        ):
            continue
        case = Case(document["path"], settings=collection.settings)
        try:
            keys += [("derived", definition["name"]) for definition in case.derived]
            columns = {key: column for column, key in enumerate(keys)} | {ROW: -1}
            records = []
            for reference in references:
                for row, field, note in indexed.get(reference["path"], []):
                    if not 1 <= row <= reference["rows"]:
                        raise ValueError("An annotation is outside its original source")
                    if field in columns:
                        records.append((reference["first_row"] + row - 1, columns[field], note))
            with case.operation():
                # Identical contents need no transaction. This keeps the database
                # stamp stable when a raw view is revisited and avoids rewriting
                # an entire bookmark table on every layout switch.
                if set(records) == set(
                    case.db.execute("SELECT row_id,column_id,note FROM bookmarks").fetchall()
                ):
                    continue
                case.db.execute("BEGIN")
                try:
                    case.db.execute("DELETE FROM bookmarks")
                    if records:
                        case.db.executemany("INSERT INTO bookmarks VALUES (?,?,?)", records)
                    case.db.execute("COMMIT")
                except BaseException:
                    case.db.execute("ROLLBACK")
                    raise
        finally:
            case.close()
    collection.report["row_annotations"] = [
        dict(source=source, row=row, field=list(field), note=note)
        for (source, row, field), note in sorted(annotations.items())
    ]
