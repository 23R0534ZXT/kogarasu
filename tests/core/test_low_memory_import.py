import csv
import hashlib

import pytest

from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled
from fireblade.core.models import Filter, View
from fireblade.core.settings import Settings


def wide_source(path, rows=24):
    values = ["comma,semi;", 'quoted "value"', "line\nnext", "évidence", "", "NULL"]
    expected = [
        [values[(column + row) % len(values)] for column in range(400)] for row in range(rows)
    ]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow([f"Field {i}" for i in range(400)])
        writer.writerows(expected)
    return [[None if value == "" else value for value in row] for row in expected]


def test_wide_parser_csv_retries_under_64mb_and_preserves_every_cell(tmp_path, monkeypatch):
    # Exercise the last-resort CSV reader without the wider native scan.
    monkeypatch.setattr(Case, "_import_wide", lambda *_args, **_kwargs: False)
    source = tmp_path / "wide.csv"
    expected = wide_source(source)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    progress = []
    case = Case(tmp_path / "wide.timeline", settings=Settings(memory_mb=64, threads=1))
    try:
        info = case.import_csv(source, delimiter=";", progress=progress.append)
        assert info["rows"] == len(expected)
        assert "Import à mémoire réduite…" in progress
        assert [list(row[1:]) for row in case.page(View())] == expected
        assert [
            list(row[1:]) for row in case.page(View(filters=[Filter(0, "eq", "évidence")]))
        ] == [row for row in expected if row[0] == "évidence"]
        assert len(case.page(View(search="quoted"))) == len(expected)
        assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
        assert case.db.execute("SELECT current_setting('memory_limit')").fetchone()[0] == "61.0 MiB"
    finally:
        case.close()


def test_cancelling_fallback_rolls_back_every_insert(tmp_path, monkeypatch):
    monkeypatch.setattr(Case, "_import_wide", lambda *_args, **_kwargs: False)
    source = tmp_path / "wide.csv"
    wide_source(source, 150)
    case = Case(tmp_path / "wide.timeline", settings=Settings(memory_mb=64, threads=1))

    def cancel(message):
        if "64 enregistrements" in message:
            case.cancelled.set()

    try:
        with pytest.raises(OperationCancelled):
            case.import_csv(source, delimiter=";", progress=cancel)
        assert (
            case.db.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name='events'"
            ).fetchone()[0]
            == 0
        )
        assert not case.headers
    finally:
        case.close()


def test_wide_fallback_inserts_bounded_batches_without_changing_cells(tmp_path, monkeypatch):
    monkeypatch.setattr(Case, "_import_wide", lambda *_args, **_kwargs: False)
    source = tmp_path / "wide.csv"
    expected = wide_source(source, 150)
    case = Case(tmp_path / "batched.timeline", settings=Settings(memory_mb=64, threads=1))
    connection = case.db
    inserts = []

    class ObservedConnection:
        def __getattr__(self, name):
            return getattr(connection, name)

        def executemany(self, query, values):
            inserts.extend([1] * len(values))
            return connection.executemany(query, values)

        def execute(self, query, *args, **kwargs):
            if query.startswith("INSERT INTO events "):
                inserts.append(1)
            return connection.execute(query, *args, **kwargs)

    case.db = ObservedConnection()
    progress = []
    try:
        case.import_csv(source, delimiter=";", progress=progress.append)
        assert "Import à mémoire réduite…" in progress
        assert case.page(View()) == [(number, *row) for number, row in enumerate(expected, 1)]
        assert 1 < len(inserts) <= 4
    finally:
        case.close()


@pytest.fixture
def exhaust_native_csv(monkeypatch):
    import duckdb

    def reject_probe(*args, **kwargs):
        raise duckdb.OutOfMemoryException("CSV sample too large")

    monkeypatch.setattr(duckdb.DuckDBPyConnection, "read_csv", reject_probe)


