from io import BytesIO
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.table import Table, TableStyleInfo

from fireblade.web import tracking


def _sections():
    data = {field: [] for field in ("actions", "iocs", "entities")}
    data["iocs"] = [{"kind": "ip", "value": "192.0.2.10", "label": "Current observation"}]
    data["actions"] = [
        {
            "date": "2026-01-02",
            "priority": "high",
            "status": "open",
            "type": "review",
            "owner": "Analyst",
            "title": "=A1",
        }
    ]
    return tracking.tables(data, [], [])


def _bytes(book):
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def test_reordered_excel_table_keeps_layout_and_writes_current_values():
    book = Workbook()
    sheet = book.active
    sheet.title = "Evidence review"
    sheet["B2"] = "Indicators of compromise"
    sheet.merge_cells("B2:D2")
    sheet["B5"], sheet["C5"], sheet["D5"] = "Comments", "Indicator value", "Type"
    sheet["C5"].font = Font(bold=True, color="FFFFFF")
    sheet["C5"].fill = PatternFill("solid", fgColor="3551A4")
    sheet["C6"].number_format = "@"
    sheet.row_dimensions[5].height = 30
    sheet.column_dimensions["C"].width = 45
    sheet.freeze_panes = "C6"
    table = Table(displayName="ReviewIndicators", ref="B5:D10")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium3", showRowStripes=True)
    sheet.add_table(table)

    exported = load_workbook(BytesIO(tracking.workbook(_sections(), template=_bytes(book))))
    output = exported["Evidence review"]
    assert output["B2"].value == "Indicators of compromise"
    assert "B2:D2" in output.merged_cells
    assert [cell.value for cell in output[5][1:4]] == ["Comments", "Indicator value", "Type"]
    assert [cell.value for cell in output[6][1:4]] == ["Current observation", "192.0.2.10", "ip"]
    assert output["C5"].fill.fgColor.rgb.endswith("3551A4")
    assert output["C5"].font.bold
    assert output["C6"].number_format == "@"
    assert output.row_dimensions[5].height == 30
    assert output.column_dimensions["C"].width == 45
    assert output.freeze_panes == "C6"
    (styled_table,) = output.tables.values()
    assert styled_table.ref == "B5:D10"
    assert styled_table.tableStyleInfo.name == "TableStyleMedium3"


def test_filled_layout_exports_only_current_case_content():
    book = Workbook()
    sheet = book.active
    sheet.title = "Actions"
    sheet.append(
        ["Date", "Priorité", "État de l’action", "Type d’action", "Intervenant", "Détails"]
    )
    sheet.append(["2024-01-01", "low", "closed", "archive", "Old analyst", "Former case"])
    sheet.append(["2024-01-02", "critical", "closed", "archive", "Other analyst", "Other case"])
    sheet["F2"].comment = Comment("Template case comment", "Former investigator")
    sheet["F1"].hyperlink = "https://example.invalid"
    sheet["G1"] = "Former case heading"
    sheet["F4"] = "=A1"
    sheet.add_table(Table(displayName="OldCaseName", ref="A1:F4"))
    book.create_sheet("Former case")["A1"] = "Case-only information"
    hidden = book.create_sheet("Timeline")
    hidden.sheet_state = "hidden"
    hidden.append(["Time", "Severity", "Confidence", "Description", "Source", "Host", "Notes"])
    book.defined_names.add(DefinedName("CaseOnly", attr_text="'Former case'!$A$1"))

    exported = load_workbook(BytesIO(tracking.workbook(_sections(), template=_bytes(book))))
    assert exported.sheetnames == [
        "Actions",
        "Chronologie",
        "Eléments récoltés",
        "IoCs",
        "Postes compromis",
        "Comptes compromis",
    ]
    output = exported["Actions"]
    assert [cell.value for cell in output[2][:6]] == [
        "2026-01-02",
        "high",
        "open",
        "review",
        "Analyst",
        "=A1",
    ]
    assert output["F2"].data_type == "s"
    assert output["F2"].comment is None
    assert output["F1"].hyperlink is None
    assert output["G1"].value is None
    assert all(cell.value is None for row in output.iter_rows(min_row=3) for cell in row)
    assert "OldCaseName" not in output.tables
    assert "CaseOnly" not in exported.defined_names


