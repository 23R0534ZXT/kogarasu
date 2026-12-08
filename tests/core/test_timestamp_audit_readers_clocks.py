import base64
import csv
import json
import struct
from pathlib import Path

import pytest
from openpyxl import Workbook
from openpyxl.utils.datetime import CALENDAR_MAC_1904, CALENDAR_WINDOWS_1900

from fireblade.core import legacy_excel, linux_logs, spreadsheets, textreader


@pytest.mark.parametrize(
    "epoch,serial,expected",
    [
        (CALENDAR_MAC_1904, 0.5, "1904-01-01 12:00:00"),
        (CALENDAR_WINDOWS_1900, 60.5, "60.5"),
    ],
)
def test_calendar_serial_is_distinct_from_clock_and_elapsed_time(tmp_path, epoch, serial, expected):
    source = tmp_path / "calendar.xlsx"
    book = Workbook()
    book.epoch = epoch
    worksheet = book.active
    worksheet.append(["Calendar", "Clock", "Elapsed"])
    worksheet.append([serial, 0.5, 2.5])
    for cell, style in zip(worksheet[2], ["yyyy-mm-dd hh:mm", "hh:mm", "[h]:mm"], strict=True):
        cell.number_format = style
    book.save(source)
    book.close()
    with spreadsheets.csv_from_sheet(source, "Sheet", tmp_path, lambda: None) as target:
        with target.open(newline="") as stream:
            assert list(csv.reader(stream))[1] == [expected, "12:00:00", "2 days, 12:00:00"]


def test_linux_csv_preserves_ambiguous_raw_and_explicit_realtime_clocks(tmp_path):
    source = tmp_path / "syslog"
    lines = [
        "Dec 31 23:59:59 host app: year and zone unknown",
        '{"time":"2024-06-01+05:00","message":"no zoned time of day"}',
        '{"timestamp":null,"__REALTIME_TIMESTAMP":"86400000001","MESSAGE":"journal"}',
        "1970-01-01T00:15:00.123456789+00:30 host app: previous day UTC",
        "type=SYSCALL msg=audit(-0.000000001:1): pid=1",
    ]
    source.write_text("\n".join(lines) + "\n")
    report = linux_logs.parse(source, tmp_path)
    with open(report["outputs"][0]["csv"], newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["Texte brut"] for row in rows] == lines
    assert [row["Horodatage UTC"] for row in rows] == [
        "",
        "",
        "1970-01-02T00:00:00.000001+00:00",
        "1969-12-31T23:45:00.123456789+00:00",
        "1969-12-31T23:59:59.999999999+00:00",
    ]


@pytest.mark.parametrize(
    "mac,serial,expected", [(True, 0.5, "1904-01-01 12:00:00"), (False, 60.5, "60.5")]
)
def test_biff_calendar_serial_matches_excel_date_system(tmp_path, mac, serial, expected):
    fixture = Path(__file__).parents[1] / "fixtures/legacy-mac-epoch-import-audit.json"
    payload = base64.b64decode(json.loads(fixture.read_bytes())["base64"])
    # Replace the known BIFF NUMBER cell in the pinned workbook, retaining its calendar format.
    original = struct.pack("<d", 44902.682754629626)
    assert payload.count(original) == 1
    payload = payload.replace(original, struct.pack("<d", serial))
    if not mac:
        datemode = struct.pack("<HHH", 0x22, 2, 1)
        assert payload.count(datemode) == 1
        payload = payload.replace(datemode, struct.pack("<HHH", 0x22, 2, 0))
    source = tmp_path / "calendar.xls"
    source.write_bytes(payload)
    with legacy_excel.csv_from_sheet(source, "Dates", tmp_path, lambda: None) as target:
        with target.open(newline="") as stream:
            assert list(csv.reader(stream))[1][2] == expected


def test_textreader_preserves_all_digits_and_offset_of_source_clock(tmp_path):
    source = tmp_path / "precision.log"
    clock = "2024-07-14T03:04:05.123456789012+02:30"
    source.write_text(clock + " recorded\n")
    [row] = textreader.rows(source)
    assert row[2:4] == (clock, clock + " recorded")
