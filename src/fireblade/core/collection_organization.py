"""Stream heterogeneous collection results into artifact tabs or one grouped table."""

import hashlib
import json
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
from pathlib import Path

import duckdb

from fireblade.core.encodings import filesystem_display
from fireblade.core.engine import Case
from fireblade.core.layout_preview import discard_preview, enable_preview, rows_written
from fireblade.core.models import View

ARTIFACTS = {
    "EvtxECmd": "EVTX",
    "AmcacheParser": "Amcache",
    "AppCompatCacheParser": "AppCompatCache",
    "PECmd": "Prefetch",
    "MFTECmd": "MFT et USN",
    "RECmd": "Registre",
    "LECmd": "Raccourcis LNK",
    "JLECmd": "Jump Lists",
    "SrumECmd": "SRUM",
    "SRUM": "SRUM",
    "WxTCmd": "Windows Timeline",
    "RBCmd": "Corbeille",
    "RecentFileCacheParser": "RecentFileCache",
    "SQLECmd": "SQLite",
    "LinuxLogs": "Journaux Linux",
    "native": "Exports CSV",
    "Shellbags": "Shellbags",
    "WebCache": "WebCache",
}


def artifact_name(tool, output):
    name = Path(output).name.casefold()
    if tool == "native":
        for token, label in [
            ("shellbag", "Shellbags"),
            ("jumplist", "Jump Lists"),
            ("jlecmd", "Jump Lists"),
            ("amcache", "Amcache"),
            ("evtx", "EVTX"),
            ("prefetch", "Prefetch"),
            ("pecmd", "Prefetch"),
            ("srum", "SRUM"),
            ("mftecmd", "MFT et USN"),
        ]:
            if token in name:
                return label
    if tool == "RECmd" and any(
        word in Path(output).name.casefold() for word in ("shellbag", "bagmru")
    ):
        return "Shellbags"
    return ARTIFACTS.get(tool, tool)


def column_keys(headers):
    occurrences = {}
    keys = []
    for header in headers:
        index = occurrences.get(header, 0)
        keys.append((header, index))
        occurrences[header] = index + 1
    return keys


# Old layouts used this limit to split families. New layouts keep one grid
# and use compact storage instead. The legacy split is still used to resolve
# pre-existing receipts which did not store their original row ranges.
MAX_COLUMNS = 3000
MAX_SPLIT_GRIDS = 400
MAX_INLINE_REFERENCE_BYTES = 8 * 1024**2
MERGE_BATCH_ROWS = 65_536


