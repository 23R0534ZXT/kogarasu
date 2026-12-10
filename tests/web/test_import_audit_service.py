"""Independent import contracts over valid disposable evidence.

These exercise the public Host entry points, not just reader internals. Each
fixture has an independently stated row/value or source-identity oracle.
"""

import base64
import hashlib
import io
import json
import shutil
import sqlite3
import tarfile
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fireblade.web.server import create_app


@pytest.fixture
def intake(tmp_path):
    with TestClient(create_app(tmp_path / "cases", "0.16.4")) as client:
        created = client.post("/api/cases", json={"name": "Independent intake"})
        created.raise_for_status()
        yield client, "/api/cases/" + created.json()["id"]


def _job(client, base, **fields):
    started = client.post(base + "/import-jobs", data=fields)
    assert started.status_code == 200, started.text
    identifier = started.json()["job"]
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        state = client.get(f"/api/import-jobs/{identifier}").raise_for_status().json()
        if state["status"] not in ("running", "pending", "queued", "cancelling"):
            return state
        time.sleep(0.05)
    pytest.fail("Import did not reach a terminal state")


def _analyses(client, base):
    return client.get(base).raise_for_status().json()["analyses"]


def _values(client, base, index, *names):
    payload = client.get(base + f"/analyses/{index}/rows?limit=100").raise_for_status().json()
    columns = [payload["columns"].index(name) for name in names]
    return [tuple(row[column] for column in columns) for row in payload["rows"]]


def _receipts(client, base):
    return (
        client.get(base + "/imports?reader_details=true").raise_for_status().json()["collections"]
    )


@pytest.mark.parametrize("async_job", [False, True])
def test_folder_named_like_workbook_is_still_a_folder(intake, tmp_path, async_job):
    client, base = intake
    source = tmp_path / "capture.xlsx"
    (source / "nested").mkdir(parents=True)
    csv = source / "hosts.csv"
    tsv = source / "nested" / "counts.tsv"
    csv.write_text("Host,Count\nalpha,01\nbeta,02\n", encoding="utf-8")
    tsv.write_text("Host\tCount\ngamma\t03\n", encoding="utf-8")
    preview = client.post(base + "/preview", json={"source": str(source)}).raise_for_status().json()
    assert preview["kind"] == "folder" and preview["count"] == 2
    if async_job:
        state = _job(client, base, source=str(source), organization="files")
        assert state["status"] == "complete", state
    else:
        result = client.post(
            base + "/import", json={"source": str(source), "organization": "files"}
        )
        assert result.status_code == 200, result.text
        assert result.json()["status"] == "complete"
    analyses = _analyses(client, base)
    assert len(analyses) == 2
    records = [
        row for item in analyses for row in _values(client, base, item["index"], "Host", "Count")
    ]
    assert sorted(records) == [("alpha", "01"), ("beta", "02"), ("gamma", "03")]
    [receipt] = _receipts(client, base)
    assert {Path(file["path"]): file["sha256"] for file in receipt["files"]} == {
        path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (csv, tsv)
    }


def test_multiple_local_paths_share_layout_without_copying_or_renaming(intake, tmp_path):
    client, base = intake
    sources = []
    for name, value in (("first", "0001"), ("second", "0002")):
        path = tmp_path / name / "events.csv"
        path.parent.mkdir()
        path.write_text(f"Host,Count\n{name},{value}\n", encoding="utf-8")
        sources.append(path)
    state = _job(client, base, sources=[str(path) for path in sources], organization="combined")
    assert state["status"] == "complete", state
    [analysis] = _analyses(client, base)
    assert sorted(_values(client, base, analysis["index"], "Host", "Count")) == [
        ("first", "0001"),
        ("second", "0002"),
    ]
    [receipt] = _receipts(client, base)
    imported = {Path(file["path"]): file["sha256"] for file in receipt["files"]}
    assert imported == {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}


def test_overlapping_folder_selection_reads_every_unique_file_once(intake, tmp_path):
    client, base = intake
    first = tmp_path / "first"
    second = tmp_path / "second"
    sub = first / "nested"
    sub.mkdir(parents=True)
    second.mkdir()
    sources = [first / "one.csv", sub / "two.csv", second / "three.csv"]
    for ordinal, path in enumerate(sources, 1):
        path.write_text(f"Host,Count\n{path.stem},{ordinal:03d}\n", encoding="utf-8")
    state = _job(
        client,
        base,
        sources=[str(first), str(sub), str(sources[0]), str(second), str(first)],
        organization="combined",
        parsing_threads="2",
    )
    assert state["status"] == "complete", state
    [analysis] = _analyses(client, base)
    assert sorted(_values(client, base, analysis["index"], "Host", "Count")) == [
        ("one", "001"),
        ("three", "003"),
        ("two", "002"),
    ]
    [receipt] = _receipts(client, base)
    assert len(receipt["files"]) == 3
    assert {Path(file["path"]) for file in receipt["files"]} == set(sources)


