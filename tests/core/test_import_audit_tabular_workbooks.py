"""Real workbook imports, with literal expected cells and source/sheet metadata."""

import base64
import hashlib
import json
import zipfile
from datetime import date, datetime, time
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from fireblade.core import legacy_excel, spreadsheets
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled
from fireblade.core.settings import Settings

HEADERS = [
    "ID",
    "Date",
    "When",
    "At",
    "Count",
    "Ratio",
    "Flag",
    "Literal",
    "Formula",
    "Error",
    "Blank",
]


def records():
    return [
        [
            "0001",
            date(2025, 12, 8),
            datetime(2025, 12, 8, 12, 34, 56),
            time(8, 30, 15),
            42,
            3.25,
            True,
            "élève",
            "=2+3",
            "#DIV/0!",
            None,
        ],
        [
            "9007199254740993",
            date(2026, 1, 2),
            datetime(2026, 1, 2),
            time(0, 0),
            0,
            -2.5,
            False,
            "seconde",
            None,
            None,
            None,
        ],
    ]


def workbook_fixture(tmp_path, suffix):
    if suffix == ".xls":
        payload = json.loads(
            (Path(__file__).parents[1] / "fixtures" / "legacy-import-audit.json").read_text()
        )
        source = tmp_path / "typed.xls"
        source.write_bytes(base64.b64decode(payload["base64"], validate=True))
        return source
    original = tmp_path / "original.xlsx"
    book = Workbook()
    page = book.active
    page.title = "Observations"
    page.append(HEADERS)
    for row in records():
        page.append(row)
    other = book.create_sheet("Other")
    other.append(["Marker"])
    other.append(["independent"])
    book.create_sheet("Empty")
    book.save(original)
    book.close()
    if suffix == ".xlsx":
        return original
    # A valid macro-enabled workbook package without any macros. The main
    # workbook content type distinguishes XLSM from XLSX; no executable content.
    source = tmp_path / "typed.xlsm"
    with zipfile.ZipFile(original) as incoming, zipfile.ZipFile(source, "w") as outgoing:
        for info in incoming.infolist():
            data = incoming.read(info)
            if info.filename == "[Content_Types].xml":
                data = data.replace(
                    b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
                    b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
                )
            outgoing.writestr(info, data)
    return source


def open_case(tmp_path, stem):
    return Case(tmp_path / (stem + ".timeline"), settings=Settings(memory_mb=256, threads=1))


@pytest.mark.parametrize("suffix", [".xlsx", ".xlsm", ".xls"])
def test_all_workbook_types_and_selected_sheets_preserve_typed_values(tmp_path, suffix):
    source = workbook_fixture(tmp_path, suffix)
    reader = legacy_excel if suffix == ".xls" else spreadsheets
    original = source.read_bytes()
    assert reader.sheet_names(source) == ["Observations", "Other", "Empty"]
    progress = []
    case = open_case(tmp_path, "typed")
    try:
        info = case.import_excel(
            source,
            "Observations",
            label="Typed observations",
            on_progress=lambda stage, **details: progress.append((stage, details)),
        )
        formula = None if suffix == ".xls" else "=2+3"
        assert case.headers == HEADERS
        assert case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (
                1,
                "0001",
                "2025-12-08 00:00:00",
                "2025-12-08 12:34:56",
                "08:30:15",
                "42",
                "3.25",
                "TRUE",
                "élève",
                formula,
                "#DIV/0!",
                None,
            ),
            (
                2,
                "9007199254740993",
                "2026-01-02 00:00:00",
                "2026-01-02 00:00:00",
                "00:00:00",
                "0",
                "-2.5",
                "FALSE",
                "seconde",
                None,
                None,
                None,
            ),
        ]
        assert info["sheet"] == "Observations" and info["format"] == suffix[1:]
        assert info["rows"] == 2 and info["label"] == "Typed observations"
        assert info["sha256"] == hashlib.sha256(original).hexdigest()
        assert any(stage == "reading" and details["rows"] == 0 for stage, details in progress)
        assert any(stage == "reading" and details["rows"] == 2 for stage, details in progress)
        assert any(stage == "indexing" for stage, _details in progress)
    finally:
        case.close()
    other_case = open_case(tmp_path, "other")
    try:
        info = other_case.import_excel(source, "Other")
        assert info["rows"] == 1 and info["headers"] == ["Marker"]
        assert info["sheet"] == "Other"
        assert other_case.db.execute("SELECT * FROM events").fetchall() == [(1, "independent")]
    finally:
        other_case.close()
    assert source.read_bytes() == original
    assert not list(tmp_path.glob("tmp*.csv"))


