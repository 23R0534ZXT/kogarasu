import csv
from contextlib import closing

from fireblade.core.engine import Case
from fireblade.core.models import View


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
