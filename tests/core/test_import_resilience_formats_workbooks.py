"""Worksheet selection and formula provenance in real Open XML workbooks."""

import base64
import csv
import hashlib
import zlib
from datetime import datetime

import pytest
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Font
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

from fireblade.core import legacy_excel, spreadsheets
from fireblade.core.engine import Case
from fireblade.core.settings import Settings


def chart_book(source):
    book = Workbook()
    sheet = book.active
    sheet.title = "Measured"
    sheet.append(["When", "Quantity"])
    sheet.append([datetime(2025, 1, 21, 12, 4, 56, 120000), 3])
    chart = BarChart()
    chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=2), titles_from_data=True)
    summary = book.create_chartsheet("Summary", index=0)
    summary.add_chart(chart)
    book.create_sheet("Older").sheet_state = "veryHidden"
    book.save(source)
    book.close()


def test_chartsheet_does_not_hide_default_data_worksheet(tmp_path):
    source = tmp_path / "report.xlsx"
    chart_book(source)
    digest = hashlib.sha256(source.read_bytes()).digest()
    sheets = spreadsheets.sheet_names(source)
    assert sheets == ["Measured", "Older"]
    with spreadsheets.csv_from_sheet(source, sheets[0], tmp_path, lambda: None) as table:
        with table.open(encoding="utf-8", newline="") as stream:
            assert list(csv.reader(stream)) == [
                ["When", "Quantity"],
                ["2025-01-21 12:04:56.120000", "3"],
            ]
    assert hashlib.sha256(source.read_bytes()).digest() == digest


def test_explicit_chart_tab_gives_a_worksheet_selection_error(tmp_path):
    source = tmp_path / "report.xlsx"
    chart_book(source)
    with pytest.raises(ValueError, match="Summary"):
        with spreadsheets.csv_from_sheet(source, "Summary", tmp_path, lambda: None):
            pytest.fail("A chart tab yielded rows")
    assert not list(tmp_path.glob("*.csv"))


def test_style_only_far_columns_do_not_hide_normal_values(tmp_path):
    source = tmp_path / "archive.xlsx"
    book = Workbook()
    book.active.title = "Cover"
    page = book.create_sheet("Archive")
    page.sheet_state = "hidden"
    page.append(["ID", "Label"])
    page.append(["0001", "first"])
    page["A4"], page["B4"] = "0002", "hidden last"
    page.row_dimensions[4].hidden = True
    page.column_dimensions["B"].hidden = True
    page.cell(2, 1030).font = Font(italic=True)
    book.save(source)
    book.close()
    digest = hashlib.sha256(source.read_bytes()).digest()
    case = Case(tmp_path / "rows.timeline", settings=Settings(memory_mb=256, threads=1))
    try:
        info = case.import_excel(source, "Archive")
        assert info["headers"] == ["ID", "Label"] and info["rows"] == 3
        assert case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (1, "0001", "first"),
            (2, None, None),
            (3, "0002", "hidden last"),
        ]
    finally:
        case.close()
    assert hashlib.sha256(source.read_bytes()).digest() == digest


def test_array_formula_keeps_its_literal_expression(tmp_path):
    source = tmp_path / "arrays.xlsx"
    book = Workbook()
    page = book.active
    page.append(["ID", "Qty", "Value", "Computed"])
    page.append(["0004", 3, 5, ArrayFormula("D2:D2", "=SUM(B2:C2*2)")])
    book.save(source)
    book.close()
    with spreadsheets.csv_from_sheet(source, "Sheet", tmp_path, lambda: None) as path:
        with path.open(encoding="utf-8", newline="") as stream:
            assert list(csv.reader(stream)) == [
                ["ID", "Qty", "Value", "Computed"],
                ["0004", "3", "5", "=SUM(B2:C2*2)"],
            ]


def test_data_table_formula_preserves_stored_formula_descriptor(tmp_path):
    source = tmp_path / "data-table.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(["ID", "Scenario"])
    sheet.append(["0007", DataTableFormula(ref="B2:B4", r1="A1")])
    book.save(source)
    book.close()
    with spreadsheets.csv_from_sheet(source, "Sheet", tmp_path, lambda: None) as table:
        with table.open(encoding="utf-8", newline="") as stream:
            [header, row] = list(csv.reader(stream))
    assert header == ["ID", "Scenario"]
    from xml.etree import ElementTree

    assert row[0] == "0007"
    descriptor = ElementTree.fromstring(row[1])
    assert descriptor.tag == "f"
    assert descriptor.attrib == {"t": "dataTable", "ref": "B2:B4", "r1": "A1"}


