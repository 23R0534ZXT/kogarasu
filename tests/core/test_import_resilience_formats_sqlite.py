"""Companion identity and table values in ordinary independently collected SQLite files."""

import csv
import hashlib
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from fireblade.core import generic_files


def contents(path):
    with Path(path).open(encoding="utf-8", newline="") as stream:
        return list(csv.reader(stream))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(live, target, label, wal):
    """Checkpoint a base row, then commit a second real transaction to a separate WAL."""
    with closing(sqlite3.connect(live)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        db.execute("CREATE TABLE notes (Id TEXT, Label TEXT)")
        db.execute("INSERT INTO notes VALUES ('0001', ?)", (label + " first",))
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        shutil.copyfile(live, target)
        if wal:
            db.execute("INSERT INTO notes VALUES ('0002', ?)", (label + " second",))
            db.commit()
            shutil.copyfile(live.with_name(live.name + "-wal"), wal)


@pytest.mark.parametrize("both_have_wal", [False, True])
def test_sqlite_each_case_distinct_database_uses_its_own_wal(tmp_path, both_have_wal):
    capture = tmp_path / "capture"
    capture.mkdir()
    east, west = capture / "Survey.db", capture / "survey.db"
    east_wal, west_wal = capture / "Survey.db-WAL", capture / "survey.db-wal"
    snapshot(tmp_path / "first", east, "east", east_wal)
    if west.exists():
        pytest.skip("fixture requires a case-sensitive directory")
    snapshot(tmp_path / "second", west, "west", west_wal if both_have_wal else None)
    before = {p.name: digest(p) for p in capture.iterdir()}
    for db, expected in (
        (east, [["0001", "east first"], ["0002", "east second"]]),
        (west, [["0001", "west first"]] + ([["0002", "west second"]] if both_have_wal else [])),
    ):
        output = tmp_path / db.stem
        output.mkdir()
        result = generic_files.parse(db, output)
        [table] = result["outputs"]
        assert table["table"] == "notes" and not result["warnings"]
        assert contents(table["csv"]) == [["Id", "Label"], *expected]
    assert before == {p.name: digest(p) for p in capture.iterdir()}


def test_mixed_case_sqlite_wal_with_two_possible_owners_is_reported(tmp_path):
    east, west = tmp_path / "Survey.db", tmp_path / "survey.db"
    wal = tmp_path / "SURVEY.DB-WAL"
    snapshot(tmp_path / "first", east, "east", wal)
    if west.exists():
        pytest.skip("fixture requires a case-sensitive directory")
    snapshot(tmp_path / "second", west, "west", None)
    output = tmp_path / "result"
    output.mkdir()
    before = {p: digest(p) for p in (east, west, wal)}
    with pytest.raises(ValueError, match="(?i)ambiguous"):
        generic_files.parse(west, output)
    assert not list(output.iterdir())
    assert before == {p: digest(p) for p in (east, west, wal)}


def test_unreadable_table_rows_never_leave_a_trusted_looking_partial_csv(tmp_path, monkeypatch):
    """SQLite raises an actual read error after delivering a prefix of one table."""
    source = tmp_path / "field-book.sqlite"
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE measurements (id INTEGER, reading TEXT)")
        db.executemany(
            "INSERT INTO measurements VALUES (?, 'measurement')", [(i,) for i in range(500)]
        )
        db.execute("CREATE TABLE notes (id TEXT)")
        db.execute("INSERT INTO notes VALUES ('documented separately')")
        db.commit()
    source_digest = digest(source)
    output = tmp_path / "tables"
    output.mkdir()
    connect = sqlite3.connect

    def open_faulting_database(*args, **kwargs):
        db = connect(*args, **kwargs)
        steps = 0

        def interrupt_measurements():
            nonlocal steps
            steps += 1
            return int(steps == 200)

        db.set_progress_handler(interrupt_measurements, 1)
        return db

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", open_faulting_database)
        result = generic_files.parse(source, output)
    assert len(result["warnings"]) == 1 and "measurements" in result["warnings"][0]
    [table] = result["outputs"]
    assert table["table"] == "notes" and contents(table["csv"]) == [
        ["id"],
        ["documented separately"],
    ]
    assert set(output.iterdir()) == {Path(table["csv"])}
    assert digest(source) == source_digest


def test_interrupted_inventory_file_can_be_retried_without_trusting_a_prefix(tmp_path):
    source = tmp_path / "device.bin"
    other = tmp_path / "second.bin"
    source.write_bytes(b"\x00\x01\x02")
    other.write_bytes(b"\x00\x11")
    target = tmp_path / "inventory.csv"

    def record_progress(path, row):
        if path == other:
            raise OSError("simulated report I/O error")

    with pytest.raises(OSError, match="simulated report"):
        generic_files.write_inventory([source, other], target, on_row=record_progress)
    assert not target.exists()
    assert generic_files.write_inventory([source, other], target) == 2
    [header, first, second] = contents(target)
    assert [row[header.index("SHA-256")] for row in (first, second)] == [
        digest(source),
        digest(other),
    ]
    # An existing output belongs to the caller, including when a duplicate is refused.
    before = digest(target)
    with pytest.raises(FileExistsError):
        generic_files.write_inventory([source], target)
    assert digest(target) == before


def test_rollback_warning_belongs_to_the_matching_database_only(tmp_path):
    capture = tmp_path / "capture"
    capture.mkdir()
    east, west = capture / "Survey.db", capture / "survey.db"
    with closing(sqlite3.connect(tmp_path / "working")) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("CREATE TABLE notes (id TEXT)")
        db.execute("INSERT INTO notes VALUES ('0001')")
        db.commit()
        db.execute("INSERT INTO notes VALUES ('uncommitted')")
        shutil.copyfile(tmp_path / "working", east)
        shutil.copyfile(tmp_path / "working-journal", capture / "Survey.db-JOURNAL")
        db.rollback()
    if west.exists():
        pytest.skip("fixture requires a case-sensitive directory")
    with closing(sqlite3.connect(west)) as db:
        db.execute("CREATE TABLE notes (id TEXT)")
        db.execute("INSERT INTO notes VALUES ('0002')")
        db.commit()
    before = {p.name: digest(p) for p in capture.iterdir()}
    for db_file, record, has_journal in ((east, "0001", True), (west, "0002", False)):
        output = tmp_path / db_file.stem
        output.mkdir()
        result = generic_files.parse(db_file, output)
        [table] = result["outputs"]
        assert contents(table["csv"]) == [["id"], [record]]
        assert any("rollback journal" in w.lower() for w in result["warnings"]) is has_journal
    assert {p.name: digest(p) for p in capture.iterdir()} == before
