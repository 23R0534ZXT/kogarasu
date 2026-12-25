"""Runtime Word layouts are applied to regenerated case content."""

from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

from fireblade.core.case_workspace import empty
from fireblade.web import client_documents, incident_documents


def _bytes(document):
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _xml(payload):
    with ZipFile(BytesIO(payload)) as package:
        return b"".join(package.read(name) for name in package.namelist())


def test_filled_layout_exports_only_current_report_data():
    model = Document()
    model.sections[0].left_margin = Mm(17)
    model.sections[0].header.paragraphs[0].text = "Previous case letterhead"
    model.core_properties.author = "Previous case author"
    model.part.relate_to("https://example.invalid/previous-case", RT.HYPERLINK, is_external=True)
    style = model.styles.add_style("Previous case custom style", WD_STYLE_TYPE.PARAGRAPH)
    style.font.size = Pt(24)
    style.font.color.rgb = RGBColor.from_string("246865")
    style.element.rPr.color.set(qn("w:unexpected"), "Previous case hidden in a style")
    title = model.add_paragraph(style=style)
    title.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    title.add_run("{{")
    title.add_run("title}}")
    model.add_paragraph("Previous case description")
    heading = model.add_heading("Résumé exécutif", 1)
    heading.runs[0].font.size = Pt(21)
    model.add_paragraph("Previous case finding")
    contents = client_documents.report("New exercise", empty(), [], [], language="en")

    rendered = client_documents.word(contents, "New exercise", template=_bytes(model))
    result = Document(BytesIO(rendered))
    paragraphs = {p.text: p for p in result.paragraphs}
    assert result.sections[0].left_margin == model.sections[0].left_margin
    assert paragraphs["New exercise"].alignment == WD_ALIGN_PARAGRAPH.RIGHT
    assert paragraphs["New exercise"].runs[0].font.size == Pt(24)
    assert paragraphs["Executive summary"].runs[0].font.size == Pt(21)
    assert "No analyst assessment has been recorded" in result.element.xml
    assert b"Previous case" not in _xml(rendered)
    assert b"example.invalid" not in _xml(rendered)


def test_template_section_geometry_and_table_width_follow_recognized_heading():
    model = Document()
    model.sections[0].top_margin = Mm(18)
    model.add_heading("À propos de l’équipe d’investigation", 1)
    table = model.add_table(rows=2, cols=2)
    table.columns[0].width, table.columns[1].width = Mm(39), Mm(103)
    table.rows[0].cells[0].text = "Fonction"
    table.rows[0].cells[1].text = "Nom"
    table.rows[1].cells[0].text = "Old table label"
    table.rows[1].cells[1].text = "Old table value"
    model.add_section()
    model.sections[1].top_margin = Mm(29)
    model.add_heading("Résumé exécutif", 1)
    markup = client_documents.report(
        "Exercise", empty(), [], [], language="en", analyst="Training analyst"
    )

    result = Document(BytesIO(client_documents.word(markup, "Exercise", template=_bytes(model))))
    assert [s.top_margin for s in result.sections] == [s.top_margin for s in model.sections]
    assert [round(c.width.mm) for c in result.tables[0].columns] == [39, 103]
    assert result.tables[0].cell(0, 0).text == "Role"
    assert result.tables[0].cell(1, 0).text == "Investigator"
    assert "Old table" not in result.element.xml


def test_intake_uses_labeled_table_cells_and_drops_sample_values():
    model = Document()
    model.add_paragraph("Formulaire de réponse à incident", style="Title")
    table = model.add_table(rows=2, cols=2)
    table.columns[0].width, table.columns[1].width = Mm(42), Mm(100)
    table.cell(0, 0).text = "Organisation"
    table.cell(0, 1).text = "Earlier case organization"
    table.cell(1, 0).text = "Contact"
    table.cell(1, 1).text = "Earlier case contact"
    data = empty()
    data["client"].update(name="Current organization", contact="Current contact")

    payload = incident_documents.intake("Exercise", data, template=_bytes(model))
    result = Document(BytesIO(payload))
    assert [round(c.width.mm) for c in result.tables[0].columns] == [42, 100]
    assert "Current organization" in result.element.xml
    assert "Current contact" in result.element.xml
    assert b"Earlier case" not in _xml(payload)


def test_intake_keeps_all_investigator_context_fields_in_word():
    data = empty()
    data["incident_context"] = {
        key: f"Context field {key}" for key in incident_documents.FIELDS if key != "discovered"
    }
    simple = Document()
    simple.add_heading("Formulaire de réponse à incident", level=1)
    reference = Document()
    reference.add_paragraph("Formulaire de réponse à incident", style="Title")
    for columns, label in zip(
        (4, 4, 2, 4, 2, 3, 3, 3),
        (
            "Récapitulatif",
            "Contacts",
            "Objectifs",
            "Description de l’incident",
            "Périmètre",
            "Liste des actifs suspects",
            "Chronologie",
            "Description des informations disponibles",
        ),
        strict=True,
    ):
        reference.add_table(rows=2, cols=columns).cell(0, 0).text = label
    for template in (None, _bytes(simple), _bytes(reference)):
        rendered = Document(BytesIO(incident_documents.intake("Exercise", data, template=template)))
        for value in data["incident_context"].values():
            assert value in rendered.element.xml


def test_destruction_uses_template_geometry_with_current_record():
    model = Document()
    model.sections[0].bottom_margin = Mm(14)
    model.add_paragraph("Previous disposal", style="Title")
    model.add_heading("Signature", level=1)
    table = model.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Date"
    table.cell(0, 1).text = "2001-01-01"
    record = {
        "id": "current-disposal",
        "method": "quick",
        "operator": "Current examiner",
        "files": [{"relative": "current.bin", "deleted": True}],
    }

    payload = incident_documents.destruction(record, {}, {}, template=_bytes(model))
    result = Document(BytesIO(payload))
    assert result.sections[0].bottom_margin == model.sections[0].bottom_margin
    assert "Current examiner" in result.element.xml
    assert "current-disposal" in result.element.xml
    assert "current.bin" in result.element.xml
    assert b"Previous disposal" not in _xml(payload)
    assert b"2001-01-01" not in _xml(payload)


def test_technical_word_writes_current_sections_tables_and_subject():
    model = Document()
    model.add_paragraph("{{title}}", style="Title").runs[0].font.color.rgb = RGBColor.from_string(
        "135782"
    )
    markup = (
        "<html><body><h1>Technical analysis</h1><h2>Reviewed artifacts</h2>"
        "<table><tr><th>Observation</th></tr><tr><td>Recorded</td><td>Log 15</td></tr>"
        "</table></body></html>"
    )
    payload = client_documents.word(
        markup, "Technical analysis", subject="Investigation report", template=_bytes(model)
    )
    document = Document(BytesIO(payload))
    assert document.core_properties.subject == "Investigation report"
    assert str(document.paragraphs[0].runs[0].font.color.rgb) == "135782"
    assert document.tables[0].cell(1, 1).text == "Log 15"
