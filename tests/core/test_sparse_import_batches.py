import csv
from contextlib import closing

import pytest

from fireblade.core.engine import Case
from fireblade.core.models import View
from fireblade.core.settings import Settings


def test_wide_reader_batches_preserve_sparse_values_and_row_ids(tmp_path):
    source = tmp_path / "reader-output.csv"
    headers = [f"Field {number}" for number in range(1100)]
    marker = 'Événement "cité", ligne\nsuivante 雪' * 80
    with source.open("w", encoding="utf-8", newline="") as stream:
        rows = csv.writer(stream)
        rows.writerow(headers)
        for number in range(600):
            row = [f"{number:06d}", "", "NULL", marker] + [""] * 1096
            row[-1] = marker if number % 2 else ""
            rows.writerow(row)

    with closing(Case(tmp_path / "analysis.timeline")) as case:
        connection = case.db
        inserts = []

        class ObservedConnection:
            def __getattr__(self, name):
                return getattr(connection, name)

            def execute(self, query, *args, **kwargs):
                if query.split()[:3] == ["INSERT", "INTO", "events"]:
                    inserts.append(
                        sum(
                            len(value.encode("utf-8"))
                            for value in args[0]
                            if isinstance(value, str)
                        )
                    )
                return connection.execute(query, *args, **kwargs)

        case.db = ObservedConnection()
        info = case.import_csv(
            source,
            delimiter=",",
            encoding="utf-8",
            provenance={"working_path": str(source), "artifact": "Evidence, 雪", "parser": "Files"},
        )
        assert case.sparse
        assert info["headers"] == headers + ["Fireblade_ArtifactSource", "Fireblade_Parser"]
        assert info["rows"] == 600
        for number in (0, 1, 255, 256, 511, 512, 599):
            row = case.page(View(), offset=number, limit=1)[0]
            assert row[:5] == (number + 1, f"{number:06d}", None, "NULL", marker)
            assert row[5:-3] == (None,) * 1095
            assert row[-3:] == (marker if number % 2 else None, "Evidence, 雪", "Files")
        assert 1 < len(inserts) <= 8, "Import must amortize database calls across rows"
        assert all(size <= 1024 * 1024 + 2 for size in inserts)


@pytest.mark.parametrize(("size_mib", "char"), [(15, "x"), (2, "\x01")])
def test_wide_reader_preserves_oversized_rows_at_64mb(tmp_path, size_mib, char):
    source = tmp_path / "reader-output.csv"
    width = 1100
    large = char * size_mib * 1024**2
    expected = [(1, "first", None), (2, large, "quoted,\n雪"), (3, "last", "NULL")]
    with source.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow([f"Field {index}" for index in range(width)])
        for _, first, last in expected:
            writer.writerow([first, *([""] * (width - 2)), last])

    with closing(
        Case(tmp_path / "wide.timeline", settings=Settings(memory_mb=64, threads=1))
    ) as case:
        info = case.import_csv(
            source, delimiter=",", provenance={"working_path": str(source), "artifact": "Evidence"}
        )
        assert case.sparse and info["rows"] == len(expected)
        rows = case.db.execute(
            f"SELECT __row_id, c0, {case.column(width - 1)}, {case.column(width)} "
            "FROM events ORDER BY __row_id"
        ).fetchall()
        assert rows == [(*row, "Evidence") for row in expected]
