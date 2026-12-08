"""Generic readers: compare generated tables to literals, including evidence metadata."""

import csv
import hashlib
import os
import shutil
import sqlite3
import struct
from pathlib import Path

import lz4.block
import pytest

from fireblade.core import generic_files
from fireblade.core.engine import Case
from fireblade.core.settings import Settings


def read_csv(path):
    with Path(path).open(encoding="utf-8", newline="") as stream:
        return list(csv.reader(stream))


def parse_one(tmp_path, source, **options):
    output = tmp_path / "converted"
    output.mkdir()
    result = generic_files.parse(source, output, **options)
    [table] = result["outputs"]
    assert table["table"] == source.name
    rows = read_csv(table["csv"])
    assert table["rows"] == len(rows) - 1
    return result, rows


@pytest.mark.parametrize(
    "codec",
    ["utf-8-sig", "utf-16-le", "utf-16-be", "utf-32", "cp1252"],
)
def test_json_text_encoding_does_not_change_json_record_detection(tmp_path, codec):
    source = tmp_path / "metadata.json"
    text = '{"Name":"Renée","ID":"0001","Count":42,"Flag":true}'
    # No BOM in these two UTF-16 exports: their ordinary JSON structure still
    # identifies the alternating zero bytes as text.
    payload = text.encode(codec)
    source.write_bytes(payload)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "json"
    assert not result["warnings"]
    assert rows == [["Name", "ID", "Count", "Flag"], ["Renée", "0001", "42", "True"]]
    assert source.read_bytes() == payload


def test_utf8_json_detection_does_not_misclassify_a_cut_sample_character(tmp_path):
    source = tmp_path / "description.json"
    # The opening prefix has nine bytes, so a UTF-8 character spans byte 4096.
    value = "é" * 2048
    payload = ('{"data":"' + value + '"}').encode("utf-8")
    assert payload[4095:4097] == "é".encode()
    source.write_bytes(payload)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "json"
    assert rows == [["data"], [value]]
    assert not result["warnings"]
    assert source.read_bytes() == payload


def test_json_nested_fields_keep_orders_values_and_empty_structures(tmp_path):
    source = tmp_path / "observations.json"
    payload = (
        '[{"ID":"0001","a.b":"literal","a":{"b":"nested"},'
        '"items":[{"id":"x"},{"id":"y"}],"array":[1,"é",null],'
        '"details":{},"empty":[],"blank":null},'
        '{"ID":"0002","other":{"label":"second"},"details":{},"items":[]}]'
    ).encode()
    source.write_bytes(payload)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "json" and not result["warnings"]
    assert rows == [
        [
            "ID",
            r"a\.b",
            "a.b",
            "items[0].id",
            "items[1].id",
            "array",
            "details",
            "empty",
            "blank",
            "other.label",
            "items",
        ],
        ["0001", "literal", "nested", "x", "y", '[1, "é", null]', "{}", "[]", "", "", ""],
        ["0002", "", "", "", "", "", "{}", "", "", "second", "[]"],
    ]
    assert source.read_bytes() == payload


@pytest.mark.parametrize(
    "document,expected_rows",
    [
        ("{}", [["Value"], ["{}"]]),
        ("[{},{}]", [["Value"], ["{}"], ["{}"]]),
        ("[]", [["Value"]]),
        ('["one","two"]', [["Value"], ['["one", "two"]']]),
        ('"plain string"', [["Value"], ["plain string"]]),
        ("12.5", [["Value"], ["12.5"]]),
        ("false", [["Value"], ["False"]]),
        ("null", [["Value"], [""]]),
    ],
)
def test_top_level_json_values_have_a_named_column_and_real_records(
    tmp_path, document, expected_rows
):
    source = tmp_path / "values.json"
    source.write_text(document)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "json"
    assert rows == expected_rows
    assert not result["warnings"]
    # The converter's record count must match the actual DuckDB analysis,
    # including the explicit empty string corresponding to JSON null.
    case = Case(tmp_path / "analysis.timeline", settings=Settings(memory_mb=256, threads=1))
    try:
        info = case.import_csv(result["outputs"][0]["csv"], delimiter=",")
        assert info["headers"] == ["Value"]
        assert info["rows"] == len(expected_rows) - 1
        assert case.db.execute("SELECT c0 FROM events ORDER BY __row_id").fetchall() == [
            (row[0] or None,) for row in expected_rows[1:]
        ]
    finally:
        case.close()
    assert source.read_text() == document


