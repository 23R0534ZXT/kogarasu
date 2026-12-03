"""Client exports use the case facts and the supplied model's sections."""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app


def test_word_drops_template_contacts_and_letterhead():
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    from fireblade.web.client_documents import word

    template = Document()
    template.add_paragraph("Old sample incident")
    template.part.relate_to(
        "mailto:template-contact@example.invalid", RT.HYPERLINK, is_external=True
    )
    template.sections[0].header.paragraphs[0].text = "Synthetic team letterhead"
    template.core_properties.comments = "Old sample incident"
    model = BytesIO()
    template.save(model)
    out = word(
        "<html><body><h1>New report</h1></body></html>", "New report", template=model.getvalue()
    )
    with ZipFile(BytesIO(out)) as package:
        xml = b"".join(
            package.read(name) for name in package.namelist() if name.endswith((".xml", ".rels"))
        )
    assert b"Synthetic team letterhead" not in xml
    assert b"template-contact@" not in xml
    assert b"Old sample incident" not in xml


def test_reference_master_preserves_section_geometry_and_cover():
    from docx.enum.section import WD_SECTION
    from docx.shared import Mm

    from fireblade.core.case_workspace import empty
    from fireblade.web import client_documents

    doc = Document()
    doc.add_paragraph("Rapport d’investigation")
    doc.add_paragraph("Nom de l’alerte")
    doc.add_paragraph("CLIENT")
    doc.add_page_break()
    doc.add_paragraph("Sommaire")
    doc.add_page_break()
    doc.add_heading("Résumé exécutif", 1)
    doc.add_paragraph("Private artificial sample")
    second = doc.add_section(WD_SECTION.NEW_PAGE)
    second.left_margin = Mm(17)
    second.footer.is_linked_to_previous = False
    second.footer.paragraphs[0].text = "Second letterhead"
    second.footer.add_paragraph("Rapport d’investigation")
    doc.add_heading("Analyses", 1)
    template = BytesIO()
    doc.save(template)
    html = client_documents.report("Exercise", empty(), [], [], language="en")
    filled = Document(
        BytesIO(client_documents.word(html, "Exercise", template=template.getvalue()))
    )
    assert len(filled.sections) == 2 and round(filled.sections[1].left_margin.mm) == 17
    assert filled.sections[1].footer.is_linked_to_previous
    text = [p.text for p in filled.paragraphs]
    assert text[:2] == ["Investigation report", "Exercise"]
    assert "Executive summary" in text
    assert "Private artificial sample" not in filled.element.xml


def test_case_report_languages_evidence_and_reviewed_word_export(tmp_path):
    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Exercise")["id"]
    base = f"/api/cases/{case}"
    source = tmp_path / "sample.csv"
    source.write_text("Timestamp,Hostname,Event\n2026-11-02T10:00:00Z,WS-17,Review this record\n")
    with TestClient(create_app(root)) as http:
        http.post(
            base + "/import", json={"source": str(source), "organization": "files"}
        ).raise_for_status()
        http.put(
            base + "/incident-context", json={"objectives": "Determine exposure"}
        ).raise_for_status()
        http.post(
            base + "/tracking/events",
            json={
                "analysis": 0,
                "row": 1,
                "machine": "WS-17",
                "description": "Original observation",
                "verdict": "confirmed",
            },
        ).raise_for_status()
        preview = http.post(
            base + "/client-report",
            json={
                "language": "fr",
                "preview": True,
                "redactions": [{"value": "WS-17", "replacement": "Machine A"}],
            },
        ).json()
        assert 'lang="fr"' in preview["html"]
        for value in (
            "Résumé exécutif",
            "Périmètre et objectifs",
            "Determine exposure",
            "Original observation",
            "sample.csv",
            "Machine A",
            "L’impact métier n’a pas été établi",
        ):
            assert value in preview["html"]
        assert "WS-17" not in preview["html"]
        assert "Analyse des objets Active Directory" not in preview["html"]
        exported = http.post(
            base + "/client-report",
            json={"preview_token": preview["preview_token"], "format": "docx"},
        ).json()
        assert exported["name"].endswith(".docx")
        word = Document(BytesIO(http.get(exported["url"]).content))
        assert "Périmètre et objectifs" in [p.text for p in word.paragraphs]
        assert "WS-17" not in word.element.xml and "Machine A" in word.element.xml
        assert word.sections[0].page_width < word.sections[0].page_height
        # A reviewed client PDF retains non-WinAnsi evidence and the cover layout.
        greek = http.post(base + "/client-report", json={"title": "Δοκιμή", "pdf": True}).json()
        from pypdf import PdfReader

        pdf = PdfReader(BytesIO(http.get(greek["url"]).content))
        assert "Δοκιμή" in pdf.pages[0].extract_text()
        converted = http.post(greek["url"].removesuffix(".pdf") + ".html/pdf").json()
        again = PdfReader(BytesIO(http.get(converted["url"]).content))
        assert "Δοκιμή" in again.pages[0].extract_text()
        english = http.get(base + "/tracking/export/docx?language=en")
        doc = Document(BytesIO(english.content))
        assert "Investigation objectives" in [p.text for p in doc.paragraphs]
        assert "Not found" in doc.element.xml and "Original observation" in doc.element.xml
        assert http.post(base + "/client-report", json={"language": "zz"}).status_code == 400