def _merge_batch_bytes(memory_mb):
    """Reduce repeated scans when memory allows a wider range of rows."""
    budget = memory_mb * 1024**2
    return min(64 * 1024**2, max(16 * 1024**2, budget // 16), budget // 4)


def _union_width(sources):
    keys = set()
    for document, _origin in sources:
        keys.update(column_keys(list((document.get("source") or {}).get("headers") or ())))
    return len(keys)


def _split_too_wide(groups, mode, notes):
    result, used = {}, set()
    for title, sources in groups.items():
        width = _union_width(sources)
        if width <= MAX_COLUMNS:
            result[title] = sources
            used.add(title.casefold())
            continue
        shapes = {}
        for document, origin in sources:
            columns = tuple((document.get("source") or {}).get("headers") or ())
            shapes.setdefault((origin[0], columns), []).append((document, origin))
        if len(shapes) > MAX_SPLIT_GRIDS:
            # Hundreds of shapes would fill the case with grids: the merge stays, as wide as it is.
            result[title] = sources
            used.add(title.casefold())
            continue
        parts = _named_schemas(shapes)
        for name, members in parts.items():
            base, number = name, 2
            while name.casefold() in used or name in groups:
                name = f"{base} ({number})"
                number += 1
            used.add(name.casefold())
            result[name] = members
        notes.append(
            f"{title}: {width} columns together, laid out as {len(parts)} grid(s) of files "
            "with identical columns"
        )
    return result


def _named_schemas(groups):
    """Give each (family, columns) group a unique, file-safe name: the family and its first columns."""
    per_family = {}
    for family, _columns in groups:
        per_family[family] = per_family.get(family, 0) + 1
    named, used = {}, set()
    for (family, columns), sources in groups.items():
        title = family
        if per_family[family] > 1:
            first = ", ".join(columns[:3]) + (f" +{len(columns) - 3}" if len(columns) > 3 else "")
            title = f"{family} · {first}"
        title = "".join(c if c.isalnum() or c in " ._+,-·" else "_" for c in title)[:100].strip()
        base, number = title or family, 2
        title = base
        while title.casefold() in used:
            title = f"{base} ({number})"
            number += 1
        used.add(title.casefold())
        named[title] = sources
    return named


def source_groups(report, originals):
    """The deterministic source order, also used to resolve older row references."""
    mode = report.get("organization", "files")
    origins = {}
    for entry in report["files"]:
        for run in entry.get("runs", []):
            for output in run.get("outputs", []):
                if output.get("analysis"):
                    origins[output["analysis"]] = (
                        output.get("family") or artifact_name(run["tool"], output["csv"]),
                        # The merged grids store this as text: an undecodable POSIX
                        # name gets the same UTF-8-safe label as its own grid.
                        filesystem_display(entry["path"]),
                        run["tool"],
                    )
    groups = {}
    for document in originals:
        origin = origins.get(document["path"])
        if origin is None:
            raise ValueError("Provenance de résultat absente ; organisation refusée")
        if mode == "schemas":
            # Files of one family with exactly the same columns make one grid, whatever their
            # number: the table does not get wider, and a thousand files rarely have a thousand
            # different shapes.
            columns = tuple((document.get("source") or {}).get("headers") or ())
            key = (origin[0], columns)
        else:
            key = origin[0] if mode == "artifacts" else "Collecte complète"
        groups.setdefault(key, []).append((document, origin))
    if mode == "schemas":
        groups = _named_schemas(groups)
    return groups


def _label(header, used):
    label, number = header, 2
    while label.casefold() in used:
        label = f"{header} ({number})"
        number += 1
    used.add(label.casefold())
    return label


def _dense_schema(sources):
    from fireblade.core.collection import check_cancel

    headers, positions, used = [], {}, set()
    for document, _origin in sources:
        check_cancel()
        for key in column_keys(document["source"]["headers"]):
            if key not in positions:
                positions[key] = len(headers)
                headers.append(_label(key[0], used))
    metadata = []
    for base in ("Artefact", "Fichier source", "Parseur"):
        label, number = base, 2
        while label.casefold() in used:
            label = f"{base} (Fireblade {number})"
            number += 1
        used.add(label.casefold())
        metadata.append(label)
    return metadata + headers, positions


def _manifest_path(folder, title):
    # Keep meaningful file names for both the Desktop and Host tabs; reader
    # family names may contain path separators or characters invalid on Windows.
    name = "".join(c if c.isalnum() or c in " ._+,-·" else "_" for c in title)
    name = name[:100].strip(" .") or "Collection"
    if name.upper() in {"CON", "PRN", "AUX", "NUL"} or (
        len(name) == 4 and name[:3].upper() in {"COM", "LPT"} and name[-1].isdigit()
    ):
        name = "_" + name
    used = {path.name.casefold() for path in folder.iterdir()}
    base, number = name, 2
    while (name + ".json").casefold() in used:
        name = f"{base} ({number})"
        number += 1
    return folder / (name + ".json")


def _sparse_preferred(sources, width):
    from fireblade.core.sparse_union import sparse

    if width > MAX_COLUMNS or any(sparse(doc["source"]) for doc, _origin in sources):
        return True
    # Dense grids also inline provenance ranges in analysis/session metadata.
    # Use the manifest-only compact layout before reaching the analysis metadata
    # byte ceiling (many thousands of originals can be a narrow family).
    reference_bytes = sum(
        len(str(doc["path"]).encode("utf-8", errors="backslashreplace")) + 192 for doc, _ in sources
    )
    if reference_bytes > MAX_INLINE_REFERENCE_BYTES:
        return True
    # Dense union storage is inefficient when hundreds of columns are present
    # only in a small minority of the records, even below the hard schema limit.
    if width < 128:
        return False
    rows = sum(int(doc["source"]["rows"]) for doc, _ in sources)
    cells = sum(len(doc["source"]["headers"]) * int(doc["source"]["rows"]) for doc, _ in sources)
    dense_cells = rows * width
    if width >= 384:
        return cells * 3 < dense_cells
    # A few hundred fields can still mean hundreds of millions of NULLs:
    # e.g. a large Procmon export grouped with many small registry schemas.
    return dense_cells >= 128_000_000 and cells * 8 < dense_cells


def _source_ranges(source):
    """Keep each streamed range bounded when an original analysis is several GB."""
    count = int(source.info["rows"])
    if count == 0:
        return [(1, 0)]
    size = max(1, source.path.stat().st_size, int(source.info.get("size") or 0))
    batch_bytes = _merge_batch_bytes(source.settings.memory_mb)
    batch = min(MERGE_BATCH_ROWS, max(1, batch_bytes * count // size))
    if count <= batch:
        return [(1, count)]
    # Range predicates exclude NULL or out-of-range IDs. Refuse an incomplete
    # timeline even when the recorded total still matches the table's row count.
    with source.operation():
        actual, identified, lowest, highest = source.db.execute(
            "SELECT count(*), count(__row_id), min(__row_id), max(__row_id) FROM events"
        ).fetchone()
        if actual != count:
            raise ValueError("A source analysis has missing or extra records.")
        if identified != count or lowest < 1 or highest > count:
            raise ValueError("A source analysis has inconsistent row identifiers.")
    return ((first, min(count, first + batch - 1)) for first in range(1, count + 1, batch))


def _verify_range(source, first, last, where):
    """Validate identifiers exactly without sorting wide evidence payloads."""
    with source.operation():
        rows, inconsistent = source.db.execute(
            "SELECT count(*), count(*) FILTER (WHERE __row_id IS DISTINCT FROM expected_id) "
            "FROM (SELECT __row_id, "
            f"row_number() OVER (ORDER BY __row_id) + {first - 1} AS expected_id "
            f"FROM events{where})"
        ).fetchone()
    if inconsistent:
        raise ValueError("A source analysis has inconsistent row identifiers.")
    if rows != last - first + 1:
        raise ValueError("A source analysis has missing records.")


def _insert_stream(target_db, relation, projection="*", params=(), *, into="events"):
    """Consume a DuckDB relation on another connection without an external file."""
    target_db.register("native_source_range", relation.__arrow_c_stream__())
    try:
        return target_db.execute(
            f"INSERT INTO {into} SELECT {projection} FROM native_source_range", params
        ).fetchone()[0]
    finally:
        target_db.unregister("native_source_range")


def _copy_ranges(source, target, query, fields, origin, offset, *, into=None):
    """Stream verified ranges between two independent DuckDB handles.

    DuckDB exports and scans the Arrow C stream natively. Both handles keep
    their own access policy; no temporary evidence file or Python row copies
    are needed. Limit each stream even for a single very large source.
    """
    from fireblade.core.collection import check_cancel

    projection = f"(__row_id + {offset})::BIGINT,?::VARCHAR,?::VARCHAR,?::VARCHAR," + ",".join(
        fields
    )
    for first, last in _source_ranges(source):
        check_cancel()
        where = (
            ""
            if first == 1 and last == source.info["rows"]
            else f" WHERE __row_id BETWEEN {first} AND {last}"
        )
        _verify_range(source, first, last, where)
        with source.operation(), target.operation():
            written = _insert_stream(
                target.db,
                source.db.sql(query + where),
                projection,
                origin,
                into=into or getattr(target, "_union_insert", "events"),
            )
        if written != last - first + 1:
            raise ValueError("The merged grid did not retain every source record.")
        rows_written(target, written)
        yield written


def _register_case(collection, case):
    with collection._case_lock:
        collection._active_case = case
        collection._cases.add(case)


def _close_case(collection, case):
    with collection._case_lock:
        collection._cases.discard(case)
        if collection._active_case is case:
            collection._active_case = None
        case.close()


# Small native analyses often contain just one task, shortcut, or event.
# Avoid a separate INSERT (and WAL commit) for every source. Batches never
# hold all records or all columns of a wide union in Python.
SMALL_BATCH_ROWS = 16_384
SMALL_BATCH_CELLS = 262_144
SMALL_BATCH_BYTES = 8 * 1024**2


def _small_candidate(document):
    info = document["source"]
    try:
        return (
            0 < int(info["rows"]) <= min(512, MERGE_BATCH_ROWS)
            and len(info["headers"]) <= 128
            and Path(document["path"]).stat().st_size <= 2 * 1024**2
            and int(info.get("size") or 0) <= 2 * 1024**2
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _cached_small(collection, document, projection):
    from fireblade.core.small_grid_cache import read_rows

    rows = read_rows(collection, document)
    if rows is None:
        return None
    prepared, values = projection(document, rows)
    return prepared, document["source"]["sha256"], values


def _prepare_small(collection, document, setup, settings, projection):
    """Open, validate and read one original on an independent read-only handle."""
    from fireblade.core.collection import check_cancel
    from fireblade.core.small_grid_cache import remember_existing

    check_cancel()
    cached = _cached_small(collection, document, projection)
    if cached is not None:
        return cached
    source = Case(document["path"], settings=settings, read_only=True)
    _register_case(collection, source)
    try:
        query, fields, values = setup(source, document)
        rows = _small_source_rows(source, query, fields)
        if rows is None:
            return None
        remember_existing(collection, source, document)
        return rows, source.info["sha256"], values
    finally:
        _close_case(collection, source)


def _prepared_sources(collection, sources, setup, projection):
    """Bounded, ordered prefetch of tiny source grids; never overlap large scans."""
    from fireblade.core.collection import check_cancel
    from fireblade.core.settings import Settings

    settings = collection.settings or Settings()
    workers = min(4, settings.effective_threads, max(1, settings.memory_mb // 256))
    if workers <= 1:
        for document, origin in sources:
            yield document, origin, _cached_small(collection, document, projection)
        return
    worker_settings = replace(
        settings, threads=1, memory_mb=max(64, min(256, settings.memory_mb // (workers + 1)))
    )
    index = 0
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="union-read") as pool:
        while index < len(sources):
            check_cancel()
            document, origin = sources[index]
            if not document.get("layout_rows") and not _small_candidate(document):
                yield document, origin, None
                index += 1
                continue
            batch = []
            while index < len(sources) and len(batch) < workers:
                document, origin = sources[index]
                if not document.get("layout_rows") and not _small_candidate(document):
                    break
                context = copy_context()
                future = pool.submit(
                    context.run,
                    _prepare_small,
                    collection,
                    document,
                    setup,
                    worker_settings,
                    projection,
                )
                batch.append((document, origin, future))
                index += 1
            # Await in original source order, never materialize thousands of
            # futures/results, and copy no records from an unverified source.
            for document, origin, future in batch:
                check_cancel()
                yield document, origin, future.result()


def _small_source_rows(source, query, field_count):
    """Read a bounded small original; use native bridges for larger evidence."""
    from fireblade.core.collection import check_cancel

    count = int(source.info["rows"])
    if (
        not 0 < count <= min(512, MERGE_BATCH_ROWS)
        or field_count > 128
        or source.path.stat().st_size > 2 * 1024**2
        or int(source.info.get("size") or 0) > 2 * 1024**2
    ):
        return None
    with source.operation():
        rows = source.db.execute(query + " ORDER BY __row_id").fetchall()
    if len(rows) != count or any(row[0] != i for i, row in enumerate(rows, 1)):
        raise ValueError("A source analysis has inconsistent row identifiers or missing records.")
    check_cancel()
    return rows


class _SmallUnionBatch:
    """Accumulate consecutive small tables into one bounded vectorized write.

    Row ranges are still in source order, and each original is verified before
    entering the batch. The staged destination is unpublished until all
    batches have completed and the exact final cardinality is checked.
    """

    def __init__(self, collection, case, *, mix_dense=False, mix_limits=(64, 16)):
        self.collection, self.case = collection, case
        self.mix_limits = mix_limits if mix_dense else (0, 0)
        self.groups = {}
        self.mix_eligible = True
        self.rows = self.cells = self.bytes = 0

    @staticmethod
    def _value_bytes(value):
        if isinstance(value, str):
            # Include approximate Python object/reference overhead and Unicode.
            return 64 + 4 * len(value)
        if isinstance(value, dict):
            return 64 + sum(32 + _SmallUnionBatch._value_bytes(v) for v in value.values())
        return 16

    def add(self, rows, total, origin, *, values=None):
        from fireblade.core.collection import check_cancel

        sparse = values is None
        schema = (sparse, None if sparse else tuple(values), len(rows[0]))
        # Alternate schemas can share one ordered write. Bound the full projected
        # table as well as the Python input so the sort stays small.
        max_fields, max_rows = self.mix_limits
        can_mix = not sparse and len(values) <= max_fields and len(rows) <= max_rows
        width = len(values) + 1 if can_mix else len(rows[0])
        cells = len(rows) * (width + 3)
        size = sum(self._value_bytes(value) for row in rows for value in row)
        size += len(rows) * sum(self._value_bytes(value) for value in origin)
        if self.rows and (
            (
                schema not in self.groups
                and not (self.mix_eligible and can_mix and len(self.groups) < 4)
            )
            or (len(self.groups) > 1 and not can_mix)
            or self.rows + len(rows) > SMALL_BATCH_ROWS
            or self.cells + cells > SMALL_BATCH_CELLS
            or self.bytes + size > SMALL_BATCH_BYTES
        ):
            self.flush()
        if schema not in self.groups:
            self.groups[schema] = [[] for _ in range(len(rows[0]) + 3)]
        vectors = self.groups[schema]
        self.mix_eligible = self.mix_eligible and can_mix
        vectors[0].extend(row[0] + total for row in rows)
        for index, value in enumerate(origin, 1):
            vectors[index].extend([value] * len(rows))
        for index, vector in enumerate(zip(*(row[1:] for row in rows)), 4):
            vectors[index].extend(vector)
        self.rows += len(rows)
        self.cells += cells
        self.bytes += size
        check_cancel()
        if (
            self.rows >= SMALL_BATCH_ROWS
            or self.cells >= SMALL_BATCH_CELLS
            or self.bytes >= SMALL_BATCH_BYTES
        ):
            self.flush()

    @staticmethod
    def _select(schema):
        sparse, values, width = schema
        names = ["__row_id", "c0", "c1", "c2"]
        types = ["BIGINT", "VARCHAR", "VARCHAR", "VARCHAR"]
        if sparse:
            names += ["c3", "fields"]
            types += ["VARCHAR", "MAP(INTEGER,VARCHAR)"]
            output = names
        else:
            fields = [f"v{i}" for i in range(width - 1)]
            names += fields
            types += ["VARCHAR"] * len(fields)
            output = names[:4] + list(values)
        return (
            "SELECT "
            + ",".join(output)
            + " FROM (SELECT "
            + ",".join(f"unnest(?::JSON::{kind}[]) AS {name}" for kind, name in zip(types, names))
            + ")"
        )

    def flush(self):
        from fireblade.core.collection import check_cancel

        if not self.rows:
            return
        check_cancel()
        select = " UNION ALL ".join(self._select(schema) for schema in self.groups)
        if len(self.groups) > 1:
            select += " ORDER BY __row_id"
        query = f"INSERT INTO {getattr(self.case, '_union_insert', 'events')} " + select
        with self.collection._case_lock:
            self.collection._active_case = self.case
        # A Python list parameter makes DuckDB probe optional Python types per
        # cell. Bind one string per bounded vector and decode its known type in SQL.
        encoded = [
            json.dumps(vector, ensure_ascii=False, separators=(",", ":"))
            for vectors in self.groups.values()
            for vector in vectors
        ]
        with self.case.operation():
            written = self.case.db.execute(query, encoded).fetchone()[0]
        if written != self.rows:
            raise ValueError("The merged grid did not retain every source record.")
        rows_written(self.case, written)
        self.groups.clear()
        self.mix_eligible = True
        self.rows = self.cells = self.bytes = 0


def _configure_staged_writer(case):
    """Use bounded durable checkpoints, not the default 16 MiB per bulk insert.

    The union is not exposed until its final exact count, metadata and explicit
    checkpoint have completed. WAL syncs/checkpoints remain enabled.
    """
    threshold = max(64, min(512, case.settings.memory_mb // 2))
    case.db.execute(f"SET checkpoint_threshold='{threshold}MB'")


def _remove_staged_grid(target, manifest=None):
    # Only freshly generated union paths are passed here, never originals.
    target = Path(target)
    target.unlink(missing_ok=True)
    Path(str(target) + ".wal").unlink(missing_ok=True)
    shutil.rmtree(Path(str(target) + ".tmp"), ignore_errors=True)
    if manifest is not None:
        Path(manifest).unlink(missing_ok=True)


def _retry_storage_sync(builder, collection, title, sources, folder, mode):
    """Retry one unpublished grid on a transient sync failure.

    The previous layout and already verified sibling grids are retained.
    Persistent I/O errors (including disk-full) are still reported; no
    durability options are disabled and no failed grid is published.
    """
    from fireblade.core.collection import check_cancel
    from fireblade.core.settings import Settings

    try:
        return builder(collection, title, sources, folder, mode)
    except (duckdb.FatalException, duckdb.IOException) as exc:
        detail = str(exc).casefold()
        if (
            ("fsync failed" not in detail and "failed to sync" not in detail)
            or "no space" in detail
            or "disk full" in detail
        ):
            raise
        check_cancel()
        collection.progress("Storage sync failed; retrying the current grid once")
        time.sleep(0.25)
        check_cancel()
        previous = collection.settings
        collection.settings = replace(previous or Settings(), threads=1)
        try:
            return builder(collection, title, sources, folder, mode)
        finally:
            collection.settings = previous


def _build_dense_grid(collection, title, sources, folder, mode):
    from fireblade.core.family_projection import FamilyChanged

    try:
        return _materialize_dense_grid(collection, title, sources, folder, mode, use_families=True)
    except FamilyChanged:
        return _materialize_dense_grid(collection, title, sources, folder, mode, use_families=False)


def _materialize_dense_grid(collection, title, sources, folder, mode, *, use_families):
    """Build a self-contained analysis in native batches, without expanding CSV rows.

    The stream has only the source's own columns; missing fields are
    supplied by native SQL in the destination. The provenance manifest replaces
    the old generated CSV (another full copy of every source record).
    """
    from fireblade.core.collection import atomic_json, check_cancel
    from fireblade.core.family_projection import (
        FamilyReader,
        FamilyRun,
        prepared_runs,
        verified_families,
        verified_reuse,
    )
    from fireblade.core.small_grid_cache import remember_existing

    headers, positions = _dense_schema(sources)
    target = collection.output / "analyses" / (uuid.uuid4().hex + ".timeline")
    target.parent.mkdir(exist_ok=True, parents=True)
    manifest = _manifest_path(folder, title)
    case = Case(target, settings=collection.settings)
    _register_case(collection, case)
    references, total = [], 0
    expected = sum(int(document["source"]["rows"]) for document, _ in sources)
    enable_preview(collection, case, mode, headers, expected)
    completed = False
    state = getattr(collection, "progress_state", None)
    small = _SmallUnionBatch(
        collection,
        case,
        mix_dense=mode in ("artifacts", "combined"),
        mix_limits=(128, 512) if mode == "combined" else (64, 16),
    )
    reader = FamilyReader(collection, case, dense_width=len(headers))
    base_clocks = True

    def field_projection(columns):
        mapped = {positions[key]: f"v{i}" for i, key in enumerate(column_keys(columns))}
        return [mapped.get(i, "NULL::VARCHAR") for i in range(len(headers) - 3)]

    def cached_projection(document, rows):
        nonlocal base_clocks
        if document["layout_rows"].get("base_clock") is not True:
            base_clocks = False
        return [[row[0], *row[2:]] for row in rows], field_projection(document["source"]["headers"])

    def setup(source, document):
        nonlocal base_clocks
        if source.derived:
            base_clocks = False
        if any(
            source.info.get(key) != value
            for key, value in document["source"].items()
            if key in ("path", "sha256", "headers", "rows", "reader_table", "companions")
        ):
            raise ValueError("A source analysis changed before organization.")
        columns = source.info["headers"]
        fields = [f"{source.column(i)} AS v{i}" for i in range(len(columns))]
        values = field_projection(columns)
        return f"SELECT __row_id,{','.join(fields)} FROM events", len(fields), values

    try:
        _configure_staged_writer(case)
        case.db.execute(
            "CREATE TABLE events (__row_id BIGINT,"
            + ",".join(f"c{i} VARCHAR" for i in range(len(headers)))
            + ")"
        )
        families = (
            verified_families(
                collection, sources, {key: i + 3 for key, i in positions.items()}, dense_target=True
            )
            if mode == "combined" and use_families
            else {}
        )
        number = 0
        for item in prepared_runs(
            collection, sources, setup, cached_projection, families, dense_target=True
        ):
            check_cancel()
            if isinstance(item, FamilyRun):
                small.flush()
                total = reader.append(item, total, expected, references)
                number += len(item.members)
                continue
            number += 1
            document, origin, prepared = item
            collection.progress(
                f"Copying records: {total}/{expected} rows — source {number}/{len(sources)}"
            )
            if prepared is not None:
                rows, fingerprint, values = prepared
                copied = len(rows)
                small.add(rows, total, origin, values=values)
                references.append(
                    dict(
                        path=document["path"],
                        source_sha256=fingerprint,
                        first_row=total + 1,
                        rows=copied,
                    )
                )
                total += copied
                if state is not None:
                    state.organizing(total / max(1, expected))
                collection.progress(f"Copying records: {total}/{expected} rows")
                continue
            source = Case(document["path"], settings=collection.settings, read_only=True)
            _register_case(collection, source)
            try:
                query, field_count, values = setup(source, document)
                rows = _small_source_rows(source, query, field_count)
                remember_existing(collection, source, document)
                if rows is not None:
                    copied = len(rows)
                    small.add(rows, total, origin, values=values)
                    if state is not None:
                        state.organizing((total + copied) / max(1, expected))
                    collection.progress(f"Copying records: {total + copied}/{expected} rows")
                else:
                    small.flush()
                    copied = 0
                    for written in _copy_ranges(source, case, query, values, origin, total):
                        copied += written
                        if state is not None:
                            state.organizing((total + copied) / max(1, expected))
                        collection.progress(f"Copying records: {total + copied}/{expected} rows")
                if copied != source.info["rows"]:
                    raise ValueError("A source analysis has missing records.")
                references.append(
                    dict(
                        path=document["path"],
                        source_sha256=source.info["sha256"],
                        first_row=total + 1,
                        rows=copied,
                    )
                )
                total += copied
                if state is not None:
                    state.organizing(total / max(1, expected))
            finally:
                _close_case(collection, source)
        small.flush()
        reuse = verified_reuse(collection, families)
        check_cancel()
        actual = case.db.execute("SELECT count(*) FROM events").fetchone()[0]
        if actual != expected or actual != total:
            raise ValueError("The merged grid did not retain every source record.")
        atomic_json(
            manifest,
            dict(format="organized-union-v1", title=title, rows=total, sources=references),
        )
        info = dict(
            path=str(manifest),
            label=title,
            size=manifest.stat().st_size,
            sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
            headers=headers,
            rows=total,
            row_sources=references,
            schema_version=1,
            encoding="utf-8",
            delimiter="auto",
        )
        case.db.execute("CREATE TABLE metadata (key VARCHAR PRIMARY KEY,value VARCHAR)")
        case.db.execute("INSERT INTO metadata VALUES ('source',?)", [json.dumps(info)])
        case.db.execute(
            "CREATE TABLE bookmarks (row_id BIGINT,column_id INTEGER,note VARCHAR,PRIMARY KEY(row_id,column_id))"
        )
        case.db.execute("CREATE TABLE views (name VARCHAR PRIMARY KEY,value VARCHAR)")
        check_cancel()
        case.db.execute("CHECKPOINT")
        case.db.execute("SET enable_external_access=false")
        completed = True
        document = dict(
            path=str(target),
            source=info,
            view=json.loads((View(groups=[0]) if mode == "combined" else View()).to_json()),
            header="",
            verification=dict(status="ok", rows=actual, expected=total, **reuse),
        )
        if mode == "artifacts" and len(sources) > 1:
            document["family_base_clock"] = base_clocks
        return document
    finally:
        try:
            try:
                reader.close()
            finally:
                _close_case(collection, case)
        except BaseException:
            completed = False
            raise
        finally:
            if not completed:
                discard_preview(collection, mode)
                _remove_staged_grid(target, manifest)


def organize(collection, *, keep_originals_on_memory_limit=True):
    mode = collection.report.get("organization", "files")
    if mode == "files" or not collection.report["documents"]:
        return
    from fireblade.core.collection import check_cancel
    from fireblade.core.family_projection import input_signature, remember_family
    from fireblade.core.sparse_union import build_sparse_grid

    originals = list(collection.report["documents"])
    groups = source_groups(collection.report, originals)
    folder = collection.output / "results" / ("organisation-" + uuid.uuid4().hex)
    folder.mkdir()
    documents, notes, failures = [], [], []
    state = getattr(collection, "progress_state", None)
    if state is not None:
        state.organize_start(len(groups))
    reporter = collection.progress
    try:
        for number, (title, sources) in enumerate(groups.items(), 1):
            check_cancel()
            collection.progress = lambda text, n=number, t=title: reporter(
                f"[{n}/{len(groups)}] {t} — {text}"
            )
            width = _union_width(sources)
            # A family must remain one grid even if separate readers expose
            # thousands of distinct fields. Compact typed maps avoid the dense
            # union's enormous null projections, rather than splitting a family.
            prefer_sparse = _sparse_preferred(sources, width)
            family_inputs = (
                input_signature(collection, sources)
                if mode == "artifacts" and (prefer_sparse or len(sources) > 1)
                else None
            )
            try:
                if prefer_sparse:
                    document = _retry_storage_sync(
                        build_sparse_grid, collection, title, sources, folder, mode
                    )
                else:
                    try:
                        document = _retry_storage_sync(
                            _build_dense_grid, collection, title, sources, folder, mode
                        )
                    except duckdb.OutOfMemoryException:
                        collection.progress(
                            "Dense grid exceeds memory budget; using compact storage"
                        )
                        document = _retry_storage_sync(
                            build_sparse_grid, collection, title, sources, folder, mode
                        )
                if family_inputs:
                    remember_family(collection, document, sources, family_inputs)
                documents.append(document)
                if document["source"].get("storage_format"):
                    notes.append(
                        f"{title}: one grid, {document['source']['rows']} rows and "
                        f"{len(document['source']['headers'])} columns; absent fields use compact storage."
                    )
                collection.progress("Grid ready")
            except duckdb.OutOfMemoryException as exc:
                if not keep_originals_on_memory_limit:
                    raise
                failures.append(dict(artifact=title, reason=str(exc)))
                documents.extend(document for document, _ in sources)
                collection.progress("Keeping original grids (memory limit)")
            if state is not None:
                state.organize_step()
        collection.report["raw_documents"] = originals
        collection.report["documents"] = documents
        if notes:
            collection.report["organization_notes"] = notes
        if failures:
            collection.report["organization_failures"] = failures
    except BaseException:
        original_paths = {document["path"] for document in originals}
        for document in documents:
            if document["path"] not in original_paths:
                _remove_staged_grid(document["path"])
        shutil.rmtree(folder, ignore_errors=True)
        raise
    finally:
        collection.progress = reporter
