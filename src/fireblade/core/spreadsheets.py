"""Streaming XLSX support. Formulas are read and exported as literal text."""

import csv
import tempfile
from contextlib import contextmanager
from copy import copy
from datetime import date, datetime, time
from pathlib import Path
from xml.etree import ElementTree

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles.numbers import is_datetime
from openpyxl.utils.datetime import CALENDAR_MAC_1904, CALENDAR_WINDOWS_1900, from_excel
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula


def sheet_names(source):
    workbook = load_workbook(source, read_only=True, data_only=False, keep_links=False)
    try:
        return [page.title for page in workbook.worksheets]
    finally:
        workbook.close()


def cell_text(value):
    if value is None:
        return ""
    if isinstance(value, ArrayFormula):
        return value.text
    if isinstance(value, DataTableFormula):
        # A what-if table stores references and flags instead of an expression.
        return ElementTree.tostring(ElementTree.Element("f", dict(value)), encoding="unicode")
    if isinstance(value, (datetime, date, time)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value)


def data_dimensions(worksheet, check_cancelled, *, on_rows=None, estimate=None):
    """Find the last stored value in each direction without relying on declared dimensions."""
    # A two-pass read avoids padding a small sheet to a false huge dimension.
    # Preview and import must use the same width, including cells after the
    # preview's visible sample.
    worksheet.reset_dimensions()
    width = height = 0
    for number, row in enumerate(worksheet.iter_rows()):
        if number % 256 == 0:
            check_cancelled()
            if on_rows and number:
                on_rows(number, estimate, estimate is not None)
        # A style-only cell has no value. An explicit empty inline string has
        # the same Python value but really occupies a position in the table.
        for column in range(len(row), 0, -1):
            cell = row[column - 1]
            if cell.value is not None or cell.data_type in ("s", "inlineStr"):
                width, height = max(width, column), number + 1
                break
        if width > 1024:
            raise ValueError("Une feuille de plus de 1024 colonnes n’est pas prise en charge")
    return width, height


def actual_width(worksheet, check_cancelled, *, on_rows=None, estimate=None):
    width, _ = data_dimensions(worksheet, check_cancelled, on_rows=on_rows, estimate=estimate)
    return width


def formatted_rows(worksheet, width, height):
    """Keep the original serial until calendar and time-only formats can be distinguished."""
    workbook = worksheet.parent
    bounds = {"max_col": width, "max_row": height}
    if not workbook._date_formats:
        for row in worksheet.iter_rows(**bounds, values_only=True):
            yield [cell_text(value) for value in row]
        return
    # openpyxl otherwise maps serials 59 and 60 to the same date, and any
    # fractional first day to a time. This reader shares the streaming archive.
    raw_sheet = copy(worksheet)
    raw_sheet.parent = copy(workbook)
    raw_sheet.parent._date_formats = set()
    for row in raw_sheet.iter_rows(**bounds):
        values = []
        for cell in row:
            value = cell.value
            style = getattr(cell, "_style_id", None)
            if cell.data_type == "n" and value is not None and style in workbook._date_formats:
                elapsed = style in workbook._timedelta_formats
                calendar = not elapsed and is_datetime(cell.number_format.lower()) in (
                    "date",
                    "datetime",
                )
                if calendar and workbook.epoch == CALENDAR_WINDOWS_1900 and 60 <= value < 61:
                    # The fictitious 1900-02-29 has no Gregorian equivalent.
                    values.append(str(value))
                    continue
                try:
                    value = from_excel(value, workbook.epoch, timedelta=elapsed)
                    if calendar and workbook.epoch == CALENDAR_MAC_1904 and isinstance(value, time):
                        value = datetime.combine(workbook.epoch.date(), value)
                except (OverflowError, ValueError):
                    pass  # Keep the source serial outside the calendar's representable range.
            values.append(cell_text(value))
        yield values


@contextmanager
def csv_from_sheet(source, sheet, directory, check_cancelled, *, on_rows=None):
    workbook, temporary = None, None
    try:
        workbook = load_workbook(source, read_only=True, data_only=False, keep_links=False)
        if sheet not in (page.title for page in workbook.worksheets):
            raise ValueError(f"Feuille Excel introuvable : {sheet}")
        worksheet = workbook[sheet]
        estimate = max(0, worksheet.max_row - 1) if worksheet.max_row is not None else None
        if on_rows:
            on_rows(0, estimate, estimate is not None)
        width, height = data_dimensions(
            worksheet, check_cancelled, on_rows=on_rows, estimate=estimate
        )
        if not width:
            raise ValueError("La première ligne doit contenir les noms des colonnes")
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="", suffix=".csv", dir=directory, delete=False
        ) as output:
            temporary = Path(output.name)
            writer = csv.writer(output)
            number = 0
            for number, values in enumerate(formatted_rows(worksheet, width, height)):
                if number % 256 == 0:
                    check_cancelled()
                if number == 0:
                    if not values or not any(values):
                        raise ValueError("La première ligne doit contenir les noms des colonnes")
                writer.writerow(values)
        if on_rows:
            on_rows(number, number, False)
        yield temporary
    finally:
        if workbook:
            workbook.close()
        if temporary:
            temporary.unlink(missing_ok=True)


def write_xlsx(path, headers, cursor, batch_size, check_cancelled):
    workbook = Workbook(write_only=True)
    worksheet = workbook.create_sheet("Résultats")
    worksheets = [worksheet]
    row_count = 0

    def append(values):
        nonlocal row_count, worksheet
        if row_count >= 1_048_576:
            worksheet = workbook.create_sheet(f"Résultats {len(worksheets) + 1}")
            worksheets.append(worksheet)
            row_count = 0
            append(headers)
        cells = []
        for value in values:
            if value is not None and len(str(value)) > 32767:
                raise ValueError(
                    "Une cellule dépasse la limite Excel de 32767 caractères ; exportez en CSV."
                )
            cell = WriteOnlyCell(worksheet, value=None if value is None else str(value))
            if value is not None:
                cell.data_type = "s"  # Never execute a CSV value beginning with '=' as a formula.
            cells.append(cell)
        worksheet.append(cells)
        row_count += 1

    try:
        append(headers)
        while rows := cursor.fetchmany(batch_size):
            check_cancelled()
            for row in rows:
                append(row)
        check_cancelled()
        workbook.save(path)
    finally:
        # openpyxl uses temporary sheet XML files, including on an aborted export.
        for sheet in worksheets:
            try:
                if not sheet.closed:
                    sheet.close()
            finally:
                writer = getattr(sheet, "_writer", None)
                if writer:
                    try:
                        writer.cleanup()
                    except FileNotFoundError:
                        pass
        workbook.close()