@pytest.mark.parametrize("codec", ["utf-8", "utf-16", "utf-32"])
def test_json_lines_with_scalar_then_object_preserves_every_document(tmp_path, codec):
    source = tmp_path / "records.jsonl"
    payload = '42\n\nfalse\n"alpha"\n{"Name":"Renée","ID":"0002"}\n'.encode(codec)
    source.write_bytes(payload)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "json"
    assert rows == [
        ["Value", "Name", "ID"],
        ["42", "", ""],
        ["False", "", ""],
        ["alpha", "", ""],
        ["", "Renée", "0002"],
    ]
    assert source.read_bytes() == payload


def test_json_lines_union_without_discarding_earlier_fields(tmp_path):
    source = tmp_path / "records.jsonl"
    source.write_bytes(
        b'{"id":"0001","meta":{"label":"first"}}\r\n\r\n'
        b'{"id":"0002","value":false,"meta":{"label":"second"}}'
    )
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "json" and not result["warnings"]
    assert rows == [
        ["id", "meta.label", "value"],
        ["0001", "first", ""],
        ["0002", "second", "False"],
    ]


def test_malformed_json_is_not_a_successful_partial_table(tmp_path):
    source = tmp_path / "unfinished.json"
    payload = b'{"id":"0001"\n'
    source.write_bytes(payload)
    output = tmp_path / "out"
    output.mkdir()
    with pytest.raises(ValueError):
        generic_files.parse(source, output)
    assert not list(output.iterdir())
    assert source.read_bytes() == payload


def test_firefox_compressed_json_round_trip_with_real_lz4(tmp_path):
    source = tmp_path / "recovery.jsonlz4"
    raw = '[{"tab":{"title":"Été","url":"https://example.test/"}},{"tab":{"title":"Second"},"closed":true}]'.encode()
    payload = b"mozLz40\0" + lz4.block.compress(raw, store_size=True)
    source.write_bytes(payload)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "mozlz4"
    assert rows == [
        ["tab.title", "tab.url", "closed"],
        ["Été", "https://example.test/", ""],
        ["Second", "", "True"],
    ]
    assert not result["warnings"]
    assert source.read_bytes() == payload


@pytest.mark.parametrize(
    "codec", ["utf-8", "utf-8-sig", "utf-16", "utf-32", "cp1252", "utf-16-le", "utf-16-be"]
)
def test_xml_is_kept_as_text_without_inventing_structure(tmp_path, codec):
    source = tmp_path / "settings.xml"
    # Generic XML is deliberately a text reader, not an XML database parser.
    lines = ["<settings>", '  <item label="Renée">A &amp; B</item>', "", "</settings>"]
    payload = ("\r\n".join(lines) + "\r\n").encode(codec)
    source.write_bytes(payload)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "text"
    assert rows == [["Line", "Text"], ["1", lines[0]], ["2", lines[1]], ["3", ""], ["4", lines[3]]]
    assert source.read_bytes() == payload


def test_generic_html_preserves_the_original_marked_up_lines(tmp_path):
    source = tmp_path / "saved.html"
    payload = b"<html>\n<p>Text &amp; content</p>\n</html>"
    source.write_bytes(payload)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "text"
    assert rows == [
        ["Line", "Text"],
        ["1", "<html>"],
        ["2", "<p>Text &amp; content</p>"],
        ["3", "</html>"],
    ]
    assert source.read_bytes() == payload


