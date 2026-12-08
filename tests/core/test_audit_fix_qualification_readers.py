"""Independent value and timestamp oracles, distinct from catalogue self-matches."""

import base64
import csv
import json
from pathlib import Path

import pytest

from fireblade.core.collection import Collection, ToolPack, verify_analysis
from fireblade.core.engine import Case
from fireblade.core.models import View
from fireblade.core.profiles import prepare_case_profile
from fireblade.core.settings import Settings

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def test_persisted_collection_verdict_is_grounded_in_independent_records(tmp_path):
    source = tmp_path / "notes.csv"
    original = (
        "Person,Code,Memo\n"
        "Renée,0001,first\n"
        'Alain,1234,"note, with comma"\n'
        "Béa,9007199254740993,third\n"
        "Jean,0042,last\n"
    ).encode()
    source.write_bytes(original)
    work = Collection(
        source, tmp_path / "work", ToolPack(tmp_path / "pack"), settings=Settings(threads=1)
    )
    report = work.parse()
    assert report["status"] == "complete" and report["files"][0]["status"] == "complete"
    assert report["verification"] == {"checked": 1, "broken": 0, "unchecked": 0}
    [document] = report["documents"]
    expected = {"status": "ok", "rows": 4, "expected": 4}
    assert document["verification"] == expected
    # Reopening the actual database verifies the persisted values and row IDs,
    # not just two numbers derived from the same SELECT count(*) statement.
    assert verify_analysis(document["path"]) == expected
    case = Case(document["path"])
    try:
        assert case.headers == ["Person", "Code", "Memo"]
        assert case.page(View()) == [
            (1, "Renée", "0001", "first"),
            (2, "Alain", "1234", "note, with comma"),
            (3, "Béa", "9007199254740993", "third"),
            (4, "Jean", "0042", "last"),
        ]
    finally:
        case.close()
    assert source.read_bytes() == original


@pytest.mark.parametrize(
    "profile,header,row_prefixes,expected",
    [
        (
            "Wisp",
            "AcquisitionHost,mft entry,mft seq,parent mft,seqnum,type,file mdate,time-UTC,"
            "file adate,time-UTC,mftdate,time-UTC,file cdate,time-UTC,dir/file,size resv,"
            "size used,flags,name,slack comment",
            [
                [
                    "node-a",
                    "42",
                    "1",
                    "5",
                    "1",
                    "file",
                    "2026-01-05",
                    "01:02:03",
                    "2026-01-10",
                    "04:05:06",
                    "2026-01-07",
                    "07:08:09",
                    "2026-01-01",
                    "10:11:12",
                ],
                [
                    "node-b",
                    "43",
                    "1",
                    "5",
                    "1",
                    "file",
                    "2025-12-05",
                    "11:12:13",
                    "2025-12-10",
                    "14:15:16",
                    "2025-12-07",
                    "17:18:19",
                    "2025-12-01",
                    "20:21:22",
                ],
            ],
            [
                {
                    "ModifiedTime": "2026-01-05T01:02:03.000000000Z",
                    "AccessedTime": "2026-01-10T04:05:06.000000000Z",
                    "RecordChangedTime": "2026-01-07T07:08:09.000000000Z",
                    "CreatedTime": "2026-01-01T10:11:12.000000000Z",
                },
                {
                    "ModifiedTime": "2025-12-05T11:12:13.000000000Z",
                    "AccessedTime": "2025-12-10T14:15:16.000000000Z",
                    "RecordChangedTime": "2025-12-07T17:18:19.000000000Z",
                    "CreatedTime": "2025-12-01T20:21:22.000000000Z",
                },
            ],
        ),
        (
            "PeScan",
            "AcquisitionHost,compiled,time-UTC,created,time-UTC,access,time-UTC,modify,time-UTC,"
            "size,type,cpu,linker,code size,init data,uninit data,image ver,subsys ver,min OS,"
            "entry rva,entryfaddr,imagebase,cert,chksum,md5,company,file,rating,notes,PEiD,"
            "symbol file",
            [
                [
                    "node-a",
                    "2026-01-04",
                    "01:02:03",
                    "2026-01-05",
                    "04:05:06",
                    "2026-01-07",
                    "07:08:09",
                    "2026-01-08",
                    "10:11:12",
                ],
                [
                    "node-b",
                    "2025-12-04",
                    "11:12:13",
                    "2025-12-05",
                    "14:15:16",
                    "2025-12-07",
                    "17:18:19",
                    "2025-12-08",
                    "20:21:22",
                ],
            ],
            [
                {
                    "CompiledTime": "2026-01-04T01:02:03.000000000Z",
                    "CreatedTime": "2026-01-05T04:05:06.000000000Z",
                    "AccessedTime": "2026-01-07T07:08:09.000000000Z",
                    "ModifiedTime": "2026-01-08T10:11:12.000000000Z",
                },
                {
                    "CompiledTime": "2025-12-04T11:12:13.000000000Z",
                    "CreatedTime": "2025-12-05T14:15:16.000000000Z",
                    "AccessedTime": "2025-12-07T17:18:19.000000000Z",
                    "ModifiedTime": "2025-12-08T20:21:22.000000000Z",
                },
            ],
        ),
    ],
)
def test_profile_pairs_compute_literal_utc_values_and_sort(
    tmp_path, profile, header, row_prefixes, expected
):
    source = tmp_path / f"{profile}.csv"
    headers = header.split(",")
    with source.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        for prefix in row_prefixes:
            writer.writerow([*prefix, *([""] * (len(headers) - len(prefix)))])
    original = source.read_bytes()

    case = Case(tmp_path / "case.timeline")
    try:
        case.import_csv(source, delimiter=",")
        # This is actual DuckDB header disambiguation, not a reimplementation.
        assert "time-UTC" in case.headers and "time-UTC_3" in case.headers
        detected, view, order = prepare_case_profile(case)
        assert detected == profile
        assert sorted(order) == list(range(len(case.headers)))
        rows = case.page(View())
        assert len(rows) == 2
        for row, want in zip(rows, expected):
            values = dict(zip(case.headers, row[1:]))
            assert {name: values[name] for name in want} == want
        timestamp = case.headers.index("CreatedTime")
        assert timestamp in view.timestamp_columns
        ordered = case.page(View(sort_column=timestamp, sort_type="timestamp"))
        assert [row[1] for row in ordered] == ["node-b", "node-a"]
    finally:
        case.close()
    assert source.read_bytes() == original


