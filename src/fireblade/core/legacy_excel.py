"""Legacy BIFF XLS reading, no Excel automation and no macro execution."""

import csv
import tempfile
from contextlib import contextmanager
from pathlib import Path

import xlrd
from openpyxl.styles.numbers import is_datetime, is_timedelta_format
from openpyxl.utils.datetime import from_excel


def sheet_names(source):
    book = xlrd.open_workbook(str(source), on_demand=True)
    try:
        return book.sheet_names()
    finally:
        book.release_resources()


def cell_text(cell, datemode, *, elapsed_formats=(), calendar_formats=()):
    """Read the stored BIFF cell with the same conventions as workbook preview."""
    value = cell.value
    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return ""
    if cell.ctype == xlrd.XL_CELL_DATE:
        if cell.xf_index in elapsed_formats:
            return str(from_excel(value, timedelta=True))
        calendar = cell.xf_index in calendar_formats
        if calendar and not datemode and 60 <= value < 61:
            return str(int(value)) if value.is_integer() else str(value)
        stamp = xlrd.xldate.xldate_as_datetime(value, datemode)
        if 0 <= value < 1 and not (calendar and datemode):
            return stamp.time().isoformat()
        return stamp.isoformat(" ")
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return "TRUE" if value else "FALSE"
    if cell.ctype == xlrd.XL_CELL_NUMBER and value.is_integer():
        return str(int(value))
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(value, "#ERROR")
    return str(value)


@contextmanager
def sheet_rows(source, sheet, check_cancelled=lambda: None):
    """Provide formatted BIFF values and the actual data bounds to preview and import."""
    book = xlrd.open_workbook(str(source), on_demand=True, formatting_info=True, ragged_rows=True)
    try:
        page = book.sheet_by_name(sheet)
        elapsed_formats = {
            index
            for index, xf in enumerate(book.xf_list)
            if (fmt := book.format_map.get(xf.format_key)) and is_timedelta_format(fmt.format_str)
        }
        calendar_formats = {
            index
            for index, xf in enumerate(book.xf_list)
            if (fmt := book.format_map.get(xf.format_key))
            and is_datetime(fmt.format_str.lower()) in ("date", "datetime")
        }
        # xlrd includes formatting-only cells when asked for a date's number format.
        height = width = 0
        for number in range(page.nrows):
            if number % 128 == 0:
                check_cancelled()
            types = page.row_types(number)
            end = len(types)
            while end and types[end - 1] in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                end -= 1
            if end:
                height, width = number + 1, max(width, end)

        def records():
            for number in range(height):
                cells = page.row_slice(number, end_colx=width)
                values = [
                    cell_text(
                        cell,
                        book.datemode,
                        elapsed_formats=elapsed_formats,
                        calendar_formats=calendar_formats,
                    )
                    for cell in cells
                ]
                yield values + [""] * (width - len(cells))

        yield records(), height
    finally:
        book.release_resources()


@contextmanager
def csv_from_sheet(source, sheet, directory, check_cancelled, *, on_rows=None):
    temporary = None
    try:
        with sheet_rows(source, sheet, check_cancelled) as (records, height):
            if not height:
                raise ValueError("La première ligne doit contenir des noms de colonnes")
            total = height - 1
            if on_rows:
                on_rows(0, total, False)
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", newline="", dir=directory, suffix=".csv", delete=False
            ) as out:
                temporary = Path(out.name)
                writer = csv.writer(out)
                for number, values in enumerate(records):
                    if number % 128 == 0:
                        check_cancelled()
                    if number == 0 and not any(values):
                        raise ValueError("La première ligne doit contenir des noms de colonnes")
                    writer.writerow(values)
                    if on_rows and number and number % 128 == 0:
                        on_rows(number, total, False)
        if on_rows:
            on_rows(total, total, False)
        yield temporary
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