@pytest.mark.parametrize("suffix", [".xlsx", ".xlsm", ".xls"])
def test_empty_sheet_is_refused_by_converter_without_leaving_a_csv(tmp_path, suffix):
    source = workbook_fixture(tmp_path, suffix)
    reader = legacy_excel if suffix == ".xls" else spreadsheets
    original = source.read_bytes()
    with pytest.raises(ValueError, match="première ligne"):
        with reader.csv_from_sheet(source, "Empty", tmp_path, lambda: None):
            pytest.fail("empty sheet yielded a headerless CSV")
    assert not list(tmp_path.glob("tmp*.csv"))
    assert source.read_bytes() == original


def test_later_wider_rows_and_an_empty_middle_row_keep_columns_and_positions(tmp_path):
    source = tmp_path / "ragged.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(["ID", "Label"])
    sheet.append(["0001", "first"])
    sheet.append([None, None])
    sheet.append(["0002", "second", None, "late fourth column"])
    book.save(source)
    book.close()
    payload = source.read_bytes()
    case = open_case(tmp_path, "ragged")
    try:
        info = case.import_excel(source, "Sheet")
        assert info["headers"] == ["ID", "Label", "column2", "column3"]
        assert case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (1, "0001", "first", None, None),
            (2, None, None, None, None),
            (3, "0002", "second", None, "late fourth column"),
        ]
    finally:
        case.close()
    assert source.read_bytes() == payload


def test_actual_width_ignores_stale_dimensions_and_handles_empty_sheet(tmp_path):
    source = tmp_path / "original.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(["ID", "Note"])
    sheet.append(["001", "first"])
    sheet.cell(38, 4, "last column beyond the preview")
    book.create_sheet("Empty")
    book.save(source)
    book.close()
    stale = tmp_path / "stale.xlsx"
    with zipfile.ZipFile(source) as incoming, zipfile.ZipFile(stale, "w") as outgoing:
        for info in incoming.infolist():
            data = incoming.read(info)
            if info.filename == "xl/worksheets/sheet1.xml":
                assert b"A1:D38" in data
                data = data.replace(b"A1:D38", b"A1:A1")
            outgoing.writestr(info, data)
    workbook = load_workbook(stale, read_only=True, keep_links=False)
    try:
        assert workbook["Sheet"].max_column == 1
        assert spreadsheets.actual_width(workbook["Sheet"], lambda: None) == 4
        assert spreadsheets.actual_width(workbook["Empty"], lambda: None) == 0
    finally:
        workbook.close()
    case = open_case(tmp_path, "stale")
    try:
        info = case.import_excel(stale, "Sheet")
        assert info["headers"] == ["ID", "Note", "column2", "column3"]
        assert info["rows"] == 37
        assert case.db.execute(
            "SELECT * FROM events ORDER BY __row_id DESC LIMIT 1"
        ).fetchone() == (
            37,
            None,
            None,
            None,
            "last column beyond the preview",
        )
    finally:
        case.close()


def test_actual_sheet_beyond_supported_width_is_rejected_and_leaves_no_result(tmp_path):
    source = tmp_path / "too-wide.xlsx"
    book = Workbook()
    book.active.cell(1, 1, "ID")
    book.active.cell(2, 1025, "beyond width")
    book.save(source)
    book.close()
    original = source.read_bytes()
    case = open_case(tmp_path, "wide")
    try:
        with pytest.raises(ValueError, match="1024"):
            case.import_excel(source, "Sheet")
        assert case.headers == []
        assert not case.db.execute("SHOW TABLES").fetchall()
    finally:
        case.close()
    assert source.read_bytes() == original
    assert not list(tmp_path.glob("tmp*.csv"))