def test_empty_case_keeps_native_tables_with_blank_body_rows():
    model = Workbook()
    indicators = model.active
    indicators.title = "Indicators"
    indicators.append(["Type", "Value", "Comment"])
    indicators.append(["IP", "192.0.2.99", "Past case"])
    indicators.add_table(Table(displayName="ExampleIndicators", ref="A1:C12"))
    actions = model.create_sheet("Action log")
    actions.append(["Date", "Priority", "Status", "Type", "Owner", "Details"])
    actions.add_table(Table(displayName="ExampleActions", ref="A1:F1"))

    sections = tracking.tables({"actions": [], "iocs": [], "entities": []}, [], [])
    output = load_workbook(BytesIO(tracking.workbook(sections, template=_bytes(model))))
    for title, expected_ref in (("Indicators", "A1:C12"), ("Action log", "A1:F2")):
        sheet = output[title]
        (table,) = sheet.tables.values()
        assert table.ref == expected_ref
        assert all(cell.value is None for row in sheet[expected_ref][1:] for cell in row)


def test_template_labels_and_styles_keep_only_approved_display_text():
    marker = "SYNTHETIC_CLIENT_NAME"
    book = Workbook()
    indicators = book.active
    indicators.title = marker
    indicators["A2"] = "Indicators of compromise 🔍"
    indicators["A4"], indicators["B4"], indicators["C4"] = "Type", "Value", "Comments"
    indicators["B5"].number_format = f'0"{marker}"'
    indicators["B5"].font = Font(name=marker, bold=True)
    actions = book.create_sheet("Actions")
    actions.append(["Date", "Priority", "Status", "Type", "Owner", "Details 取引先"])

    body = tracking.workbook(_sections(), template=_bytes(book))
    exported = load_workbook(BytesIO(body))
    assert exported["IoCs"]["A2"].value == "Indicators of compromise"
    assert exported["IoCs"]["B5"].value == "192.0.2.10"
    assert exported["IoCs"]["B5"].number_format == "General"
    assert exported["IoCs"]["B5"].font.bold
    assert exported["Actions"]["F1"].value == "Détails"
    with ZipFile(BytesIO(body)) as archive:
        assert all(marker.encode() not in archive.read(name) for name in archive.namelist())


def test_blank_unrecognized_or_invalid_template_uses_default_workbook(monkeypatch, tmp_path):
    book = Workbook()
    timeline = book.active
    timeline.title = "Chronologie"
    timeline["A1"] = "An unrecognized prior case"
    mounted = Workbook()
    mounted.active.title = "Indicators"
    mounted.active.append(["Type", "Value", "Comment"])
    path = tmp_path / "mounted-template.xlsx"
    mounted.save(path)
    monkeypatch.setenv("FIREBLADE_TRACKING_TEMPLATE", str(path))

    for template in (None, _bytes(book), b"Not a spreadsheet"):
        exported = load_workbook(BytesIO(tracking.workbook(_sections(), template=template)))
        assert len(exported.sheetnames) == (7 if template == b"Not a spreadsheet" else 6)
        if template == b"Not a spreadsheet":
            assert "default layout" in exported["Export notes"]["A2"].value
        assert exported["Chronologie"]["A1"].value == "Date/Heure"
        assert exported["IoCs"]["B2"].value == "192.0.2.10"


def test_upload_changes_only_the_selected_tracking_export(tmp_path):
    from fastapi.testclient import TestClient

    from fireblade.core.investigations import InvestigationLibrary
    from fireblade.web.server import create_app

    book = Workbook()
    sheet = book.active
    sheet.title = "Indicators"
    sheet["B4"], sheet["C4"], sheet["D4"] = "Value", "Type", "Comment"
    sheet["B5"] = "192.0.2.99"
    sheet["B6"] = "192.0.2.98"
    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Synthetic case")["id"]
    base = f"/api/cases/{identifier}"
    with TestClient(create_app(root)) as client:
        client.post(base + "/iocs", json={"value": "192.0.2.10"}).raise_for_status()
        token = (
            client.post(
                base + "/export-templates/tracking", files={"file": ("layout.xlsx", _bytes(book))}
            )
            .raise_for_status()
            .json()["token"]
        )
        endpoint = base + "/tracking/export/xlsx"
        response = client.get(endpoint, params={"template_token": token}).raise_for_status()
        selected = load_workbook(BytesIO(response.content))
        assert selected["Indicators"]["B5"].value == "192.0.2.10"
        assert selected["Indicators"]["B6"].value is None

        response = client.get(endpoint).raise_for_status()
        generic = load_workbook(BytesIO(response.content))
        assert "Indicators" not in generic.sheetnames
        assert generic["IoCs"]["B2"].value == "192.0.2.10"