def test_generic_preview_agrees_with_readers_and_inventory(intake, tmp_path):
    client, base = intake
    source = tmp_path / "ordinary"
    source.mkdir()
    inputs = {
        "settings.json": (b'{"owner":"analyst","count":14}', ["Files"]),
        "notes.md": (b"first note\nsecond note\n", ["Files"]),
        "record.bin": (b"\x00\x01\x02\x03\x00\x00\x05", ["Inventory"]),
    }
    for name, (data, readers) in inputs.items():
        path = source / name
        path.write_bytes(data)
        preview = (
            client.post(base + "/preview", json={"source": str(path)}).raise_for_status().json()
        )
        assert preview["readers"] == readers and preview["kind"] != "unknown", preview
    folder = client.post(base + "/preview", json={"source": str(source)}).raise_for_status().json()
    assert {item["name"]: item["readers"] for item in folder["files"]} == {
        name: readers for name, (_, readers) in inputs.items()
    }
    state = _job(client, base, source=str(source), organization="files")
    assert state["status"] == "complete", state
    [receipt] = _receipts(client, base)
    by_name = {file["name"]: file for file in receipt["files"]}
    for name, (data, readers) in inputs.items():
        assert by_name[name]["status"] == "complete"
        assert by_name[name]["tools"] == readers
        assert by_name[name]["sha256"] == hashlib.sha256(data).hexdigest()


def test_inventory_status_counts_original_binary_files_not_generated_table(intake, tmp_path):
    client, base = intake
    source = tmp_path / "inventory"
    source.mkdir()
    records = {
        "one.bin": b"\x00\x01\x00",
        "two.bin": b"\x00\x02\x03\x04",
        "notes.md": b"A real observation\n",
    }
    for name, data in records.items():
        (source / name).write_bytes(data)
    state = _job(client, base, source=str(source))
    assert state["status"] == "complete", state
    assert state["result"]["read_files"] == 3
    [receipt] = _receipts(client, base)
    originals = [item for item in receipt["files"] if not item.get("generated")]
    generated = [item for item in receipt["files"] if item.get("generated")]
    assert {item["name"]: item["sha256"] for item in originals} == {
        name: hashlib.sha256(data).hexdigest() for name, data in records.items()
    }
    assert len(generated) == 1 and generated[0]["name"] == "Files inventory.csv"
    listing = client.get(base + "/collection-files").raise_for_status().json()
    assert sum(bool(item.get("generated")) for item in listing["files"]) == 1


def test_generated_inventory_uses_its_own_encoding_and_delimiter(intake, tmp_path):
    client, base = intake
    source = tmp_path / "inventory-options"
    source.mkdir()
    binary = source / "Résumé.bin"
    binary.write_bytes(b"\x00\x01\x00")
    (source / "observations.csv").write_bytes("Host;Count\nÉté;0001\n".encode("cp1252"))
    state = _job(client, base, source=str(source), delimiter=";", encoding="cp1252")
    assert state["status"] == "complete", state
    analyses = _analyses(client, base)
    assert len(analyses) == 2
    [inventory] = [item for item in analyses if "inventory" in item["label"].casefold()]
    assert _values(client, base, inventory["index"], "Name", "SHA-256") == [
        (binary.name, hashlib.sha256(binary.read_bytes()).hexdigest())
    ]
    [table] = [item for item in analyses if item is not inventory]
    assert _values(client, base, table["index"], "Host", "Count") == [("Été", "0001")]


@pytest.mark.parametrize("kind", ["zip", "tar.gz"])
def test_archive_signature_beats_workbook_filename_in_preview_and_import(intake, tmp_path, kind):
    client, base = intake
    path = tmp_path / "capture.xlsx"
    data = b"Host,Count\narchive,0042\n"
    if kind == "zip":
        with zipfile.ZipFile(path, "w") as bundle:
            bundle.writestr("records.csv", data)
    else:
        with tarfile.open(path, "w:gz") as bundle:
            record = tarfile.TarInfo("records.csv")
            record.size = len(data)
            bundle.addfile(record, io.BytesIO(data))
    preview = client.post(base + "/preview", json={"source": str(path)}).raise_for_status().json()
    assert preview["kind"] == "archive", preview
    state = _job(client, base, source=str(path))
    assert state["status"] == "complete", state
    [analysis] = _analyses(client, base)
    assert _values(client, base, analysis["index"], "Host", "Count") == [("archive", "0042")]


def test_incorrect_encoding_preview_is_explicitly_not_importable(intake, tmp_path):
    client, base = intake
    path = tmp_path / "french.csv"
    path.write_bytes("ID;Name\n0007;Été\n".encode("cp1252"))
    incorrect = (
        client.post(
            base + "/preview", json={"source": str(path), "delimiter": ";", "encoding": "utf-8"}
        )
        .raise_for_status()
        .json()
    )
    assert incorrect["importable"] is False
    assert "encoding" in incorrect["note"].lower()
    correct = (
        client.post(
            base + "/preview", json={"source": str(path), "delimiter": ";", "encoding": "cp1252"}
        )
        .raise_for_status()
        .json()
    )
    assert correct["importable"] is True
    assert correct["rows"] == [["0007", "Été"]]


