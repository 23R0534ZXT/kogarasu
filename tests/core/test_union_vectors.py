import threading
from contextlib import nullcontext
from types import SimpleNamespace

import duckdb
import pytest

from fireblade.core.collection_organization import _SmallUnionBatch, _sparse_preferred


def test_native_dense_projection_on_writer_keeps_every_field_and_row():
    from fireblade.core.collection_organization import _insert_stream
    from fireblade.core.sparse_projection import native_dense_projection

    with duckdb.connect() as source, duckdb.connect() as target:
        source.execute("CREATE TABLE events (__row_id BIGINT,c0 VARCHAR,c1 VARCHAR,c2 VARCHAR)")
        records = [(1, "", None, "01"), (2, None, "a\x00b", "é"), (3, None, None, None)]
        source.executemany("INSERT INTO events VALUES (?,?,?,?)", records)
        target.execute(
            "CREATE TABLE events (__row_id BIGINT,clock VARCHAR,fields MAP(INTEGER,VARCHAR))"
        )
        columns = SimpleNamespace(column=lambda index: f'"c{index}"')
        query, fields = native_dense_projection(columns, "coalesce(c1,c0)", [105002, 4, 17])
        relation = source.sql(query)
        assert relation.columns == ["__row_id", "clock", "c0", "c1", "c2"]
        assert _insert_stream(target, relation, "__row_id+100," + ",".join(fields)) == 3
        assert target.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (101, "", {105002: "", 17: "01"}),
            (102, "a\x00b", {4: "a\x00b", 17: "é"}),
            (103, None, {}),
        ]


def test_large_mostly_empty_union_uses_compact_columns():
    # A frequent six-column export dominates the row count; many small
    # Windows registry readers supply the remaining distinct fields.
    def sources(rows, columns):
        return [
            ({"path": "events", "source": {"rows": rows, "headers": list(range(columns))}}, None),
            ({"path": "registry", "source": {"rows": 100, "headers": list(range(300))}}, None),
        ]

    assert _sparse_preferred(sources(3_000_000, 6), 300)
    assert not _sparse_preferred(sources(3_000_000, 260), 300)
    assert not _sparse_preferred(sources(1000, 6), 300)


@pytest.mark.parametrize("sparse", [False, True])
def test_small_union_writes_whole_vectors_and_preserves_values(sparse):
    with duckdb.connect() as db:
        db.execute("SET enable_external_access=false")
        tail = ", fields MAP(INTEGER,VARCHAR)" if sparse else ""
        db.execute(
            "CREATE TABLE events (__row_id BIGINT,c0 VARCHAR,c1 VARCHAR,c2 VARCHAR,c3 VARCHAR"
            + tail
            + ")"
        )
        params_seen = []

        def execute(query, params):
            params_seen.extend(params)
            return db.execute(query, params)

        case = SimpleNamespace(db=SimpleNamespace(execute=execute), operation=nullcontext)
        batch = _SmallUnionBatch(SimpleNamespace(_case_lock=threading.RLock()), case)
        text = ["", "null", None, 'a"b', "é\\𐐷\x00\n", "00001"]
        rows = [
            (i, s, {5: s} if s is not None else {}) if sparse else (i, s)
            for i, s in enumerate(text, 1)
        ]
        origin = ("family", "C:/é", "reader")
        batch.add(rows, 20, origin, values=None if sparse else ["v0"])
        batch.flush()
        assert db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (row[0] + 20, *origin, *row[1:]) for row in rows
        ]
        assert all(not isinstance(p, (list, dict, tuple)) for p in params_seen), (
            "Binding nested Python objects makes the driver infer a type for every cell"
        )


@pytest.mark.parametrize(
    "mix_dense, width, row_limit, expected_writes",
    [(True, 4, 32, 1), (True, 4, 3, 3), (False, 4, 32, 8), (True, 65, 32, 8)],
)
def test_alternating_dense_projections_keep_physical_order_and_missing_fields(
    monkeypatch, mix_dense, width, row_limit, expected_writes
):
    from fireblade.core import collection_organization

    monkeypatch.setattr(collection_organization, "SMALL_BATCH_ROWS", row_limit)
    # Logical columns are "Path", "Path" again, "path", "Time". The second
    # source has only Time, Path. Repeat both many times in alternating order.
    padding = ["NULL::VARCHAR"] * (width - 4)
    with duckdb.connect() as db:
        db.execute(
            "CREATE TABLE events (__row_id BIGINT,"
            + ",".join(f"c{i} VARCHAR" for i in range(width + 3))
            + ")"
        )
        writes = []

        def execute(query, params):
            writes.append(len(params))
            return db.execute(query, params)

        case = SimpleNamespace(db=SimpleNamespace(execute=execute), operation=nullcontext)
        batch = _SmallUnionBatch(
            SimpleNamespace(_case_lock=threading.RLock()), case, mix_dense=mix_dense
        )
        expected = []
        for i in range(8):
            origin = ("family", str(i), "reader")
            if i % 2:
                row = (1, "T", "")
                projection = ["v1", "NULL::VARCHAR", "NULL::VARCHAR", "v0"]
                ordered = ("", None, None, "T")
            else:
                row = (1, "é", "second", None, "")
                projection = ["v0", "v1", "v2", "v3"]
                ordered = row[1:]
            batch.add([row], i, origin, values=projection + padding)
            expected.append((i + 1, *origin, *ordered, *([None] * len(padding))))
        batch.flush()
        assert db.execute("SELECT * FROM events").fetchall() == expected
        assert len(writes) == expected_writes