def test_mz_prefix_of_an_ordinary_note_is_not_a_pe_executable(tmp_path):
    source = tmp_path / "stations.txt"
    payload = b"MZ-01 platform\nMZ-02 storage\n"
    source.write_bytes(payload)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "text"
    # Structured plain text always retains the physical source and line numbers.
    assert rows == [
        ["Source", "Line", "Timestamp", "Text", "Link"],
        [str(source), "1", "", "MZ-01 platform", ""],
        [str(source), "2", "", "MZ-02 storage", ""],
    ]
    assert source.read_bytes() == payload


def test_binary_control_bytes_without_nul_do_not_become_text(tmp_path):
    source = tmp_path / "opaque.blob"
    # Inert non-executable binary bytes, no embedded NUL or text encoding marker.
    payload = bytes([1, 2, 3, 4, 5, 6, 7, 8, 16, 17, 18, 19, 20, 21])
    source.write_bytes(payload)
    os.utime(source, (1700000000, 1700000000))
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "binary"
    assert rows[0] == [
        "Path",
        "Name",
        "Extension",
        "Size",
        "Modified (UTC)",
        "SHA-256",
        "Type",
        "Machine",
        "Compiled (UTC)",
        "Subsystem",
        "Sections",
        "Signed",
        "Note",
    ]
    assert rows[1] == [
        str(source),
        "opaque.blob",
        ".blob",
        "14",
        "2023-11-14T22:13:20+00:00",
        hashlib.sha256(payload).hexdigest(),
        "binary",
        "",
        "",
        "",
        "",
        "",
        "",
    ]
    assert source.read_bytes() == payload


@pytest.mark.parametrize(
    "machine,magic,optional_len,label,subsystem,subsystem_label",
    [
        (0x14C, 0x10B, 224, "x86", 2, "Windows GUI"),
        (0xAA64, 0x20B, 240, "ARM64", 3, "Windows console"),
    ],
)
def test_inert_pe_header_inventory_reads_exact_metadata(
    tmp_path, machine, magic, optional_len, label, subsystem, subsystem_label
):
    source = tmp_path / "header-only.bin"
    # A header-only metadata sample; no executable section or code payload.
    data = bytearray(512)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HHI", data, 0x84, machine, 0, 1700000000)
    struct.pack_into("<H", data, 0x94, optional_len)
    struct.pack_into("<H", data, 0x98, magic)
    struct.pack_into("<H", data, 0x98 + 68, subsystem)
    directories = 96 if magic == 0x10B else 112
    struct.pack_into("<I", data, 0x98 + directories - 4, 16)
    payload = bytes(data)
    source.write_bytes(payload)
    os.utime(source, (1700000000, 1700000000))
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "pe"
    assert dict(zip(rows[0], rows[1])) == {
        "Path": str(source),
        "Name": "header-only.bin",
        "Extension": ".bin",
        "Size": "512",
        "Modified (UTC)": "2023-11-14T22:13:20+00:00",
        "SHA-256": hashlib.sha256(payload).hexdigest(),
        "Type": "PE executable or library",
        "Machine": label,
        "Compiled (UTC)": "2023-11-14T22:13:20+00:00",
        "Subsystem": subsystem_label,
        "Sections": "0",
        "Signed": "no",
        "Note": "",
    }
    assert source.read_bytes() == payload


def test_disappeared_binary_is_reported_not_filled_with_false_hash(tmp_path):
    source = tmp_path / "missing.bin"
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "binary"
    row = dict(zip(rows[0], rows[1]))
    assert row["Path"] == str(source) and row["Name"] == "missing.bin"
    assert not row["SHA-256"] and not row["Size"]
    assert "unreadable" in row["Note"]
    assert result["warnings"] == [row["Note"]]


