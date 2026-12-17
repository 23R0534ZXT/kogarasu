"""Resolve stable timeline evidence to its position in the currently open case grids."""

import json
from functools import lru_cache
from pathlib import Path

from fireblade.core import case_workspace
from fireblade.core.collection_annotations import source_ranges
from fireblade.core.models import View


@lru_cache(maxsize=32)
def _load_clocks(folder, revision):
    return case_workspace.load(folder).get("timeline_clocks", {})


def saved_clocks(folder):
    # Scrolling should not revalidate a case's entire tracking log on every page.
    try:
        meta = case_workspace.path_of(folder).stat()
    except FileNotFoundError:
        return {}
    return _load_clocks(folder, (meta.st_ino, meta.st_mtime_ns, meta.st_size))


def clock_path(folder, path):
    """Use a case-relative reference wherever the case owns the analysis."""
    path = Path(path)
    return path.relative_to(folder).as_posix() if path.is_relative_to(folder) else str(path)


def source_entries(data, folder, analyses, *, active_grids=False):
    """Expand a splittable family to the same original sources in either layout.

    An explicitly filtered or legacy per-grid query needs the actual active grid.
    The ordinary timeline is evidence-oriented: only its jump target changes.
    """
    families = {}
    if not active_grids:
        for collection in data["collections"]:
            manifest = Path(collection["path"]) / "collection.json"
            if not manifest.is_file():
                continue
            try:
                report = json.loads(manifest.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            if not isinstance(report, dict) or report.get("organization") != "artifacts":
                continue
            raw = {doc["path"]: doc for doc in report.get("raw_documents", [])}
            if not raw:
                continue
            for doc in report["documents"]:
                if doc["path"] in raw:
                    continue
                try:
                    refs = source_ranges(report, doc, raw)
                    if len(refs) > 1:
                        first = 1
                        parts = []
                        for ref in refs:
                            member = raw[ref["path"]]
                            if (
                                ref["first_row"] != first
                                or ref["rows"] != member["source"]["rows"]
                                or not Path(member["path"]).is_file()
                            ):
                                break
                            parts.append((member, first - 1))
                            first += ref["rows"]
                        else:
                            if first - 1 == doc["source"]["rows"]:
                                families[doc["path"]] = parts
                except (KeyError, OSError, ValueError):
                    continue  # Older grids without a verifiable row map remain readable as grids.
    entries = []
    for grid in analyses:
        if not grid["found"]:
            continue
        members = families.get(grid["recorded_path"])
        if members:
            for doc, offset in members:
                entries.append(
                    dict(
                        grid,
                        path=doc["path"],
                        source_info=doc["source"],
                        view=doc.get("view") or {},
                        grid_path=grid["path"],
                        grid_view=grid.get("view") or {},
                        row_offset=offset,
                        clock_path=clock_path(folder, doc["path"]),
                    )
                )
        else:
            entries.append(
                dict(
                    grid,
                    grid_path=grid["path"],
                    row_offset=0,
                    clock_path=clock_path(folder, grid["path"]),
                )
            )
    return entries


def view_for(entry, respect_filters, shown, shown_index):
    stored = entry.get("view") or {}
    if respect_filters:
        if shown is not None and entry["index"] == shown_index:
            return shown
        if stored:
            return View.from_json(json.dumps(stored))
    return View(timestamp_columns=list(stored.get("timestamp_columns") or []))


def filter_family(store, grid, members, view):
    """Apply merged-grid predicates to original file rows through verified offsets."""
    where, args = grid.where(view)
    if not where:
        return
    ids = list(members)
    offsets = [members[i]["row_offset"] if i in members else 0 for i in range(len(store.sources))]
    store.db.execute("CREATE TEMP TABLE visible_rows(id BIGINT)")
    try:
        # Keep the query in the active grid where all its columns and bookmarks exist.
        with grid.operation():
            rows = grid.db.execute("SELECT __row_id FROM events" + where, args)
            while batch := rows.fetchmany(8192):
                grid.check_cancelled()
                store.db.execute(
                    "INSERT INTO visible_rows SELECT unnest(?::BIGINT[])", [[r[0] for r in batch]]
                )
        store.db.execute(
            "DELETE FROM events WHERE source IN (SELECT unnest(?::INTEGER[])) AND "
            "row_id + list_extract(?::BIGINT[], source + 1) NOT IN (SELECT id FROM visible_rows)",
            [ids, offsets],
        )
        for i in ids:
            store.measure_source(store.sources[i])
    finally:
        store.db.execute("DROP TABLE visible_rows")


def input_identity(entry):
    info = entry["source_info"]
    return (
        entry["path"],
        entry["clock_path"],
        info.get("path"),
        info.get("sha256"),
        info.get("rows"),
        tuple(info.get("headers") or ()),
        tuple((entry.get("view") or {}).get("timestamp_columns") or ()),
    )


def file_stamps(paths):
    """Include WAL changes as well as replaced or checkpointed databases."""
    stamps = []
    for path in paths:
        for item in (Path(path), Path(str(path) + ".wal")):
            try:
                meta = item.stat()
                stamps.append((meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns))
            except FileNotFoundError:
                stamps.append(None)
    return stamps


def stored_identity(identity):
    return sorted(json.dumps(item, ensure_ascii=True) for item in identity)


_INDEX_VERSION = 3


def save_index(store):
    store.db.execute(
        "CREATE TABLE IF NOT EXISTS host_index_metadata (id INTEGER PRIMARY KEY, payload VARCHAR)"
    )
    store.db.execute(
        "INSERT OR REPLACE INTO host_index_metadata VALUES (1, ?)",
        [
            json.dumps(
                {
                    "version": _INDEX_VERSION,
                    "choices": store.host_choices,
                    "identity": stored_identity(store.host_identity),
                    "files": store.host_files,
                    "stamps": store.host_stamps,
                    "sources": store.sources,
                    "host_sources": store.host_sources,
                }
            )
        ],
    )


def load_index(store, entries, choices):
    result = store.db.execute("SELECT payload FROM host_index_metadata WHERE id=1").fetchone()
    if not result:
        return False
    metadata = json.loads(result[0])
    if not isinstance(metadata, dict):
        return False
    sources = metadata.get("sources")
    host_sources = metadata.get("host_sources")
    if not all(
        isinstance(items, list) and all(isinstance(item, dict) for item in items)
        for items in (sources, host_sources)
    ):
        return False
    by_path = {entry["path"]: entry for entry in entries}
    files = sorted({entry[field] for entry in entries for field in ("path", "grid_path")})
    stamps = [list(stamp) if stamp is not None else None for stamp in file_stamps(files)]
    if (
        metadata.get("version") != _INDEX_VERSION
        or metadata["choices"] != choices
        or metadata["identity"] != stored_identity({input_identity(entry) for entry in entries})
        or metadata["files"] != files
        or metadata["stamps"] != stamps
        or not len(entries) == len(by_path) == len(sources) == len(host_sources)
        or {source["path"] for source in sources} != by_path.keys()
    ):
        return False
    store.sources = sources
    store.host_sources = host_sources
    store.host_choices = choices
    return True
