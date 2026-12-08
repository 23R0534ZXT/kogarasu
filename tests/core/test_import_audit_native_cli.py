"""Artifact reader CLI regression checks and real pinned fixture qualification."""

import csv
import hashlib
import json
import os
import shutil
import struct
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from fireblade.core import collection

STAMP_FORMAT = "yyyy-MM-dd HH:mm:ss.fffffff"


def test_amcache_includes_program_files_and_isolates_sqlite_temp(tmp_path, monkeypatch):
    pack = collection.ToolPack(tmp_path / "readers")
    dll = pack.root / "AmcacheParser/AmcacheParser.dll"
    dll.parent.mkdir(parents=True)
    dll.touch()
    monkeypatch.setattr(collection.ToolPack, "dotnet", staticmethod(lambda root: "dotnet"))
    args = pack.arguments("AmcacheParser", tmp_path / "Amcache.hve", tmp_path / "output")
    assert "-i" in args, "Without -i, the old hive export omits associated program files"
    assert Path(args[args.index("--temp") + 1]).parent == tmp_path / "output"


@pytest.mark.parametrize(
    "tool", ["AmcacheParser", "AppCompatCacheParser", "PECmd", "LECmd", "JLECmd", "RBCmd"]
)
def test_ntfs_filetime_reader_arguments_do_not_round_to_seconds(tool, tmp_path, monkeypatch):
    pack = collection.ToolPack(tmp_path / "readers")
    dll = pack.root / tool / (tool + ".dll")
    dll.parent.mkdir(parents=True)
    dll.touch()
    monkeypatch.setattr(collection.ToolPack, "dotnet", staticmethod(lambda root: "dotnet"))
    args = pack.arguments(tool, tmp_path / "source", tmp_path / "output")
    assert "--dt" in args
    assert args[args.index("--dt") + 1] == STAMP_FORMAT


@pytest.fixture(scope="module")
def native_pack():
    root = os.environ.get("FIREBLADE_IMPORT_AUDIT_READERS")
    fixtures = os.environ.get("FIREBLADE_IMPORT_AUDIT_PACK")
    if not root or not fixtures:
        pytest.skip("Optional pinned native reader and public training fixture pack not staged")
    pack = collection.ToolPack(Path(root).resolve())
    return pack, Path(fixtures).resolve()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fixture_copy(native_pack, tmp_path, folder, name):
    _, source_pack = native_pack
    source = source_pack / "01-Windows/01-Collecte-principale" / folder / name
    manifest = json.loads(
        (Path(__file__).parents[2] / "config/forensic-qa-fixtures.json").read_text()
    )
    expected = next(row["sha256"] for row in manifest if row["name"] == name)
    assert digest(source) == expected
    copied = tmp_path / "evidence" / name
    copied.parent.mkdir(exist_ok=True)
    shutil.copyfile(source, copied)
    copied.chmod(0o444)
    assert digest(copied) == expected
    return copied