def test_sqlite_table_identity_and_typed_cells_are_lossless(tmp_path):
    source = tmp_path / "application.db"
    with sqlite3.connect(source) as db:
        db.executescript(
            'CREATE TABLE "Clients été" (Id TEXT, Label TEXT, Number INTEGER, Ratio REAL, Data BLOB, Extra TEXT);'
            'CREATE TABLE "Notes" (Remark TEXT);'
            'CREATE TABLE "Empty" (Marker TEXT);'
            'CREATE VIEW "Display" AS SELECT Id FROM "Clients été";'
        )
        db.executemany(
            'INSERT INTO "Clients été" VALUES (?,?,?,?,?,?)',
            [
                ("00001", 'Renée "first"\r\nline', 9007199254740993, 1.25, b"\0\xff\x01", None),
                ("00002", "", -2, -2.5, b"", "end"),
            ],
        )
        db.execute('INSERT INTO "Notes" VALUES (?)', ("independent table",))
    original = source.read_bytes()
    output = tmp_path / "out"
    output.mkdir()
    result = generic_files.parse(source, output)
    assert result["kind"] == "sqlite" and not result["warnings"]
    tables = {table["table"]: table for table in result["outputs"]}
    # Empty tables produce no analysis records; views are not tables. A header-only
    # CSV exists for the empty table, but the collection intentionally consumes only outputs.
    assert set(tables) == {"Clients été", "Notes"}
    assert tables["Clients été"]["rows"] == 2 and tables["Notes"]["rows"] == 1
    assert read_csv(tables["Clients été"]["csv"]) == [
        ["Id", "Label", "Number", "Ratio", "Data", "Extra"],
        ["00001", 'Renée "first"\r\nline', "9007199254740993", "1.25", "hex:00ff01", ""],
        ["00002", "", "-2", "-2.5", "hex:", "end"],
    ]
    assert read_csv(tables["Notes"]["csv"]) == [["Remark"], ["independent table"]]
    assert read_csv(output / "001-Empty.csv") == [["Marker"]]
    assert source.read_bytes() == original
    assert not source.with_name(source.name + "-wal").exists()


def test_generic_sqlite_reads_committed_case_variant_wal_but_not_uncommitted_row(tmp_path):
    live = tmp_path / "live.sqlite"
    source = tmp_path / "collected.sqlite"
    wal = tmp_path / "COLLECTED.SQLITE-WAL"
    with sqlite3.connect(live) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        db.execute("CREATE TABLE records (Id TEXT, Label TEXT)")
        db.execute("INSERT INTO records VALUES ('0001', 'checkpointed')")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("INSERT INTO records VALUES ('0002', 'committed in WAL')")
        db.commit()
        db.execute("INSERT INTO records VALUES ('0003', 'not committed')")
        shutil.copyfile(live, source)
        shutil.copyfile(live.with_name(live.name + "-wal"), wal)
        db.rollback()
    before = {path: path.read_bytes() for path in (source, wal)}
    output = tmp_path / "out"
    output.mkdir()
    result = generic_files.parse(source, output)
    assert not result["warnings"]
    [table] = result["outputs"]
    assert table["table"] == "records" and table["rows"] == 2
    assert read_csv(table["csv"]) == [
        ["Id", "Label"],
        ["0001", "checkpointed"],
        ["0002", "committed in WAL"],
    ]
    assert all(path.read_bytes() == payload for path, payload in before.items())
    assert not source.with_name(source.name + "-shm").exists()
    assert not list(output.glob("sqlite-work-*"))


def test_truncated_sqlite_transfer_is_reported_without_a_false_output(tmp_path):
    original = tmp_path / "whole.sqlite"
    with sqlite3.connect(original) as db:
        db.execute("CREATE TABLE records (Id TEXT)")
        db.execute("INSERT INTO records VALUES ('0001')")
    source = tmp_path / "incomplete.sqlite"
    payload = original.read_bytes()[:128]
    source.write_bytes(payload)
    output = tmp_path / "out"
    output.mkdir()
    with pytest.raises(sqlite3.Error):
        generic_files.parse(source, output)
    assert not list(output.iterdir())
    assert source.read_bytes() == payload


