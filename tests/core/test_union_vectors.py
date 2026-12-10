import threading
from contextlib import nullcontext
from types import SimpleNamespace

import duckdb
import pytest

from fireblade.core.collection_organization import _SmallUnionBatch, _sparse_preferred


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
