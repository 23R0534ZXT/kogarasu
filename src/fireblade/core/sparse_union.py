"""One logical union without materializing thousands of absent values per record.

The four common columns are physical; every other original column keeps its stable
integer position in a typed map. SQL filters still address ordinary logical columns
through Case.column(), and portable analyses remain self-contained DuckDB files.
"""

import hashlib
import json
import tempfile
import uuid
from pathlib import Path

FORMAT = "sparse-union-v1"
PREFIX = 4
FIELD_COLUMN = "__fireblade_fields"


def sparse(info):
    return info.get("storage_format") == FORMAT


def physical_schema():
    return (
        [("__row_id", "BIGINT")]
        + [(f"c{i}", "VARCHAR") for i in range(PREFIX)]
        + [(FIELD_COLUMN, "MAP(INTEGER, VARCHAR)")]
    )


def column_sql(info, index):
    if sparse(info) and PREFIX <= index < len(info["headers"]):
        return f'map_extract_value("{FIELD_COLUMN}", {index})'
    return f'"c{index}"'


def fields_from_record(case, record):
    """Yield logical column/value pairs, including explicit empty strings."""
    if not case.sparse:
        yield from enumerate(record[1:])
        return
    yield from enumerate(record[1 : PREFIX + 1])
    fields = record[PREFIX + 1] or {}
    base = len(case.info["headers"])
    for index, value in sorted(fields.items()):
        if type(index) is not int or not PREFIX <= index < base:
            raise ValueError("Invalid sparse analysis field index")
        yield index, value
    yield from enumerate(record[PREFIX + 2 :], base)


def expand_record(case, record):
    values = [None] * len(case.headers)
    for index, value in fields_from_record(case, record):
        values[index] = value
    return (record[0], *values)


class ExportCursor:
    """Expand only a bounded batch; never bind a 12,000-expression SQL projection."""

    def __init__(self, case, cursor, selected):
        self.case, self.cursor, self.selected = case, cursor, selected

    def fetchmany(self, size):
        count = PREFIX + 2 + len(self.case.derived)
        result = []
        for record in self.cursor.fetchmany(min(size, 32)):
            fields = dict(fields_from_record(self.case, record[:count]))
            result.append(tuple(fields.get(i) for i in self.selected) + record[count:])
        return result


def values_sql(case, indices=None):
    """A compact SQL list for correlations and full-text indexing."""
    selected = set(range(len(case.headers))) if indices is None else set(indices)
    physical = [
        case.column(i) for i in sorted(selected) if i < PREFIX or i >= len(case.info["headers"])
    ]
    original = sorted(i for i in selected if PREFIX <= i < len(case.info["headers"]))
    prefix = "list_value(" + ",".join(physical) + ")" if physical else "[]::VARCHAR[]"
    if indices is None:
        entries = f'map_values("{FIELD_COLUMN}")'
    elif original:
        keys = ",".join(str(i) for i in original)
        entries = f'list_transform(list_filter(map_entries("{FIELD_COLUMN}"), entry -> entry.key IN ({keys})), entry -> entry.value)'
    else:
        entries = "[]::VARCHAR[]"
    return f"list_concat({prefix}, {entries})"


def _time_sql(case, view):
    from fireblade.core.timeline import clock_choice_sql, time_candidates

    clocks = time_candidates(case.headers, view.timestamp_columns)
    choice, _labels = clock_choice_sql(case, clocks)
    return f"({choice}).raw"