def test_json_preserves_decimal_precision_exponents_and_numeric_array_types(tmp_path):
    source = tmp_path / "measurements.json"
    # Values from decimal measurement exports must not pass through binary floats.
    payload = (
        b'{"precision":0.1234567890123456789012345,"scientific":1e+400,'
        b'"negativeZero":-0,"values":[0.1000000000000000001,1.2e-30,'
        b'{"amount":1234567890.123456789},"0.010",true,null]}'
    )
    source.write_bytes(payload)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "json" and not result["warnings"]
    assert rows == [
        ["precision", "scientific", "negativeZero", "values"],
        [
            "0.1234567890123456789012345",
            "1e+400",
            "-0",
            '[0.1000000000000000001, 1.2e-30, {"amount": 1234567890.123456789}, "0.010", true, null]',
        ],
    ]
    assert source.read_bytes() == payload


def test_jsonl_splits_only_physical_line_endings_not_unicode_inside_strings(tmp_path):
    source = tmp_path / "messages.jsonl"
    payload = (
        '{"id":"01","message":"first\u2028second\u0085third"}\r\n'
        '{"id":"02","message":"other\u2029paragraph"}\r\n'
    ).encode()
    source.write_bytes(payload)
    result, rows = parse_one(tmp_path, source)
    assert result["kind"] == "json" and not result["warnings"]
    assert rows == [
        ["id", "message"],
        ["01", "first\u2028second\u0085third"],
        ["02", "other\u2029paragraph"],
    ]
    assert source.read_bytes() == payload


def test_generic_sqlite_incomplete_wal_transfer_retains_committed_prefix_and_warns(tmp_path):
    live = tmp_path / "live.sqlite"
    source = tmp_path / "collected.sqlite"
    wal = tmp_path / "collected.sqlite-wal"
    with sqlite3.connect(live) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        db.execute("CREATE TABLE records (Id TEXT, Label TEXT)")
        db.execute("INSERT INTO records VALUES ('0001', 'checkpointed')")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("INSERT INTO records VALUES ('0002', 'first committed WAL frame')")
        db.commit()
        db.execute("INSERT INTO records VALUES ('0003', 'incompletely transferred frame')")
        db.commit()
        shutil.copyfile(live, source)
        wal_data = live.with_name(live.name + "-wal").read_bytes()
        # Model an interrupted ordinary copy of the last transaction's WAL bytes.
        wal.write_bytes(wal_data[:-17])
    before = {path: path.read_bytes() for path in (source, wal)}
    output = tmp_path / "out"
    output.mkdir()
    result = generic_files.parse(source, output)
    [table] = result["outputs"]
    assert read_csv(table["csv"]) == [
        ["Id", "Label"],
        ["0001", "checkpointed"],
        ["0002", "first committed WAL frame"],
    ]
    assert result["warnings"], "a truncated companion must not look like a complete read"
    assert any(
        "WAL" in warning and "incomplete" in warning.lower() for warning in result["warnings"]
    )
    assert all(path.read_bytes() == data for path, data in before.items())
    assert not list(output.glob("sqlite-work-*"))


def test_generic_sqlite_reports_uninterpreted_rollback_journal(tmp_path):
    live = tmp_path / "live.sqlite"
    source = tmp_path / "collected.sqlite"
    journal = tmp_path / "collected.sqlite-journal"
    with sqlite3.connect(live) as db:
        assert db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
        db.execute("CREATE TABLE records (Id TEXT)")
        db.execute("INSERT INTO records VALUES ('0001')")
        db.commit()
        db.execute("INSERT INTO records VALUES ('0002')")
        shutil.copyfile(live, source)
        shutil.copyfile(live.with_name(live.name + "-journal"), journal)
        db.rollback()
    before = {path: path.read_bytes() for path in (source, journal)}
    output = tmp_path / "out"
    output.mkdir()
    result = generic_files.parse(source, output)
    [table] = result["outputs"]
    assert read_csv(table["csv"]) == [["Id"], ["0001"]]
    assert any("rollback journal" in warning.lower() for warning in result["warnings"])
    assert all(path.read_bytes() == data for path, data in before.items())