@pytest.mark.parametrize("suffix", [".xlsx", ".xls"])
def test_cancelled_workbook_conversion_removes_its_private_csv(tmp_path, suffix):
    source = workbook_fixture(tmp_path, suffix)
    reader = legacy_excel if suffix == ".xls" else spreadsheets
    original = source.read_bytes()
    calls = 0

    def stop_during_conversion():
        nonlocal calls
        calls += 1
        # XLSX scans width first, then opens the temporary CSV. XLS opens it
        # before the first row. Cancel once the real serialization phase is reached.
        if calls == (1 if suffix == ".xls" else 2):
            raise OperationCancelled()

    with pytest.raises(OperationCancelled):
        with reader.csv_from_sheet(source, "Observations", tmp_path, stop_during_conversion):
            pytest.fail("cancelled conversion unexpectedly yielded a CSV")
    assert not list(tmp_path.glob("tmp*.csv"))
    assert source.read_bytes() == original


def test_header_only_sheet_is_valid_but_blank_first_row_is_not(tmp_path):
    source = tmp_path / "headers.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "Header"
    sheet.append(["ID", "Note"])
    blank = book.create_sheet("No header")
    blank.append([None, None])
    blank.append(["001", "note"])
    book.save(source)
    book.close()
    original = source.read_bytes()
    first = open_case(tmp_path, "header")
    try:
        assert first.import_excel(source, "Header")["rows"] == 0
        assert first.headers == ["ID", "Note"]
    finally:
        first.close()
    second = open_case(tmp_path, "blank")
    try:
        with pytest.raises(ValueError, match="première ligne"):
            second.import_excel(source, "No header")
        assert not second.headers
        assert not second.db.execute("SHOW TABLES").fetchall()
    finally:
        second.close()
    assert source.read_bytes() == original


def test_legacy_xls_formula_uses_real_cached_number_and_error_results(tmp_path):
    fixture = json.loads(
        (Path(__file__).parents[1] / "fixtures" / "legacy-cached-import-audit.json").read_text()
    )
    source = tmp_path / "cached.xls"
    payload = base64.b64decode(fixture["base64"], validate=True)
    source.write_bytes(payload)
    case = open_case(tmp_path, "cached")
    try:
        info = case.import_excel(source, "French notes")
        assert info["headers"] == HEADERS
        assert case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
            (
                1,
                "0001",
                "2025-12-08 00:00:00",
                "2025-12-08 12:34:56",
                "08:30:15",
                "42",
                "3.25",
                "TRUE",
                "élève",
                "5",
                "#DIV/0!",
                None,
            ),
            (
                2,
                "9007199254740993",
                "2026-01-02 00:00:00",
                "2026-01-02 00:00:00",
                "00:00:00",
                "0",
                "-2.5",
                "FALSE",
                "second",
                None,
                None,
                None,
            ),
        ]
        assert info["sheet"] == "French notes" and info["rows"] == 2
    finally:
        case.close()
    assert source.read_bytes() == payload


@pytest.mark.parametrize("suffix", [".xls", ".xlsx"])
def test_1904_workbook_date_system_does_not_shift_calendar_dates(tmp_path, suffix):
    source = tmp_path / ("mac-epoch" + suffix)
    if suffix == ".xls":
        fixture = json.loads(
            (
                Path(__file__).parents[1] / "fixtures" / "legacy-mac-epoch-import-audit.json"
            ).read_text()
        )
        source.write_bytes(base64.b64decode(fixture["base64"], validate=True))
    else:
        from openpyxl.utils.datetime import CALENDAR_MAC_1904

        book = Workbook()
        book.epoch = CALENDAR_MAC_1904
        page = book.active
        page.title = "Dates"
        page.append(["ID", "Date", "When", "At"])
        page.append(
            ["0001", date(2026, 12, 8), datetime(2026, 12, 8, 16, 23, 10), time(12, 34, 56)]
        )
        book.save(source)
        book.close()
    payload = source.read_bytes()
    case = open_case(tmp_path, "mac")
    try:
        info = case.import_excel(source, "Dates")
        assert info["headers"] == ["ID", "Date", "When", "At"]
        assert case.db.execute("SELECT * FROM events").fetchall() == [
            (1, "0001", "2026-12-08 00:00:00", "2026-12-08 16:23:10", "12:34:56"),
        ]
    finally:
        case.close()
    assert source.read_bytes() == payload