def build_sparse_grid(collection, sources, title, folder, mode):
    """Build a verified, cancellable union through compact Parquet bridges."""
    from fireblade.core.collection import atomic_json, check_cancel
    from fireblade.core.collection_organization import (
        _bridge_ranges,
        _close_case,
        _configure_staged_writer,
        _manifest_path,
        _prepared_sources,
        _register_case,
        _remove_staged_grid,
        _small_source_rows,
        _SmallUnionBatch,
        _verify_range,
        column_keys,
    )
    from fireblade.core.csv_chunks import native_scan_path
    from fireblade.core.engine import Case
    from fireblade.core.models import View

    headers, positions, used = [], {}, set()
    state = getattr(collection, "progress_state", None)
    for number, (document, _origin) in enumerate(sources, 1):
        check_cancel()
        if number == 1 or number % 20 == 0 or number == len(sources):
            collection.progress(f"Reading columns: {number}/{len(sources)} source grids")
        for key in column_keys(document["source"]["headers"]):
            if key in positions:
                continue
            label, number = key[0], 2
            while label.casefold() in used:
                label = f"{key[0]} ({number})"
                number += 1
            used.add(label.casefold())
            positions[key] = len(headers) + PREFIX
            headers.append(label)
    common = []
    for base in ("Artefact", "Fichier source", "Parseur", "Event time"):
        label, number = base, 2
        while label.casefold() in used:
            label = f"{base} (Kogarasu {number})"
            number += 1
        common.append(label)
        used.add(label.casefold())
    headers = common + headers
    manifest = _manifest_path(folder, title)
    target = collection.output / "analyses" / (uuid.uuid4().hex + ".timeline")
    target.parent.mkdir(exist_ok=True, parents=True)
    case = Case(target, settings=collection.settings)
    _register_case(collection, case)
    references, total = [], 0
    expected = sum(int(document["source"]["rows"]) for document, _ in sources)
    completed = False
    small = _SmallUnionBatch(collection, case)

    def setup(source, document):
        if not source.matches_source_info(document["source"]):
            raise ValueError("A source analysis changed before the combined view was built")
        projection = sorted(
            (positions[key], source.column(i))
            for i, key in enumerate(column_keys(source.info["headers"]))
        )
        keys = ",".join(str(i) for i, _column in projection)
        values = ",".join(column for _i, column in projection)
        mapping = f"map_from_entries(list_filter(map_entries(map([{keys}],[{values}])), item -> item.value IS NOT NULL))"
        stored_view = document.get("view") or {}
        view = View.from_json(
            stored_view if isinstance(stored_view, str) else json.dumps(stored_view)
        )
        time_sql = _time_sql(source, view)
        query = f"SELECT __row_id, {time_sql} AS clock, {mapping} AS fields FROM events"
        return query, len(projection), (time_sql, mapping)

    try:
        _configure_staged_writer(case)
        case.db.execute(
            "CREATE TABLE events (__row_id BIGINT,"
            + ",".join(f"c{i} VARCHAR" for i in range(PREFIX))
            + f', "{FIELD_COLUMN}" MAP(INTEGER,VARCHAR))'
        )
        for number, (document, origin, prepared) in enumerate(
            _prepared_sources(collection, sources, setup), 1
        ):
            check_cancel()
            collection.progress(
                f"Copying records: {total}/{expected} rows — compact source {number}/{len(sources)}"
            )
            if prepared is not None:
                rows, fingerprint, _ = prepared
                count = len(rows)
                small.add(rows, total, origin)
                references.append(
                    dict(
                        path=document["path"],
                        source_sha256=fingerprint,
                        first_row=total + 1,
                        rows=count,
                    )
                )
                total += count
                if state is not None:
                    state.organizing(total / max(1, expected))
                collection.progress(f"Copying records: {total}/{expected} rows")
                continue
            source = Case(document["path"], settings=collection.settings, read_only=True)
            _register_case(collection, source)
            try:
                query, field_count, variables = setup(source, document)
                time_sql, mapping = variables
                rows = _small_source_rows(source, query, field_count)
                if rows is not None:
                    count = len(rows)
                    small.add(rows, total, origin)
                    if state is not None:
                        state.organizing((total + count) / max(1, expected))
                    collection.progress(f"Copying records: {total + count}/{expected} rows")
                else:
                    small.flush()
                    spill = Path(str(source.path) + ".tmp")
                    spill.mkdir(exist_ok=True)
                    count = 0
                    for first, last in _bridge_ranges(source):
                        check_cancel()
                        where = (
                            ""
                            if first == 1 and last == source.info["rows"]
                            else f" WHERE __row_id BETWEEN {first} AND {last}"
                        )
                        _verify_range(source, first, last, where)
                        query = (
                            f"SELECT (__row_id+{total})::BIGINT, ?::VARCHAR AS c0, "
                            f"?::VARCHAR AS c1, ?::VARCHAR AS c2, {time_sql} AS c3, {mapping} AS fields "
                            f"FROM events{where}"
                        )
                        with tempfile.TemporaryDirectory(prefix=".union-", dir=spill) as temporary:
                            bridge = Path(temporary) / "records.parquet"
                            location = str(bridge).replace("'", "''")
                            with collection._case_lock:
                                collection._active_case = source
                            with source.operation():
                                batch_count = source.db.execute(
                                    f"COPY ({query}) TO '{location}' (FORMAT PARQUET, COMPRESSION SNAPPY)",
                                    list(origin),
                                ).fetchone()[0]
                            if batch_count != last - first + 1:
                                raise ValueError("A source analysis has missing records")
                            check_cancel()
                            with collection._case_lock:
                                collection._active_case = case
                            with case.operation(), native_scan_path(bridge) as scan_path:
                                written = case.db.execute(
                                    "INSERT INTO events SELECT * FROM read_parquet(?, hive_partitioning=false)",
                                    [scan_path],
                                ).fetchone()[0]
                                if written != batch_count:
                                    raise ValueError(
                                        "The compact grid did not retain every source record"
                                    )
                        count += batch_count
                        if state is not None:
                            state.organizing((total + count) / max(1, expected))
                        collection.progress(f"Copying records: {total + count}/{expected} rows")
                if count != source.info["rows"]:
                    raise ValueError("A source analysis has missing records")
                references.append(
                    {
                        "path": document["path"],
                        "source_sha256": source.info["sha256"],
                        "first_row": total + 1,
                        "rows": count,
                    }
                )
                total += count
                collection.progress(
                    f"Compact grid: {number}/{len(sources)} analyses complete — {total} rows written"
                )
            finally:
                _close_case(collection, source)
        small.flush()
        check_cancel()
        actual = case.db.execute("SELECT count(*) FROM events").fetchone()[0]
        if actual != total or total != expected:
            raise ValueError("The combined view did not retain every source record")
        atomic_json(
            manifest, {"format": FORMAT, "title": title, "rows": total, "sources": references}
        )
        info = dict(
            path=str(manifest),
            label=title,
            size=manifest.stat().st_size,
            sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
            headers=headers,
            rows=total,
            storage_format=FORMAT,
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
        case.db.execute("CHECKPOINT")
        case.db.execute("SET enable_external_access=false")
        document = dict(
            path=str(target),
            source=info,
            view=json.loads(
                View(groups=[0] if mode == "combined" else [], timestamp_columns=[3]).to_json()
            ),
            header="",
            verification={"status": "ok", "rows": actual, "expected": total},
        )
        completed = True
        return document
    finally:
        try:
            _close_case(collection, case)
        except BaseException:
            completed = False
            raise
        finally:
            if not completed:
                _remove_staged_grid(target, manifest)