@pytest.mark.parametrize(("size_mib", "char"), [(15, "x"), (2, "\x01")])
def test_low_memory_fallback_preserves_oversized_rows(tmp_path, exhaust_native_csv, size_mib, char):
    source = tmp_path / "large-cell.csv"
    large = char * (size_mib * 1024**2)
    expected = [(1, "first", "001"), (2, large, None), (3, 'last "\n雪"', "NULL")]
    with source.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(["Name", "Value"])
        writer.writerows(row[1:] for row in expected)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()

    case = Case(tmp_path / "large.timeline", settings=Settings(memory_mb=64, threads=1))
    progress = []
    try:
        info = case.import_csv(
            source, delimiter=";", progress=progress.append, provenance={"artifact": "Evidence"}
        )
        assert "Import à mémoire réduite…" in progress
        assert info["rows"] == len(expected)
        assert case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (*row, "Evidence") for row in expected
        ]
        assert info["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest() == digest
    finally:
        case.close()


def test_fallback_also_handles_schema_probe_memory_exhaustion(tmp_path, exhaust_native_csv):
    source = tmp_path / "source.csv"
    source.write_text("Name;Value\nalice;001\nbob;002\n")
    case = Case(tmp_path / "probe.timeline", settings=Settings(memory_mb=64, threads=1))
    try:
        case.import_csv(source)
        assert case.page(View()) == [(1, "alice", "001"), (2, "bob", "002")]
    finally:
        case.close()


def test_a_very_wide_file_is_read_natively_not_row_by_row(tmp_path):
    """A merged family can have thousands of columns: it must not take the slow path."""
    columns, rows = 3200, 400
    source = tmp_path / "family.csv"
    with source.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow([f"H{i}" for i in range(columns)])
        for row in range(rows):
            writer.writerow([f"v{row}" if i % 40 == 0 else "" for i in range(columns)])
    progress = []
    case = Case(tmp_path / "family.timeline", settings=Settings(memory_mb=512, threads=4))
    try:
        info = case.import_csv(source, delimiter=",", progress=progress.append)
        assert info["rows"] == rows and len(info["headers"]) == columns
        assert "Import à mémoire réduite…" not in progress
        assert case.db.execute("SELECT c40 FROM events WHERE __row_id = 7").fetchone() == ("v6",)
        assert (
            case.db.execute("SELECT current_setting('memory_limit')").fetchone()[0] == "488.2 MiB"
        )
    finally:
        case.close()


def test_wide_reader_budget_stays_within_the_container_memory_limit(tmp_path, monkeypatch):
    from fireblade.core import settings

    monkeypatch.setattr(settings, "physical_memory_mb", lambda: 16384)
    monkeypatch.setattr(settings, "available_memory_mb", lambda: 512)
    source = tmp_path / "wide.csv"
    headers = [f"H{i}" for i in range(1000)]
    with source.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerow([f"value-{i}" for i in range(1000)])
    case = Case(tmp_path / "wide.timeline", settings=Settings(memory_mb=256, threads=1))
    connection = case.db
    observed = []

    class ObservedConnection:
        def __getattr__(self, name):
            return getattr(connection, name)

        def execute(self, query, *args, **kwargs):
            result = connection.execute(query, *args, **kwargs)
            if query.startswith("SET memory_limit="):
                observed.append(
                    connection.execute("SELECT current_setting('memory_limit')").fetchone()[0]
                )
            return result

    case.db = ObservedConnection()
    try:
        connection.execute("BEGIN")
        imported = case._import_wide(
            str(source), source.stat().st_size, headers, {"header": True}, [], lambda _: None
        )
        if imported:
            assert connection.execute("SELECT c0,c999 FROM events").fetchall() == [
                ("value-0", "value-999")
            ]
        connection.execute("ROLLBACK")
        assert observed
        assert all(float(value.split()[0]) <= 512 for value in observed), observed
        assert (
            connection.execute("SELECT current_setting('memory_limit')").fetchone()[0]
            == "244.1 MiB"
        )
    finally:
        case.close()