def test_actual_legacy_excel_time_preview_matches_import(intake, tmp_path):
    client, base = intake
    fixture = Path(__file__).parents[1] / "fixtures" / "legacy-import-audit.json"
    payload = json.loads(fixture.read_text())
    path = tmp_path / "observations.xls"
    path.write_bytes(base64.b64decode(payload["base64"]))
    preview = (
        client.post(base + "/preview", json={"source": str(path), "sheet": "Observations"})
        .raise_for_status()
        .json()
    )
    assert preview["rows"][0][:4] == [
        "0001",
        "2025-12-08 00:00:00",
        "2025-12-08 12:34:56",
        "08:30:15",
    ]
    assert preview["rows"][1][:4] == [
        "9007199254740993",
        "2026-01-02 00:00:00",
        "2026-01-02 00:00:00",
        "00:00:00",
    ]
    state = _job(client, base, source=str(path), sheet="Observations")
    assert state["status"] == "complete", state
    [analysis] = _analyses(client, base)
    assert _values(client, base, analysis["index"], "ID", "At") == [
        ("0001", "08:30:15"),
        ("9007199254740993", "00:00:00"),
    ]


def test_sqlite_tables_have_distinct_labels_and_exact_source_table_identity(intake, tmp_path):
    client, base = intake
    source = tmp_path / "records.sqlite"
    with sqlite3.connect(source) as database:
        database.execute("CREATE TABLE Visits (Host TEXT, Count TEXT)")
        database.execute("INSERT INTO Visits VALUES ('LAB', '0007')")
        database.execute("CREATE TABLE Notes (Host TEXT, Count TEXT)")
        database.execute("INSERT INTO Notes VALUES ('OTHER', '0011')")
    state = _job(client, base, source=str(source))
    assert state["status"] == "complete", state
    analyses = _analyses(client, base)
    assert len(analyses) == 2
    by_table = {item["source_info"]["reader_table"]: item for item in analyses}
    assert set(by_table) == {"Visits", "Notes"}
    assert len({item["label"] for item in analyses}) == 2
    assert _values(client, base, by_table["Visits"]["index"], "Host", "Count") == [("LAB", "0007")]
    assert _values(client, base, by_table["Notes"]["index"], "Host", "Count") == [("OTHER", "0011")]
    assert all(
        item["source_info"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
        for item in analyses
    )


def test_partial_sqlite_wal_read_has_explicit_job_warning_and_exact_committed_rows(
    intake, tmp_path
):
    client, base = intake
    live = tmp_path / "live.sqlite"
    source = tmp_path / "observations.sqlite"
    wal = source.with_name(source.name + "-wal")
    with sqlite3.connect(live) as database:
        assert database.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        database.execute("CREATE TABLE records (ID TEXT, Label TEXT)")
        database.execute("INSERT INTO records VALUES ('0001','checkpointed')")
        database.commit()
        database.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for identifier, label in (("0002", "committed"), ("0003", "interrupted transfer")):
            database.execute("INSERT INTO records VALUES (?,?)", (identifier, label))
            database.commit()
        shutil.copyfile(live, source)
        wal.write_bytes(live.with_name(live.name + "-wal").read_bytes()[:-17])
    before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (source, wal)}
    state = _job(client, base, source=str(source))
    assert state["status"] == "complete_with_warnings", state
    assert state["result"]["warning_files"] == 1
    assert state["result"]["read_files"] == 1
    [analysis] = _analyses(client, base)
    assert _values(client, base, analysis["index"], "ID", "Label") == [
        ("0001", "checkpointed"),
        ("0002", "committed"),
    ]
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in before} == before


def test_explicit_raw_sqlite_read_keeps_previous_interpretation_and_all_tables(intake, tmp_path):
    client, base = intake
    source = tmp_path / "review.sqlite"
    with sqlite3.connect(source) as database:
        database.execute("CREATE TABLE Visits (Host TEXT, Count TEXT)")
        database.execute("INSERT INTO Visits VALUES ('LAB', '0007')")
        database.execute("CREATE TABLE Notes (Host TEXT, Count TEXT)")
        database.execute("INSERT INTO Notes VALUES ('OTHER', '0011')")
    initial = _job(client, base, source=str(source))
    assert initial["status"] == "complete"
    before = {item["recorded_path"] for item in _analyses(client, base)}
    [receipt] = _receipts(client, base)
    options = client.get(base + "/unread").raise_for_status().json()["readers"]
    assert "sqlite" in options
    result = (
        client.post(
            base + f"/collections/{receipt['name']}/retry",
            json={"path": str(source), "reader": "sqlite"},
        )
        .raise_for_status()
        .json()
    )
    assert result["analyses_added"] == 2
    analyses = _analyses(client, base)
    assert len(analyses) == 4 and before <= {item["recorded_path"] for item in analyses}
    raw = {
        item["source_info"]["reader_table"]: item
        for item in analyses
        if item["source_info"].get("parser") == "SQLiteTables"
    }
    assert set(raw) == {"Visits", "Notes"}
    assert _values(client, base, raw["Visits"]["index"], "Host", "Count") == [("LAB", "0007")]
    assert _values(client, base, raw["Notes"]["index"], "Host", "Count") == [("OTHER", "0011")]
    assert len({item["label"] for item in analyses}) == 4