def run_reader(native_pack, source, tool, out):
    pack, _ = native_pack
    before = digest(source)
    out.mkdir()
    process = subprocess.run(
        pack.arguments(tool, source, out),
        cwd=pack.root / tool,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=90,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    assert digest(source) == before
    outputs = {}
    for path in out.rglob("*.csv"):
        with path.open(encoding="utf-8-sig", newline="") as stream:
            outputs[path.name] = list(csv.DictReader(stream))
    return outputs


def test_pinned_amcache_preserves_all_hive_file_ids_and_paths(native_pack, tmp_path):
    from dissect.regf import RegistryHive

    source = fixture_copy(native_pack, tmp_path, "AmcacheParser", "Amcache.hve")
    # Independent raw registry enumeration, not the output of AmcacheParser.
    with source.open("rb") as stream:
        root = RegistryHive(stream).root().subkey("Root")
        expected = Counter(
            (key.name, key.value("15").value)
            for volume in root.subkey("File").subkeys()
            for key in volume.subkeys()
        )
        programs = {key.name for key in root.subkey("Programs").subkeys()}
    assert sum(expected.values()) == 136 and len(programs) == 3
    outputs = run_reader(native_pack, source, "AmcacheParser", tmp_path / "out")
    got = Counter(
        (row["FileID"], row["FullPath"])
        for name, records in outputs.items()
        if name.endswith("FileEntries.csv")
        for row in records
    )
    assert got == expected
    assert {
        row["ProgramID"]
        for name, records in outputs.items()
        if name.endswith("ProgramEntries.csv")
        for row in records
    } == programs


def test_pinned_prefetch_preserves_run_time_100ns(native_pack, tmp_path):
    source = fixture_copy(native_pack, tmp_path, "PECmd", "KAPE.pf")
    # Version 30 decompressed SCCA, first last-run FILETIME at byte 128.
    data = source.read_bytes()
    assert data[:8] == struct.pack("<I4s", 30, b"SCCA")
    assert struct.unpack_from("<Q", data, 128)[0] == 132885635713497244
    outputs = run_reader(native_pack, source, "PECmd", tmp_path / "out")
    summary = next(rows for name, rows in outputs.items() if name.endswith("PECmd_Output.csv"))
    timeline = next(rows for name, rows in outputs.items() if name.endswith("_Timeline.csv"))
    assert len(summary) == len(timeline) == 1
    assert summary[0]["ExecutableName"] == "KAPE.EXE"
    assert summary[0]["RunCount"] == "1"
    assert summary[0]["LastRun"] == timeline[0]["RunTime"] == "2022-02-05 19:39:31.3497244"


def test_pinned_recycle_bin_preserves_deletion_time_100ns(native_pack, tmp_path):
    source = fixture_copy(native_pack, tmp_path, "RBCmd", "$IRL4KYI.txt")
    # The source's v2 record stores path + size + deletion FILETIME.
    version, size, stamp, chars = struct.unpack_from("<QQQI", source.read_bytes())
    assert (version, size, stamp, chars) == (2, 0, 132886518329810000, 47)
    path = source.read_bytes()[28:].decode("utf-16-le").rstrip("\0")
    outputs = run_reader(native_pack, source, "RBCmd", tmp_path / "out")
    rows = next(iter(outputs.values()))
    assert len(rows) == 1
    assert rows[0]["FileName"] == path
    assert rows[0]["FileSize"] == "0"
    assert rows[0]["DeletedOn"] == "2022-02-06 20:10:32.9810000"


def test_real_srum_keeps_exact_source_times_and_provider_counts(native_pack, tmp_path):
    from dissect.esedb import EseDB

    from fireblade.core.srum import parse

    source = fixture_copy(native_pack, tmp_path, "SrumECmd", "SRUDB.dat")
    before = digest(source)
    with source.open("rb") as stream:
        raw = EseDB(stream)
        providers = Counter()
        expected = {}
        names = {
            "{5C8CF1C7-7257-4F13-B223-970EF5939312}": "AppTimelineProvider",
            "{7ACBBAA3-D029-4BE4-9A7A-0885927F1D8F}": "VfuProvider",
            "{973F5D5C-1D90-4944-BE8E-24B94231A174}": "NetworkUsage",
            "{D10CA2FE-6FCF-4F6D-848E-B2E99266FA89}": "AppResourceUseInfo",
            "{DD6636C4-8929-4683-974E-22C046A43763}": "NetworkConnection",
        }
        for table in raw.tables():
            if table.name in names:
                label = names[table.name]
                records = list(table.records())
                providers[label] += len(records)
                if records and label == "NetworkConnection":
                    expected.update(
                        id=int(records[0].get("AutoIncId")),
                        raw_time=int(records[0].get("TimeStamp")),
                        connect_time=int(records[0].get("ConnectStartTime")),
                    )
    assert dict(providers) == {
        "AppTimelineProvider": 163,
        "VfuProvider": 4,
        "NetworkUsage": 23,
        "AppResourceUseInfo": 118,
        "NetworkConnection": 1,
    }
    assert expected == dict(id=1, raw_time=4676362306390333121, connect_time=132885731293361997)
    out = tmp_path / "out"
    out.mkdir()
    outcome = parse(source, out)
    assert not outcome["warnings"]
    assert {item["table"]: item["rows"] for item in outcome["outputs"]} == providers
    target = next(
        item["csv"] for item in outcome["outputs"] if item["table"] == "NetworkConnection"
    )
    with Path(target).open(encoding="utf-8", newline="") as stream:
        records = list(csv.DictReader(stream))
    assert len(records) == 1
    row = records[0]
    assert row["Id"] == "1"
    assert row["SRUM_Raw_TimeStamp"] == "4676362306390333121"
    assert row["SRUM_Raw_ConnectStartTime"] == "132885731293361997"
    assert row["ConnectStartTime"] == "2022-02-05T22:18:49.3361997+00:00"
    assert digest(source) == before


@pytest.mark.parametrize("lowercase", [False, True])
def test_actual_amcache_inventory_databases_are_read_individually_with_their_own_wal(
    native_pack, tmp_path, lowercase
):
    import sqlite3
    from contextlib import closing

    from fireblade.core.engine import Case
    from fireblade.core.settings import Settings

    pack, _ = native_pack
    folder = tmp_path / "evidence"
    folder.mkdir()
    installer_name = "InventoryInstaller.db"
    office_name = "InventoryMiscellaneousOfficeAddIn.db"
    installer = folder / (installer_name.lower() if lowercase else installer_name)
    office = folder / (office_name.lower() if lowercase else office_name)
    with closing(sqlite3.connect(installer)) as db:
        db.execute(
            "CREATE TABLE InventoryInstaller_0 (ItemKey TEXT PRIMARY KEY, LastModified INTEGER, InstallerName TEXT)"
        )
        db.execute(
            "INSERT INTO InventoryInstaller_0 VALUES ('installer-key', 132885731293361997, 'Sample installer')"
        )
        db.commit()
    # Keep one committed row present only in the WAL of the second database.
    with closing(sqlite3.connect(office)) as db:
        db.execute(
            "CREATE TABLE InventoryMiscellaneousOfficeAddIn_0 (ItemKey TEXT PRIMARY KEY, LastModified INTEGER, AddInName TEXT)"
        )
        db.commit()
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(
            "INSERT INTO InventoryMiscellaneousOfficeAddIn_0 VALUES ('addin-key', 132885731293361998, 'Sample add-in')"
        )
        db.commit()
        wal = office.with_name(office.name + "-wal")
        shm = office.with_name(office.name + "-shm")
        assert wal.stat().st_size > 0
        before = {str(path): digest(path) for path in (installer, office, wal, shm)}
        # Running AmcacheParser -f a database scans every *.db beside it.
        # One native invocation per evidence source must receive only that
        # database and its companions; otherwise the sibling rows are attributed
        # to the wrong SHA as well as duplicated.
        work = collection.Collection(
            [installer, office],
            tmp_path / "work",
            pack,
            settings=Settings(threads=1),
            organization="files",
        )
        report = work.parse()
        entries = {Path(entry["path"]): entry for entry in report["files"]}
        assert set(entries) == {installer, office}
        for source, table_prefix, marker_field, marker in [
            (installer, "InventoryInstaller", "InstallerName", "Sample installer"),
            (
                office,
                "InventoryMiscellaneousOfficeAddIn",
                "AddInName",
                "Sample add-in",
            ),
        ]:
            entry = entries[source]
            assert entry["sha256"] == before[str(source)]
            assert entry["status"] == "complete", entry.get("reason")
            [run] = entry["runs"]
            assert run["tool"] == "AmcacheParser"
            [output] = run["outputs"]
            with Path(output["csv"]).open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            assert len(rows) == 1 and rows[0][marker_field] == marker
            assert table_prefix in Path(output["csv"]).name
            case = Case(output["analysis"])
            try:
                assert case.info["sha256"] == before[str(source)]
                assert case.info["path"] == str(source)
                assert case.info["rows"] == 1
                if source == office:
                    assert case.info["companions"] == {
                        str(wal): before[str(wal)],
                        str(shm): before[str(shm)],
                    }
            finally:
                case.close()
        assert all(digest(Path(path)) == value for path, value in before.items())