def test_certificate_uses_template_tables_and_actual_outcomes(tmp_path):
    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Exercise")["id"]
    with TestClient(create_app(root)) as http:
        result = http.post(
            f"/api/cases/{case}/destroy",
            json={"method": "quick", "confirmation": "Exercise", "operator": "Examiner"},
        ).json()
    word = Document(result["certificate_word"])
    titles = [t.cell(0, 0).text for t in word.tables]
    assert titles[:5] == [
        "REFERENCE DU DOCUMENT",
        "DETAILS DES ELEMENTS A DETRUIRE",
        "DESTRUCTIONS REALISEES",
        "DETAILS DES OPERATIONS DE DESTRUCTIONS",
        "SIGNATURE",
    ]
    assert word.tables[1].cell(1, 1).text == "Numéro de série"
    assert "Supprimé sans réécriture" in word.element.xml
    html = Path(result["certificate"]).read_text()
    assert "Items scheduled for destruction" in html and "Destruction operations performed" in html
    assert "Examiner" in html


def test_reviewed_exports_cannot_reintroduce_private_template_letterhead(tmp_path):
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from pypdf import PdfReader

    template = Document()
    footer = template.sections[0].footer
    p = footer.paragraphs[0]
    p.add_run("Example")
    p.add_run("Corp Confidential")
    footer.part.relate_to("https://example.invalid/ExampleCorp", RT.HYPERLINK, is_external=True)
    template.core_properties.keywords = "ExampleCorp"
    payload = BytesIO()
    template.save(payload)
    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Exercise")["id"]
    base = f"/api/cases/{case}/client-report"
    with TestClient(create_app(root)) as http:
        selected = (
            http.post(
                base.removesuffix("/client-report") + "/export-templates/report",
                files={"file": ("model.docx", payload.getvalue())},
            )
            .raise_for_status()
            .json()
        )
        preview = (
            http.post(
                base,
                json={
                    "preview": True,
                    "title": "ExampleCorp exercise",
                    "redactions": [{"value": "ExampleCorp", "replacement": "Client A"}],
                    "template_token": selected["token"],
                },
            )
            .raise_for_status()
            .json()
        )
        token = {"preview_token": preview["preview_token"]}
        assert "ExampleCorp" not in preview["html"]
        word = http.post(base, json={**token, "format": "docx"}).json()
        with ZipFile(BytesIO(http.get(word["url"]).content)) as package:
            xml = b"".join(
                package.read(n) for n in package.namelist() if n.endswith((".xml", ".rels"))
            )
        assert b"ExampleCorp" not in xml and b"example.invalid" not in xml
        assert b"Corp Confidential" not in xml and b"Client A" in xml
        pdf = http.post(base, json={**token, "pdf": True}).json()
        document = PdfReader(BytesIO(http.get(pdf["url"]).content))
        assert "ExampleCorp" not in " ".join(page.extract_text() for page in document.pages)
