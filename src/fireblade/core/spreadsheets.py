"""Streaming XLSX support. Formulas are read and exported as literal text."""

import csv
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, time
from pathlib import Path
from xml.etree import ElementTree

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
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
            for number, row in enumerate(
                worksheet.iter_rows(max_col=width, max_row=height, values_only=True)
            ):
                if number % 256 == 0:
                    check_cancelled()
                values = [cell_text(value) for value in row]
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