def test_mapped_sqlite_review_is_resolved_by_complete_raw_tables(intake, tmp_path):
    client, base = intake
    source = tmp_path / "catalog.sqlite"
    with sqlite3.connect(source) as database:
        database.execute("CREATE TABLE Visits (Host TEXT, Count TEXT)")
        database.execute("INSERT INTO Visits VALUES ('LAB', '0007')")
    assert _job(client, base, source=str(source))["status"] == "complete"
    [receipt] = _receipts(client, base)
    # A pre-existing successful specialized receipt, with a scope note that
    # correctly states that its mapping need not represent all raw tables.
    [report] = (tmp_path / "cases").glob("*/collections/*/collection.json")
    payload = json.loads(report.read_text())
    [entry] = payload["files"]
    entry.update(tools=["SQLECmd"], reader_scope="mapped-sqlite", reason="Mapped records only")
    entry["runs"][0].update(
        tool="SQLECmd", reader_scope="mapped-sqlite", reason="Mapped records only"
    )
    report.write_text(json.dumps(payload), encoding="utf-8")
    review = client.get(base + "/unread").raise_for_status().json()
    assert any(
        item["path"] == str(source) and item["status"] == "generic" for item in review["files"]
    )
    result = (
        client.post(
            base + f"/collections/{receipt['name']}/retry",
            json={"path": str(source), "reader": "sqlite"},
        )
        .raise_for_status()
        .json()
    )
    assert result["status"] == "complete" and result["analyses_added"] == 1
    review = client.get(base + "/unread").raise_for_status().json()
    assert not any(item["path"] == str(source) for item in review["files"])
    [entry] = _receipts(client, base)[0]["files"]
    assert entry["runs"][0]["reason"] == "Mapped records only"
    assert "raw SQLite" in entry["reason"]


def test_empty_initial_worksheet_still_exposes_other_sheets(intake, tmp_path):
    import openpyxl

    client, base = intake
    path = tmp_path / "sheets.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active.title = "Empty"
    sheet = workbook.create_sheet("Observations")
    sheet.append(["Host", "Count"])
    sheet.append(["LAB", "0004"])
    workbook.save(path)
    preview = client.post(base + "/preview", json={"source": str(path)})
    assert preview.status_code == 200, preview.text
    empty = preview.json()
    assert empty["sheets"] == ["Empty", "Observations"] and empty["sheet"] == "Empty"
    assert empty["importable"] is False and not empty["columns"]
    ready = (
        client.post(base + "/preview", json={"source": str(path), "sheet": "Observations"})
        .raise_for_status()
        .json()
    )
    assert ready["importable"] is True
    assert [column["name"] for column in ready["columns"]] == ["Host", "Count"]
    assert ready["rows"] == [["LAB", "0004"]]
    result = _job(client, base, source=str(path), sheet="Observations")
    assert result["status"] == "complete", result
    [analysis] = _analyses(client, base)
    assert _values(client, base, analysis["index"], "Host", "Count") == [("LAB", "0004")]


@pytest.mark.parametrize("dimension", ["A1:A1", "A1:ABC150"])
def test_workbook_preview_uses_actual_sheet_width(intake, tmp_path, dimension):
    import re

    import openpyxl

    client, base = intake
    original = tmp_path / "original.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active.append(["Host", "Count"])
    workbook.active.append(["LAB", "0011"])
    workbook.save(original)
    path = tmp_path / "export.xlsx"
    # Ordinary stale sheet metadata from exporters: the actual cells stay unchanged.
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(path, "w") as target:
        for member in source.infolist():
            data = source.read(member)
            if member.filename == "xl/worksheets/sheet1.xml":
                data = re.sub(
                    rb'<dimension ref="[^"]+"', f'<dimension ref="{dimension}"'.encode(), data
                )
            target.writestr(member, data)
    preview = client.post(base + "/preview", json={"source": str(path)})
    assert preview.status_code == 200, preview.text
    assert [column["name"] for column in preview.json()["columns"]] == ["Host", "Count"]
    assert preview.json()["rows"] == [["LAB", "0011"]]