# BIFF8 generated with xlwt 1.3.0. Elapsed uses [h]:mm:ss with raw day
# counts 2.125 and -0.25. A style-only G5 cell exercises the data bounds.
ELAPSED_XLS = (
    b"eNrtWE9IVEEY/83bt+vu5q6rqaWBiJCVaWhChKDPTJMOiUlQRFCru6C4q7LbxQ5lmccg6FQEIVjQxerSHyqoW4fAsE"
    b"MQBFrdOgUFHdTX933vvdTcBRdKKN7vMd/MfN/Mb76dmffN7HszUzg3+aB8Hr+hBR4smQH4VugUpYBTiYDspslFJ/dT"
    b"Ml38Uwj4aSF9XjwNvc7jNeT1noeG+/pLksBHSqcwgq7hoXjlBqJNfIgq9qGZpMJN0oRRJl4ViewTuVnkPWn5TGSraK"
    b"6IbKa2c+okZoyumv32Lj6hVYktDOZ9JH3ei6YBJXjFu/jCVWW19eJAaiCacA25GrS1hgo9H1OgbdYZH4qnuF6A2wgC"
    b"o4S6ZLIuFqvQQ7jDgaS/vymZbEqn51BMe3IK381K4JsTfF5UuvqN1SuQ/sdqfV4WvR97MuoDtNqZ9EFa8kz6TVl48r"
    b"PwhLLwhDP4eU3TgTGYZyS2TFDfHi9bvDg2kIynF9AooZATBYbD7bRrOxLRkXQ85gHao6PU+GBiuG+QWOrr6xusbG+Q"
    b"T0iJqJFVETUkkSafZAwFUi6UeBOhuVq4+3X2SG+3cVo0Y3KKWmftdvYRJi5yD+ochuUhg6lrpMdukZeEdZuUy0UWU0"
    b"vKq7tL7MKhcWlzWazVNE6j4K2xY0V5J5Unvhx9XDHxydhF5enO+XPF0++MSVTR+sWoPz/jqFW16sZ1xhPDyZUdlz+I"
    b"LFsTo/1aRHzXYdoXigIs8vtPKBRp1Xh21K+aZs+VVfNQzWNzqQxcSrh43jw0X+xrkXN7aT2vsV0jb/bNaLbdQ/Nk7w"
    b"mDObUMnJpw8rw/l1+oKMDdorOzFG3EYzGRxBab6bMw6bJKy0xK85HOh61o0YrwkEnppFpGEC5cuHDhwoULFxsBZV1w"
    b"5U6l27dLn32/5O86i5SW3M8k/y16MEzPWfp31IEhylMYzWn/lMKrHC61zj7O90LGcRo9hUH0ih+DOe9fuo+rlb9n3R"
    b"0jf+4VynX8pVz8/Mvj/wS8hBbx"
)
ELAPSED_ROWS = [
    ["ID", "Elapsed", "Day", "Clock"],
    ["0001", "2 days, 3:00:00", "2026-01-07 00:00:00", "03:00:00"],
    ["0002", "-1 day, 18:00:00", "2026-01-10 00:00:00", "15:00:00"],
]


@pytest.mark.parametrize("preview", [False, True])
def test_biff8_elapsed_time_never_turns_into_a_calendar_date(tmp_path, preview):
    source = tmp_path / "elapsed.xls"
    raw = zlib.decompress(base64.b64decode(ELAPSED_XLS))
    source.write_bytes(raw)
    if preview:
        from fireblade.web.service import Library

        result = Library(tmp_path / "cases").preview_source(source, sheet="Times")
        assert [[column["name"] for column in result["columns"]], *result["rows"]] == ELAPSED_ROWS
    else:
        with legacy_excel.csv_from_sheet(source, "Times", tmp_path, lambda: None) as table:
            with table.open(encoding="utf-8", newline="") as stream:
                assert list(csv.reader(stream)) == ELAPSED_ROWS
    assert hashlib.sha256(source.read_bytes()).hexdigest() == (
        "c1ae2e3adf423f7aad6a6ad3b3b4d5bdadc81bd99821666497e717dd02285f71"
    )


@pytest.mark.parametrize("preview", [False, True])
def test_style_only_bottom_rows_do_not_create_events_after_last_stored_cell(tmp_path, preview):
    source = tmp_path / "layout.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(["ID", "Label"])
    sheet.append(["01", "first"])
    sheet["B4"] = "last visible text"
    sheet["A5"] = ""  # An explicitly stored inline string occupies row 5.
    sheet["G20"].font = Font(italic=True)
    book.save(source)
    book.close()
    expected = [
        ["01", "first"],
        ["", ""],
        ["", "last visible text"],
        ["", ""],
    ]
    if preview:
        from fireblade.web.service import Library

        result = Library(tmp_path / "cases").preview_source(source, sheet="Sheet")
        assert result["rows"] == expected
    else:
        with spreadsheets.csv_from_sheet(source, "Sheet", tmp_path, lambda: None) as table:
            with table.open(encoding="utf-8", newline="") as stream:
                assert list(csv.reader(stream)) == [["ID", "Label"], *expected]
