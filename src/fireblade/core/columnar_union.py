"""Columnar storage for the few dense schemas which dominate a wide global grid.

The public sparse map is a DuckDB view over the same stored values. Other schemas
keep their ordinary maps. The self-contained analysis has no attached sources.
"""

from collections import Counter

from fireblade.core.sparse_projection import compact_fields
from fireblade.core.sparse_union import FIELD_COLUMN, FORMAT, PREFIX, physical_schema, sparse

MIN_SOURCE_ROWS = 65_536
MIN_TOTAL_ROWS = 250_000
MIN_WIDTH = 512
MAX_COLUMNS = 128
MAX_SHAPES = 4
BASE = "__fireblade_columnar_events"
COLD = "__fireblade_cold_fields"
SHAPE = "__fireblade_shape"
COMMON = "__row_id,c0,c1,c2,c3"
COLD_INSERT = f"events({COMMON},{FIELD_COLUMN})"


class ColumnarMemoryError(Exception):
    """The optional columnar writer exceeded its memory budget."""


def native_column(index):
    return f"__fireblade_v{index}"


def plan(sources, positions, total, mode):
    from fireblade.core.collection_organization import column_keys

    if mode != "combined" or total < MIN_TOTAL_ROWS or len(positions) < MIN_WIDTH:
        return [], {}
    candidates = {}
    counts = Counter()
    for doc, _origin in sources:
        info = doc["source"]
        rows = info["rows"]
        if (
            type(rows) is not int
            or rows < MIN_SOURCE_ROWS
            or sparse(info)
            or not 1 <= len(info["headers"]) <= MAX_COLUMNS
        ):
            continue
        shape = tuple(positions[key] for key in column_keys(info["headers"]))
        candidates[doc["path"]] = shape
        counts[shape] += rows
    fields, selected, covered = set(), [], 0
    for shape, rows in counts.most_common():
        if len(fields.union(shape)) <= MAX_COLUMNS:
            selected.append(shape)
            covered += rows
            fields.update(shape)
        if len(selected) == MAX_SHAPES:
            break
    if covered * 2 < total:
        return [], {}
    return selected, {p: selected.index(s) for p, s in candidates.items() if s in selected}


def schema(fields):
    return (
        physical_schema() + [(SHAPE, "INTEGER")] + [(native_column(i), "VARCHAR") for i in fields]
    )


def insert_target(shape):
    names = ",".join(native_column(i) for i in shape)
    return f"events({COMMON},{SHAPE},{names})"


def projected_column(fields, index, *, staged=False):
    cold = FIELD_COLUMN if staged else COLD
    fallback = f'map_extract_value("{cold}", {index})'
    if index in fields:
        return f'coalesce("{native_column(index)}", {fallback})'
    return fallback


def source_view_sql(shapes, fields):
    # Keep the canonical map's original key order, omitted NULLs, and literal
    # empty strings for each shape. Its expression runs only when requested.
    cases = []
    for number, shape in enumerate(shapes):
        mapped = compact_fields(shape, [native_column(i) for i in shape])
        cases.append(f"WHEN {number} THEN {mapped}")
    canonical = f"CASE {SHAPE} {' '.join(cases)} ELSE {FIELD_COLUMN} END"
    native = ",".join(native_column(i) for i in fields)
    return (
        f"SELECT {COMMON},{canonical} AS {FIELD_COLUMN},"
        f"{FIELD_COLUMN} AS {COLD},{SHAPE},{native} FROM {BASE}"
    )


def publish(db, shapes, fields):
    db.execute(f"ALTER TABLE events RENAME TO {BASE}")
    db.execute("CREATE VIEW __fireblade_source_events AS " + source_view_sql(shapes, fields))
    db.execute("CREATE VIEW events AS SELECT * FROM __fireblade_source_events")


def validate_view(db, database, name, query):
    """Compare DuckDB's own normalized SELECT, without executing the received view."""
    alternate = "__fireblade_validate_view"
    db.execute(f"CREATE TEMP VIEW {alternate} AS " + query)
    try:
        rows = db.execute(
            "SELECT sql FROM system.main.duckdb_views() WHERE schema_name='main' AND "
            "((database_name=? AND view_name=?) OR (temporary AND view_name=?))",
            [database, name, alternate],
        ).fetchall()
        if len(rows) != 2 or rows[0][0].partition(" AS ")[2] != rows[1][0].partition(" AS ")[2]:
            raise ValueError("Invalid columnar analysis projection")
    finally:
        db.execute(f"DROP VIEW temp.main.{alternate}")


def values_expression(info, selected):
    shapes = info["columnar_shapes"]
    clauses = []
    for number, shape in enumerate(shapes):
        names = [native_column(i) for i in shape if selected is None or i in selected]
        values = (
            f"list_filter([{','.join(names)}], v -> v IS NOT NULL)" if names else "[]::VARCHAR[]"
        )
        clauses.append(f"WHEN {number} THEN {values}")
    if selected is None:
        cold = f"map_values({COLD})"
    else:
        keys = ",".join(map(str, sorted(selected)))
        cold = (
            f"list_transform(list_filter(map_entries({COLD}), e -> e.key IN ({keys})),e -> e.value)"
            if keys
            else "[]::VARCHAR[]"
        )
    return f"CASE {SHAPE} {' '.join(clauses)} ELSE {cold} END"


def validated_fields(info):
    shapes = info.get("columnar_shapes")
    if (
        info.get("storage_format") != FORMAT
        or info.get("schema_version") != 2
        or not isinstance(shapes, list)
        or not 1 <= len(shapes) <= MAX_SHAPES
    ):
        raise ValueError("Invalid columnar analysis metadata")
    width = len(info["headers"])
    fields = set()
    for shape in shapes:
        if (
            not isinstance(shape, list)
            or not 1 <= len(shape) <= MAX_COLUMNS
            or any(type(i) is not int or not PREFIX <= i < width for i in shape)
            or len(set(shape)) != len(shape)
        ):
            raise ValueError("Invalid columnar analysis positions")
        fields.update(shape)
    ordered = sorted(fields)
    stored = info.get("columnar_fields")
    if (
        len(ordered) > MAX_COLUMNS
        or not isinstance(stored, list)
        or any(type(i) is not int for i in stored)
        or ordered != stored
    ):
        raise ValueError("Invalid columnar analysis fields")
    return ordered
