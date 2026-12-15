"""Regression checks for lossless, explicitly bounded offline readers."""

import csv
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook
from pdf_sample import build_pdf

from fireblade.core import catscale, generic_files, linux_logs, linux_slices, pdfreader
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.plugin_registry import approve, approved_for_analysis, reader_for_source
from fireblade.core.profiles import detect_profile, profile_transformations
from fireblade.core.spreadsheets import csv_from_sheet


def output_rows(result):
    with Path(result["outputs"][0]["csv"]).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def generic_rows(tmp_path, source, **options):
    output = tmp_path / "converted"
    output.mkdir()
    return output_rows(generic_files.parse(source, output, **options))


@pytest.mark.parametrize(
    "name,payload",
    [
        (
            "iis.log",
            b"#Software: IIS\n#Version: 1.0\n#Date: 2026-01-01\n"
            b"#Fields: date time c-ip cs-method cs-uri-stem sc-status\n"
            + b"2026-01-01 00:00:01 192.0.2.1 GET /index 200\n"
            * 10,
        ),
        (
            "journal.log",
            b"__CURSOR=one\n__REALTIME_TIMESTAMP=1700000000000000\nMESSAGE=first\n\n"
            b"__CURSOR=two\n__REALTIME_TIMESTAMP=1700000001000000\nMESSAGE=second\n\n",
        ),
    ],
)
def test_contextual_logs_are_not_split(tmp_path, monkeypatch, name, payload):
    source = tmp_path / name
    source.write_bytes(payload)
    monkeypatch.setattr(linux_slices, "MIN_SLICE_BYTES", 0)
    assert linux_slices.plan(source, 3) == []


def test_w3c_server_endpoint_and_agent_are_serialized(tmp_path):
    source = tmp_path / "iis.log"
    source.write_text(
        "#Software: IIS\n"
        "#Fields: date time s-ip s-port c-ip cs(User-Agent) cs-method cs-uri-stem sc-status\n"
        "2026-01-01 00:00:01 192.0.2.1 443 192.0.2.2 example-agent GET /index 200\n"
    )
    output = tmp_path / "converted"
    output.mkdir()
    rows = output_rows(linux_logs.parse(source, output))
    events = [row for row in rows if row["Lecture"] == "Structured"]
    assert len(events) == 1
    row = events[0]
    assert row["Adresse distante"] == "192.0.2.2"
    assert row.get("Adresse locale") == "192.0.2.1"
    assert row["Adresse destination"] == "192.0.2.1"
    assert row["Adresse source"] == "192.0.2.2"
    assert row["Port destination"] == "443"
    assert row.get("Agent") == "example-agent"


