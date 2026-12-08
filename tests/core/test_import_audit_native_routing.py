"""Artifact routing and partial-output receipts, independent of the native CLI build."""

from pathlib import Path

import pytest

from fireblade.core.collection import Collection, ToolPack, identify, sha256
from fireblade.core.settings import Settings


@pytest.mark.parametrize(
    "name,signature",
    [
        ("$I30", b"INDX"),
        ("C_$I30", b"INDX"),
        ("$SDS", b"\x00\x00\x00\x00"),
        ("$Secure_$SDS", b"\x00\x00\x00\x00"),
        ("$LogFile", b"RSTR"),
    ],
)
def test_legitimate_native_ntfs_members_choose_mftecmd(tmp_path, name, signature):
    # Only dispatch is under test; these inert bytes never go to a binary parser.
    source = tmp_path / name
    source.write_bytes(signature + b"ordinary offline fixture")
    assert identify(source) == ["MFTECmd"]


def test_a_named_ordinary_invoice_is_not_recycle_bin_metadata(tmp_path):
    source = tmp_path / "$invoice.txt"
    source.write_text("Receipt from local shop\n")
    assert identify(source) == []


@pytest.mark.parametrize("suffix,separator", [(".csv", ","), (".tsv", "\t")])
def test_delimited_exports_in_log_directory_are_native_tabular(tmp_path, suffix, separator):
    directory = tmp_path / "var" / "log"
    directory.mkdir(parents=True)
    source = directory / ("inventory" + suffix)
    source.write_text(f"ID{separator}Text\n0001{separator}note\n")
    assert identify(source) == ["native"]


def test_mftecmd_partial_pages_are_reported_even_when_csv_has_records(tmp_path, monkeypatch):
    source = tmp_path / "$LogFile"
    source.write_bytes(b"RSTR" + b"ordinary routing fixture")
    pack = ToolPack(tmp_path / "pack")
    monkeypatch.setattr(ToolPack, "command", lambda _, tool: [tool])

    def reader_output(command, cwd, log, timeout=3600):
        # A pinned actual native reader log uses this wording (exit code 0);
        # keep the adapter's parsing, accounting and DuckDB import real.
        out = Path(command[command.index("--csv") + 1])
        (out / "records.csv").write_text("Sequence,Offset\n1,2\n", encoding="utf-8")
        Path(log).write_text(
            "Log records found: 1\n1 problem(s) with pages or records were found and skipped. "
            "Use --debug to see them\n",
            encoding="utf-8",
        )

    monkeypatch.setattr("fireblade.core.collection.execute", reader_output)
    collection = Collection(source, tmp_path / "work", pack, settings=Settings(threads=1))
    report = collection.parse()
    [entry] = report["files"]
    assert entry["sha256"] == sha256(source)
    assert entry["status"] == "attention"
    [run] = entry["runs"]
    assert run["status"] == "complete_with_warnings"
    assert any("found and skipped" in warning for warning in run["warnings"])
    assert len(report["documents"]) == 1
    assert report["documents"][0]["verification"]["rows"] == 1


@pytest.mark.parametrize("name", ["inventory.sqlite", "inventory.db", "InventoryApplication.db"])
def test_ordinary_inventory_sqlite_is_not_mistaken_for_amcache(tmp_path, name):
    import sqlite3
    from contextlib import closing

    source = tmp_path / name
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE Stock (SKU TEXT, Quantity INTEGER)")
        db.execute("INSERT INTO Stock VALUES ('0001', 17)")
        db.commit()
    before = sha256(source)
    assert identify(source) == ["SQLECmd"]
    assert sha256(source) == before


def test_amcache_inventory_sqlite_and_hive_keep_their_specialized_route(tmp_path):
    import sqlite3
    from contextlib import closing

    # The newer offline Amcache format stores ItemKey/LastModified in the
    # Inventory*.db tables, rather than treating any inventory basename as
    # that format (ordinary asset inventories are often SQLite too).
    source = tmp_path / "InventoryApplication.db"
    with closing(sqlite3.connect(source)) as db:
        db.execute(
            "CREATE TABLE InventoryApplication (ItemKey TEXT, LastModified INTEGER, Name TEXT)"
        )
        db.execute(
            "INSERT INTO InventoryApplication VALUES ('example-key', 132885731293361997, 'Notes')"
        )
        db.commit()
    before = sha256(source)
    assert identify(source) == ["AmcacheParser"]
    assert sha256(source) == before
    hive = tmp_path / "InventoryApplication.hve"
    hive.write_bytes(b"regf" + b"offline routing fixture")
    assert identify(hive) == ["AmcacheParser"]