def test_preview_keeps_explicit_empty_records_but_not_blank_physical_lines(intake, tmp_path):
    client, base = intake
    path = tmp_path / "records.csv"
    path.write_bytes(b"\xef\xbb\xbf\nName,Count\nalpha,01\n\n,\nbeta,02\n")
    preview = client.post(base + "/preview", json={"source": str(path)}).raise_for_status().json()
    assert [column["name"] for column in preview["columns"]] == ["Name", "Count"]
    assert preview["rows"] == [["alpha", "01"], ["", ""], ["beta", "02"]]


def test_repeated_upload_keeps_name_that_identifies_a_native_artifact(intake, tmp_path):
    client, base = intake
    # Two ordinary SQLite files use a native artifact's well-known basename.
    # The preview should retain the routing identity, without invoking the parser.
    payloads = []
    for i in range(2):
        path = tmp_path / f"db{i}"
        with sqlite3.connect(path) as connection:
            connection.execute("create table observations (label text)")
            connection.execute("insert into observations values (?)", (f"record {i}",))
        payloads.append(path.read_bytes())
    stored = []
    for payload in payloads:
        answer = (
            client.post(base + "/preview-upload", files={"file": ("ActivitiesCache.db", payload)})
            .raise_for_status()
            .json()
        )
        path = Path(answer["path"])
        assert answer["readers"] == ["WxTCmd"]
        assert path.name == "ActivitiesCache.db"
        stored.append(path)
    assert stored[0] != stored[1]
    assert [path.read_bytes() for path in stored] == payloads


def test_uploaded_selection_preserves_repeated_basenames_in_distinct_groups(intake):
    client, base = intake
    paths = []
    for host, count in (("north", "01"), ("south", "02")):
        response = client.post(
            base + "/upload-folder",
            data={"relative": f"{host}/events.csv", "batch": "new"},
            files={"file": ("events.csv", f"Host,Count\n{host},{count}\n".encode())},
        ).raise_for_status()
        paths.append(response.json()["path"])
    result = _job(client, base, sources=paths, organization="combined")
    assert result["status"] == "complete", result
    [analysis] = _analyses(client, base)
    assert sorted(_values(client, base, analysis["index"], "Host", "Count")) == [
        ("north", "01"),
        ("south", "02"),
    ]
    [receipt] = _receipts(client, base)
    staged = [Path(file["path"]) for file in receipt["files"]]
    assert {path.name for path in staged} == {"events.csv"}
    assert len({path.parent for path in staged}) == 2
    assert sorted(path.read_bytes() for path in staged) == sorted(
        Path(path).read_bytes() for path in paths
    )


def test_uploaded_file_selection_preserves_relative_folders_without_basename_collisions(intake):
    client, base = intake
    paths = []
    for relative, data in (
        ("north/observations.csv", b"Host,Count\nnorth,01\n"),
        ("south/context.tsv", b"Host\tCount\nsouth\t02\n"),
    ):
        response = client.post(
            base + "/upload-folder",
            data={"relative": relative, "batch": "new"},
            files={"file": (Path(relative).name, data)},
        ).raise_for_status()
        paths.append(Path(response.json()["path"]))
    assert (
        _job(client, base, sources=[str(path) for path in paths], organization="combined")["status"]
        == "complete"
    )
    [receipt] = _receipts(client, base)
    assert {Path(file["path"]).parent.name for file in receipt["files"]} == {"north", "south"}
    assert {Path(file["path"]).name: file["sha256"] for file in receipt["files"]} == {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths
    }


def test_cancelled_disk_job_retains_already_parsed_records_without_success_status(
    intake, tmp_path, monkeypatch
):
    from fireblade.core.disk import DiskCollection

    client, base = intake
    volume = tmp_path / "disposable-volume"
    logs = volume / "var" / "log"
    logs.mkdir(parents=True)
    originals = {
        logs / "auth.log": b"2026-12-01T08:00:00Z lab sshd[4]: Session opened for analyst\n",
        logs / "syslog": b"2026-12-01T08:01:00Z lab systemd[1]: Service ready\n",
    }
    for path, data in originals.items():
        path.write_bytes(data)
    entered, release = threading.Event(), threading.Event()
    read = DiskCollection._read_entry

    def pause_after_first_read(collection, source, entry):
        documents = read(collection, source, entry)
        if not entered.is_set():
            entered.set()
            assert release.wait(15)
        return documents

    monkeypatch.setattr(DiskCollection, "_read_entry", pause_after_first_read)
    response = (
        client.post(
            base + "/disk-jobs",
            json={"source": str(volume), "kind": "mounted", "parsing_threads": 1},
        )
        .raise_for_status()
        .json()
    )
    job_path = f"/api/import-jobs/{response['job']}"
    try:
        assert entered.wait(15), "the real reader did not reach the checkpoint"
        cancelled = client.post(job_path + "/cancel").raise_for_status().json()
        assert cancelled["cancelled"]
    finally:
        release.set()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        state = client.get(job_path).raise_for_status().json()
        if state["status"] not in ("running", "cancelling"):
            break
        time.sleep(0.05)
    assert state["status"] == "cancelled", state
    assert state["result"]["analyses_added"] == 1
    assert len(_analyses(client, base)) == 1
    assert all(path.read_bytes() == data for path, data in originals.items())


