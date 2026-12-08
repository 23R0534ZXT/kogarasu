"""Legacy BIFF XLS reading, no Excel automation and no macro execution."""

import csv
import tempfile
from contextlib import contextmanager
from pathlib import Path

import xlrd


def sheet_names(source):
    book = xlrd.open_workbook(str(source), on_demand=True)
    try:
        return book.sheet_names()
    finally:
        book.release_resources()


def cell_text(cell, datemode):
    """Read the stored BIFF cell with the same conventions as workbook preview."""
    value = cell.value
    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return ""
    if cell.ctype == xlrd.XL_CELL_DATE:
        stamp = xlrd.xldate.xldate_as_datetime(value, datemode)
        # As in XLSX, a fractional day below one represents a time without a
        # calendar date; the conversion epoch is not an evidence timestamp.
        return stamp.time().isoformat() if 0 <= value < 1 else stamp.isoformat(" ")
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return "TRUE" if value else "FALSE"
    if cell.ctype == xlrd.XL_CELL_NUMBER and value.is_integer():
        return str(int(value))
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(value, "#ERROR")
    return str(value)


@contextmanager
def csv_from_sheet(source, sheet, directory, check_cancelled, *, on_rows=None):
    book, temporary = None, None
    try:
        book = xlrd.open_workbook(str(source), on_demand=True)
        page = book.sheet_by_name(sheet)
        if not page.nrows or not page.ncols:
            raise ValueError("La première ligne doit contenir des noms de colonnes")
        total = max(0, page.nrows - 1)
        if on_rows:
            on_rows(0, total, False)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="", dir=directory, suffix=".csv", delete=False
        ) as out:
            temporary = Path(out.name)
            writer = csv.writer(out)
            for number in range(page.nrows):
                if number % 128 == 0:
                    check_cancelled()
                values = [cell_text(cell, book.datemode) for cell in page.row(number)]
                if number == 0 and (not values or not any(values)):
                    raise ValueError("La première ligne doit contenir des noms de colonnes")
                writer.writerow(values)
                if on_rows and number and number % 128 == 0:
                    on_rows(number, total, False)
        if on_rows:
            on_rows(total, total, False)
        yield temporary
    finally:
        if book:
            book.release_resources()
        if temporary:
            temporary.unlink(missing_ok=True)