@pytest.mark.parametrize("dimension", ["A1:A1", "A1:ABC150"])
def test_xlsx_uses_actual_cells_not_stale_dimensions(tmp_path, dimension):
    original = tmp_path / "original.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(["Marker", "Other"])
    sheet.append(["one", "alpha"])
    sheet.append(["two", "beta"])
    book.save(original)
    book.close()
    source = tmp_path / "collected.xlsx"
    with zipfile.ZipFile(original) as zin, zipfile.ZipFile(source, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                assert b"A1:B3" in data
                data = data.replace(b"A1:B3", dimension.encode(), 1)
            zout.writestr(item, data)
    with csv_from_sheet(source, "Sheet", tmp_path, lambda: None) as converted:
        with converted.open(encoding="utf-8", newline="") as stream:
            assert list(csv.reader(stream)) == [
                ["Marker", "Other"],
                ["one", "alpha"],
                ["two", "beta"],
            ]


def test_sqlite_long_cells_preserve_all_bytes(tmp_path):
    source = tmp_path / "notes.sqlite"
    text = "a" * 34000 + "terminal marker"
    binary = b"x" * 300 + b"last bytes"
    with sqlite3.connect(source) as connection:
        connection.execute("create table notes (memo text, data blob)")
        connection.execute("insert into notes values (?, ?)", (text, binary))
    rows = generic_rows(tmp_path, source)
    assert rows == [{"memo": text, "data": "hex:" + binary.hex()}]


def test_generic_json_long_cells_are_complete(tmp_path):
    source = tmp_path / "notes.json"
    text = "a" * 34000 + "terminal marker"
    source.write_text(json.dumps({"memo": text, "notes": [text]}))
    rows = generic_rows(tmp_path, source)
    assert rows[0]["memo"] == text
    assert json.loads(rows[0]["notes"]) == [text]


def test_generic_text_long_lines_are_complete(tmp_path):
    source = tmp_path / "notes.md"
    value = "a" * 34000 + "terminal marker"
    source.write_text(value + "\n")
    assert generic_rows(tmp_path, source) == [
        {"Source": str(source), "Line": "1", "Timestamp": "", "Text": value, "Link": ""}
    ]


def test_json_path_syntax_does_not_overwrite_literal_names(tmp_path):
    source = tmp_path / "notes.json"
    source.write_text(
        json.dumps(
            {
                "a.b": "literal dot",
                "a": {"b": "nested dot"},
                "list[0].b": "literal brackets",
                "list": [{"b": "array member"}],
            }
        )
    )
    row = generic_rows(tmp_path, source)[0]
    assert sorted(row.values()) == ["array member", "literal brackets", "literal dot", "nested dot"]
    assert row["a.b"] == "nested dot" and row["list[0].b"] == "array member"


@pytest.mark.parametrize(
    "codec,bom",
    [
        ("utf-32-le", b"\xff\xfe\x00\x00"),
        ("utf-32-be", b"\x00\x00\xfe\xff"),
        ("utf-16-le", b"\xff\xfe"),
    ],
)
@pytest.mark.parametrize("suffix", [".md", ".json"])
def test_generic_wide_unicode_decodes_and_retains_structure(tmp_path, codec, bom, suffix):
    source = tmp_path / ("notes" + suffix)
    text = "Renée et André"
    content = json.dumps({"marker": text}, ensure_ascii=False) if suffix == ".json" else text + "\n"
    source.write_bytes(bom + content.encode(codec))
    rows = generic_rows(tmp_path, source)
    expected = (
        {"marker": text}
        if suffix == ".json"
        else {"Source": str(source), "Line": "1", "Timestamp": "", "Text": text, "Link": ""}
    )
    assert rows == [expected]


def test_generic_explicit_encoding_is_respected(tmp_path):
    source = tmp_path / "notes.md"
    source.write_bytes("Café".encode("iso-8859-15"))
    with pytest.raises(UnicodeDecodeError):
        generic_rows(tmp_path, source, encoding="utf-8")


def test_catscale_keeps_the_distinct_declared_host(tmp_path):
    folder = tmp_path / "catscale_out" / "Logs"
    folder.mkdir(parents=True)
    source = folder / "collector-20260101-1200-auth.log"
    source.write_text(
        "Jan  1 12:00:00 event-host service[7]: normal event\n"
        "Jan  1 12:00:01 collector service[8]: local event\n"
    )
    output = tmp_path / "converted"
    output.mkdir()
    rows = output_rows(catscale.parse(source, output))
    assert len(rows) == 2
    assert rows[0]["Hôte"] == "collector"
    assert rows[0].get("Hôte déclaré") == "event-host"
    assert rows[0]["Texte brut"] == "Jan  1 12:00:00 event-host service[7]: normal event"
    assert rows[1]["Hôte"] == "collector"


def test_capped_pdf_reports_partial_result(tmp_path):
    pytest.importorskip("pypdf")
    source = tmp_path / "bundle.pdf"
    source.write_bytes(build_pdf(["first page", "second page", "third page"], pages=3))
    rows, result = pdfreader.rows(source, limit_pages=1)
    assert [row[3] for row in rows] == ["first page"]
    assert result["pages"] == 3
    assert result.get("pages_read") == 1
    assert result["status"] == "partial"
    assert result["warnings"]


def test_pdf_partial_status_reaches_the_collection_receipt(tmp_path, monkeypatch):
    pytest.importorskip("pypdf")
    source = tmp_path / "bundle.pdf"
    source.write_bytes(build_pdf(["first page", "second page"], pages=2))
    collection = Collection(source, tmp_path / "work", ToolPack(tmp_path / "pack"))
    collection.parse()
    original = pdfreader.write_csv
    monkeypatch.setattr(
        pdfreader, "write_csv", lambda path, target: original(path, target, limit_pages=1)
    )
    entry = collection.analyse_single(source, reader="pdf")
    assert entry["runs"][-1]["status"] == "complete_with_warnings"
    assert entry["status"] == "attention"
    assert entry["reason"]
    assert len(collection.report["documents"]) == 1


def test_new_source_binding_replaces_previous_without_revoking_analysis(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "fireblade.core.plugin_registry.location", lambda: tmp_path / "registry.json"
    )
    first, second = tmp_path / "a.dll", tmp_path / "b.dll"
    # These inert bytes are registration identities; no plugin is loaded or executed.
    first.write_bytes(b"old identity")
    second.write_bytes(b"new identity")
    source = tmp_path / "data.csv"
    old_analysis = tmp_path / "old.timeline"
    first_hash = approve(first, analysis=old_analysis, source=source, reader="Old.Reader")
    approve(second, source=source, reader="New.Reader")
    assert reader_for_source(source) == (second, "New.Reader")
    assert approved_for_analysis(old_analysis, first_hash) == first


@pytest.mark.parametrize(
    "name,header,expected",
    [
        (
            "Wisp",
            [
                "AcquisitionHost",
                "mft entry",
                "mft seq",
                "parent mft",
                "seqnum",
                "type",
                "file mdate",
                "time-UTC",
                "file adate",
                "time-UTC_1",
                "mftdate",
                "time-UTC_2",
                "file cdate",
                "time-UTC_3",
                "dir/file",
                "size resv",
                "size used",
                "flags",
                "name",
                "slack comment",
            ],
            {
                "ModifiedTime": ["file mdate", "time-UTC"],
                "AccessedTime": ["file adate", "time-UTC_1"],
                "RecordChangedTime": ["mftdate", "time-UTC_2"],
                "CreatedTime": ["file cdate", "time-UTC_3"],
            },
        ),
        (
            "PeScan",
            [
                "AcquisitionHost",
                "compiled",
                "time-UTC",
                "created",
                "time-UTC_1",
                "access",
                "time-UTC_2",
                "modify",
                "time-UTC_3",
                "size",
                "type",
                "cpu",
                "linker",
                "code size",
                "init data",
                "uninit data",
                "image ver",
                "subsys ver",
                "min OS",
                "entry rva",
                "entryfaddr",
                "imagebase",
                "cert",
                "chksum",
                "md5",
                "company",
                "file",
                "rating",
                "notes",
                "PEiD",
                "symbol file",
            ],
            {
                "CompiledTime": ["compiled", "time-UTC"],
                "CreatedTime": ["created", "time-UTC_1"],
                "AccessedTime": ["access", "time-UTC_2"],
                "ModifiedTime": ["modify", "time-UTC_3"],
            },
        ),
    ],
)
def test_profile_time_pairs_follow_actual_columns(name, header, expected):
    profile = detect_profile(header)
    assert profile and profile.name == name
    transforms = profile_transformations(profile, header)
    assert {
        spec["name"]: spec["columns"] for spec in transforms if spec["operation"] == "timestamp"
    } == expected


def test_structured_generic_explicit_encoding_is_not_silently_guessed(tmp_path):
    source = tmp_path / "notes.txt"
    source.write_bytes("Café".encode("cp1252"))
    with pytest.raises(UnicodeDecodeError):
        generic_rows(tmp_path, source, encoding="utf-8")


def test_generic_cells_are_not_rewritten_as_filesystem_display_labels(tmp_path):
    source = tmp_path / "notes.json"
    value = "[filesystem bytes] this is an ordinary note"
    source.write_text(json.dumps({"memo": value}))
    assert generic_rows(tmp_path, source) == [{"memo": value}]


def test_stale_unbound_reader_does_not_block_unrelated_detection(tmp_path, monkeypatch):
    from fireblade.core import plugin_registry, reader_detection

    monkeypatch.setattr(plugin_registry, "location", lambda: tmp_path / "registry.json")
    old = tmp_path / "old.dll"
    old.write_bytes(b"registered reader")
    approve(old, source=tmp_path / "old.csv", reader="Old.Reader")
    old.write_bytes(b"changed reader")
    folder = tmp_path / "installed"
    folder.mkdir()
    new = folder / "new.dll"
    new.write_bytes(b"inert new reader identity")
    monkeypatch.setattr(reader_detection, "reader_directories", lambda: [folder])
    # The external helper is unavailable; only its catalog inspection is doubled.
    monkeypatch.setattr(
        "fireblade.core.tle_plugins.inspect_plugin",
        lambda path, check: [{"type": "New.Reader", "headers": ["Marker,Value"]}],
    )
    source = tmp_path / "new.csv"
    source.write_text("Marker,Value\none,two\n")
    assert reader_detection.detect_reader(source) == (new, "New.Reader")
    # Explicitly bound modified DLLs must still fail closed.
    with pytest.raises(ValueError, match="modifié"):
        reader_detection.detect_reader(tmp_path / "old.csv")


def test_ambiguous_duplicate_time_headers_do_not_produce_false_timestamps():
    headers = [
        "mft entry",
        "mft seq",
        "parent mft",
        "seqnum",
        "type",
        "file mdate",
        "time-UTC",
        "file adate",
        "time-UTC",
        "mftdate",
        "time-UTC",
        "file cdate",
        "time-UTC",
        "dir/file",
        "size resv",
        "size used",
        "flags",
        "name",
        "slack comment",
    ]
    profile = detect_profile(headers)
    assert profile and profile.name == "Wisp"
    assert not [
        item
        for item in profile_transformations(profile, headers)
        if item["operation"] == "timestamp"
    ]