def test_nested_log_records_use_original_archive_member_identity(intake, tmp_path):
    client, base = intake
    archive = tmp_path / "capture.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr(
            "var/log/auth.log",
            "2026-12-01T09:00:00Z lab sshd[7]: Session opened for user analyst\n",
        )
    state = _job(client, base, source=str(archive), organization="files")
    assert state["status"] == "complete", state
    [analysis] = _analyses(client, base)
    [record] = _values(client, base, analysis["index"], "Source")
    assert record == ("capture.zip!/var/log/auth.log",)


def test_disk_collection_receipts_are_distinct_and_travel_with_portable_case(intake, tmp_path):
    client, base = intake
    expected = set()
    for ordinal in (1, 2):
        volume = tmp_path / f"volume-{ordinal}"
        source = volume / "var" / "log" / "auth.log"
        source.parent.mkdir(parents=True)
        payload = f"2026-12-01T09:00:0{ordinal}Z lab systemd[1]: fixture {ordinal}\n".encode()
        source.write_bytes(payload)
        expected.add(hashlib.sha256(payload).hexdigest())
        started = (
            client.post(base + "/disk-jobs", json={"source": str(volume), "kind": "mounted"})
            .raise_for_status()
            .json()
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = client.get(f"/api/import-jobs/{started['job']}").raise_for_status().json()
            if state["status"] not in ("running", "cancelling"):
                break
            time.sleep(0.05)
        assert state["status"] == "complete", state
        assert source.read_bytes() == payload
    receipts = _receipts(client, base)
    assert len(receipts) == 2
    keys = {receipt["name"] for receipt in receipts}
    assert len(keys) == 2
    assert {file["sha256"] for receipt in receipts for file in receipt["files"]} == expected
    inventory = client.get(base + "/collection-files").raise_for_status().json()
    assert inventory["count"] == 2
    assert {file["collection"] for file in inventory["files"]} == keys
    detail = client.get(base).raise_for_status().json()
    assert detail["collection_count"] == 2
    assert {analysis["collection"]["key"] for analysis in detail["analyses"]} == keys

    client.post(base + "/package", json={"include_sources": True}).raise_for_status()
    archive = client.get(base + "/package/download").raise_for_status().content
    copied = (
        client.post("/api/cases/import-package", files={"file": ("copy.fireblade", archive)})
        .raise_for_status()
        .json()
    )
    copied_base = f"/api/cases/{copied['id']}"
    copied_receipts = _receipts(client, copied_base)
    assert len(copied_receipts) == 2
    assert {file["sha256"] for receipt in copied_receipts for file in receipt["files"]} == expected
    assert len(_analyses(client, copied_base)) == 2


def test_legacy_unregistered_disk_receipt_is_included_in_portable_case(intake, tmp_path):
    client, base = intake
    source = tmp_path / "volume" / "var" / "log" / "auth.log"
    source.parent.mkdir(parents=True)
    content = b"2026-12-01T09:00:00Z lab systemd[1]: independent receipt\n"
    source.write_bytes(content)
    started = (
        client.post(base + "/disk-jobs", json={"source": str(source.parents[2]), "kind": "mounted"})
        .raise_for_status()
        .json()
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = client.get(f"/api/import-jobs/{started['job']}").raise_for_status().json()
        if state["status"] not in ("running", "cancelling"):
            break
        time.sleep(0.05)
    assert state["status"] == "complete", state
    # 0.16.4 published the analysis but did not register the disk collection.
    [manifest] = (tmp_path / "cases").glob("*/case.json")
    data = json.loads(manifest.read_text())
    assert len(data["collections"]) == 1
    data["collections"] = []
    data["active_collection"] = None
    manifest.write_text(json.dumps(data), encoding="utf-8")
    [receipt] = _receipts(client, base)
    assert receipt["files"][0]["sha256"] == hashlib.sha256(content).hexdigest()
    client.post(base + "/package", json={"include_sources": True}).raise_for_status()
    archive = client.get(base + "/package/download").raise_for_status().content
    copied = (
        client.post("/api/cases/import-package", files={"file": ("legacy.fireblade", archive)})
        .raise_for_status()
        .json()
    )
    copied_base = "/api/cases/" + copied["id"]
    [copied_receipt] = _receipts(client, copied_base)
    assert copied_receipt["files"][0]["sha256"] == hashlib.sha256(content).hexdigest()
    assert len(_analyses(client, copied_base)) == 1
    assert source.read_bytes() == content


def test_report_only_import_receipt_can_travel_and_be_read_again(intake, tmp_path):
    client, base = intake
    # Ordinary interrupted tabular export, retained for an explicit text read.
    content = b"ID,Value\n001\n002\n"
    upload = (
        client.post(
            base + "/upload-folder",
            data={"relative": "export/partial.csv", "batch": "new"},
            files={"file": ("partial.csv", content)},
        )
        .raise_for_status()
        .json()
    )
    state = _job(client, base, source=upload["path"])
    assert state["result"]["analyses"] == 0 and not _analyses(client, base)
    [receipt] = _receipts(client, base)
    assert receipt["files"][0]["sha256"] == hashlib.sha256(content).hexdigest()
    assert client.get(base).raise_for_status().json()["collection_count"] == 1
    [manifest] = (tmp_path / "cases").glob("*/case.json")
    original_manifest = json.loads(manifest.read_text())
    assert len(original_manifest["collections"]) == 1
    # The same receipt from an older release was not registered in case.json.
    original_manifest.update(collections=[], active_collection=None)
    manifest.write_text(json.dumps(original_manifest), encoding="utf-8")
    client.post(base + "/package", json={"include_sources": True}).raise_for_status()
    archive = client.get(base + "/package/download").raise_for_status().content
    copied = (
        client.post("/api/cases/import-package", files={"file": ("partial.fireblade", archive)})
        .raise_for_status()
        .json()
    )
    copied_base = f"/api/cases/{copied['id']}"
    [restored] = _receipts(client, copied_base)
    [file] = restored["files"]
    path = Path(file["path"])
    assert path.is_relative_to(tmp_path / "cases" / copied["id"])
    assert path.read_bytes() == content
    result = (
        client.post(
            copied_base + f"/collections/{restored['name']}/retry",
            json={"path": str(path), "reader": "text"},
        )
        .raise_for_status()
        .json()
    )
    assert result["analyses_added"] == 1
    assert (
        _receipts(client, copied_base)[0]["files"][0]["sha256"]
        == hashlib.sha256(content).hexdigest()
    )


def test_host_finds_desktop_case_readers_in_their_original_work_directories(intake, tmp_path):
    from fireblade.core.collection import Collection, ToolPack
    from fireblade.core.disk import DiskCollection
    from fireblade.core.investigations import InvestigationLibrary
    from fireblade.core.sessions import read_session
    from fireblade.core.settings import Settings

    client, base = intake
    library = InvestigationLibrary(tmp_path / "cases")
    identifier = base.rsplit("/", 1)[-1]
    folder = library.folder(identifier)
    pack = ToolPack(tmp_path / "readers")
    settings = Settings(threads=1, memory_mb=256)
    csv = tmp_path / "records.csv"
    csv.write_text("Host,Count\nLAB,0008\n", encoding="utf-8")
    ordinary = Collection(csv, folder / "Collectes" / "legacy-01", pack, settings=settings)
    ordinary.parse()
    volume = tmp_path / "volume"
    log = volume / "var" / "log" / "auth.log"
    log.parent.mkdir(parents=True)
    log.write_text("2026-12-01T09:00:00Z lab systemd[1]: desktop fixture\n", encoding="utf-8")
    disk = DiskCollection(
        volume, folder / "Disques" / "legacy-02", pack, settings=settings, source_kind="mounted"
    )
    disk.parse()
    directories = [ordinary.output, disk.output]
    documents = []
    for directory in directories:
        snapshots, _ = read_session(directory / "collection.fireblade-session")
        documents.extend(snapshots)
    data = library.read(identifier)
    library.save(
        identifier,
        documents,
        0,
        [{"path": str(path), "name": path.name} for path in directories],
        str(directories[0]),
        data["revision"],
    )
    receipts = _receipts(client, base)
    assert {receipt["name"] for receipt in receipts} == {
        "desktop-collection-legacy-01",
        "desktop-disk-legacy-02",
    }
    assert {file["sha256"] for receipt in receipts for file in receipt["files"]} == {
        hashlib.sha256(path.read_bytes()).hexdigest() for path in (csv, log)
    }
    detail = client.get(base).raise_for_status().json()
    assert {item["collection"]["key"] for item in detail["analyses"]} == {
        receipt["name"] for receipt in receipts
    }
    result = (
        client.post(
            base + "/collections/desktop-collection-legacy-01/retry",
            json={"path": str(csv), "reader": "text"},
        )
        .raise_for_status()
        .json()
    )
    assert result["analyses_added"] == 1 and len(_analyses(client, base)) == 3


def _import_disk_image(client, base, source):
    started = (
        client.post(base + "/disk-jobs", json={"source": str(source), "kind": "image"})
        .raise_for_status()
        .json()
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = client.get(f"/api/import-jobs/{started['job']}").raise_for_status().json()
        if state["status"] not in ("running", "cancelling"):
            assert state["status"] == "complete", state
            return state["result"]
        time.sleep(0.05)
    pytest.fail("Disk import did not reach a terminal state")


@pytest.mark.parametrize("first", [0, 1])
def test_numbered_raw_image_import_estimate_registration_and_navigation(intake, tmp_path, first):
    from tests.core.test_disk import LOG, fat_image

    client, base = intake
    raw = fat_image(tmp_path / "original.img").read_bytes()
    segments = []
    for index, part in enumerate(range(0, len(raw), 491520), first):
        path = tmp_path / f"acquired.{index:03d}"
        path.write_bytes(raw[part : part + 491520])
        segments.append(path)
    before = [hashlib.sha256(path.read_bytes()).hexdigest() for path in segments]
    estimate = (
        client.post(base + "/import-space", json={"kind": "image", "source": str(segments[0])})
        .raise_for_status()
        .json()
    )
    assert (estimate["size"], estimate["basis"]) == (len(raw), "image-segments")
    result = _import_disk_image(client, base, segments[0])
    assert result["analyses_added"] == 1
    [image] = client.get(base + "/disk-images").raise_for_status().json()["images"]
    assert image == result["image"]
    assert image["source"] == str(segments[0])
    evidence = (
        client.get(
            base + f"/disk-images/{image['id']}/preview",
            params={"partition": 1, "path": "/VAR/LOG/AUTH.LOG"},
        )
        .raise_for_status()
        .json()
    )
    assert evidence["content"].encode() == LOG
    assert [hashlib.sha256(path.read_bytes()).hexdigest() for path in segments] == before


@pytest.mark.parametrize(
    ("format_name", "extension"),
    [("vpc", "vhd"), ("vhdx", "vhdx"), ("vdi", "vdi"), ("qcow2", "qcow2"), ("vmdk", "vmdk")],
)
def test_standalone_virtual_disk_host_uses_logical_capacity_and_registers(
    intake, tmp_path, format_name, extension
):
    from tests.core.test_disk import LOG, fat_image
    from tests.core.test_import_audit_disk_native import native

    client, base = intake
    raw = fat_image(tmp_path / "original.img")
    image_path = tmp_path / f"virtual.{extension}"
    native("qemu-img", "convert", "-f", "raw", "-O", format_name, raw, image_path)
    # The independent virtual disk tool supplies the exact logical byte count.
    oracle = json.loads(native("qemu-img", "info", "--output=json", image_path))
    before = hashlib.sha256(image_path.read_bytes()).hexdigest()
    estimate = (
        client.post(base + "/import-space", json={"kind": "image", "source": str(image_path)})
        .raise_for_status()
        .json()
    )
    assert (estimate["size"], estimate["basis"]) == (oracle["virtual-size"], "image-logical")
    result = _import_disk_image(client, base, image_path)
    assert result["analyses_added"] == 1
    [image] = client.get(base + "/disk-images").raise_for_status().json()["images"]
    assert image == result["image"]
    preview = (
        client.get(
            base + f"/disk-images/{image['id']}/preview",
            params={"partition": 1, "path": "/VAR/LOG/AUTH.LOG"},
        )
        .raise_for_status()
        .json()
    )
    assert preview["content"].encode() == LOG
    assert hashlib.sha256(image_path.read_bytes()).hexdigest() == before


def test_old_partition_order_never_reinterprets_a_recorded_image_identity(intake, tmp_path):
    from fireblade.core import case_workspace as ws
    from tests.core.test_bitlocker import encrypted_image
    from tests.core.test_disk import LOG, fat_image, two_partition_image

    client, base = intake
    clear_log = LOG.replace(b"alice", b"carol")
    clear = fat_image(tmp_path / "clear.img").read_bytes().replace(LOG, clear_log)
    encrypted = encrypted_image(tmp_path / "locked.img").read_bytes()
    source = two_partition_image(tmp_path / "mixed.raw", (encrypted, clear))
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    old = client.post(base + "/disk-images", json={"source": str(source)}).raise_for_status().json()
    assert old["partitions"][0]["locked"] and old["partitions"][1]["type"] == "fat"
    # A 0.16.4 receipt listed unencrypted volumes first. Retain this historical
    # index mapping rather than silently changing the meaning of captured files.
    [folder] = (tmp_path / "cases").glob("*/case.json")

    def old_layout(data):
        [image] = data["disk_images"]
        image.pop("partition_schema", None)
        image["partitions"] = [
            {**old["partitions"][1], "index": 1},
            {**old["partitions"][0], "index": 2},
        ]

    ws.mutate(folder.parent, old_layout)
    old_receipt = ws.load(folder.parent)["disk_images"][0]
    refused = client.get(
        base + f"/disk-images/{old['id']}/preview",
        params={"partition": 2, "path": "/VAR/LOG/AUTH.LOG"},
    )
    assert refused.status_code == 400 and "register" in refused.json()["detail"].lower()
    new = client.post(base + "/disk-images", json={"source": str(source)}).raise_for_status().json()
    assert new["id"] != old["id"]
    assert old_receipt in ws.load(folder.parent)["disk_images"]
    preview = (
        client.get(
            base + f"/disk-images/{new['id']}/preview",
            params={"partition": 2, "path": "/VAR/LOG/AUTH.LOG"},
        )
        .raise_for_status()
        .json()
    )
    assert preview["content"].encode() == clear_log
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