@pytest.mark.parametrize(
    "filename,macb",
    [
        ("SuperTimelinePlaso.csv", "MACB"),
        ("SuperTimelineLowerCase.csv", "macb"),
    ],
)
def test_both_local_supertimeline_exports_have_exact_utc_values(tmp_path, filename, macb):
    source = FIXTURES / "tle-exports" / filename
    original = source.read_bytes()
    case = Case(tmp_path / "case.timeline")
    try:
        case.import_csv(source)
        name, view, _ = prepare_case_profile(case)
        assert name == "SuperTimeline"
        assert macb in case.info["headers"]
        rows = [dict(zip(case.headers, row[1:])) for row in case.page(view)]
        assert [(row["Timestamp"], row[macb], row["host"], row["version"]) for row in rows] == [
            ("2020-01-02T03:04:05.000000000Z", "M...", "HOST1", "2"),
            ("2021-02-03T04:05:06.000000000Z", ".A.B", "HOST1", "2"),
            ("2022-03-04T05:06:07.000000000Z", "..C.", "HOST1", "2"),
        ]
    finally:
        case.close()
    assert source.read_bytes() == original


def test_legacy_workbook_preserves_both_rows_and_typed_values(tmp_path):
    body = json.loads((FIXTURES / "legacy-workbook.json").read_text())
    source = tmp_path / "legacy.xls"
    original = base64.b64decode(body["base64"], validate=True)
    source.write_bytes(original)
    case = Case(tmp_path / "case.timeline")
    try:
        case.import_excel(source, "Preuves")
        assert case.headers == ["ID", "When", "Flag", "Text"]
        # The second When cell is stored as a BIFF number (not a date-formatted
        # cell); preserve the serial rather than inferring a date from its heading.
        # The first cached formula result is empty, not evaluated here.
        assert case.page(View()) == [
            (1, "0001", None, "TRUE", "évidence"),
            (2, "9007199254740993", "45321", "FALSE", "=literal"),
        ]
    finally:
        case.close()
    assert source.read_bytes() == original
