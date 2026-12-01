"""Editable incident intake and destruction records derived from case facts."""

from io import BytesIO
from os import environ

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FIELDS = {
    "discovered": "Discovery time (ISO date/time)",
    "severity": "Severity",
    "incident_type": "Type",
    "description": "What happened?",
    "objectives": "Investigation objectives",
    "impact": "Affected assets and business impact",
    "containment": "Containment already performed",
    "requested": "Evidence to acquire",
    "infrastructure": "Infrastructure and exposure",
    "assessment": "Overall findings and supporting evidence",
    "first_trace": "First confirmed trace and evidence source",
    "last_trace": "Last confirmed trace and evidence source",
    "confidentiality": "Confidentiality impact and evidence",
    "availability": "Availability impact and evidence",
    "integrity": "Integrity impact and evidence",
    "directory_analysis": "Active Directory analysis and evidence",
    "firewall_analysis": "Firewall analysis and evidence",
    "tool_analysis": "Offensive tool analysis and evidence",
    "static_analysis": "Static analysis and evidence",
    "dynamic_analysis": "Dynamic analysis and evidence",
    "limitations": "Investigation limitations",
    "recommendations": "General recommendations",
    "prevention": "Prevention measures",
}


def document(title, setting):
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError

    path = environ.get(setting)
    try:
        doc = Document(path) if path else Document()
    except PackageNotFoundError as exc:
        raise ValueError(
            f"The template configured by {setting} is unavailable or invalid."
        ) from exc
    if path:
        doc.element.body.clear_content()
    doc.core_properties.title = title
    doc.add_paragraph(title, style="Title" if "Title" in doc.styles else None)
    return doc


def heading(doc, label):
    doc.add_paragraph(label, style="Heading 1" if "Heading 1" in doc.styles else None)


def table(doc, rows):
    from re import compile

    illegal = compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f]")

    grid = doc.add_table(rows=0, cols=len(rows[0]))
    if "Table Grid" in doc.styles:
        grid.style = "Table Grid"
    for row in rows:
        for cell, value in zip(grid.add_row().cells, row, strict=True):
            cell.text = illegal.sub("", str(value if value is not None else ""))


def serialize(doc, *, subject=""):
    # Word keeps sample hyperlinks, screenshots, custom properties and cached
    # thumbnails in separate package parts even after their body nodes are removed.
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml.ns import qn

    ids = {
        value
        for node in doc.element.iter()
        for key, value in node.attrib.items()
        if key in (qn("r:id"), qn("r:embed"), qn("r:link"))
    }
    for key, rel in list(doc.part.rels.items()):
        if rel.reltype in (RT.CUSTOM_XML, RT.COMMENTS, RT.ENDNOTES, RT.FOOTNOTES) or (
            rel.reltype in (RT.HEADER, RT.FOOTER, RT.IMAGE, RT.HYPERLINK, RT.OLE_OBJECT)
            and key not in ids
        ):
            del doc.part.rels[key]
    for key, rel in list(doc.part.package.rels.items()):
        if rel.reltype in (RT.THUMBNAIL, RT.CUSTOM_PROPERTIES, RT.EXTENDED_PROPERTIES):
            del doc.part.package.rels[key]
    for prop in (
        "comments",
        "category",
        "keywords",
        "last_modified_by",
        "identifier",
        "content_status",
    ):
        setattr(doc.core_properties, prop, "")
    doc.core_properties.author = "Kogarasu"
    doc.core_properties.subject = subject
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def intake(name, data):
    from fireblade.web.tracking import event_summary, selected_events

    doc = document("Formulaire de réponse à incident", "FIREBLADE_IR_TEMPLATE")
    doc.add_paragraph(name)
    client = data["client"]
    context = data.get("incident_context", {})
    for title, rows in (
        (
            "Récapitulatif et contacts",
            [
                ("Organisation", client.get("name")),
                ("Référence", client.get("reference")),
                ("Contact", client.get("contact")),
                ("Date de découverte", context.get("discovered")),
                ("Type d’incident", context.get("incident_type")),
                ("Sévérité", context.get("severity")),
            ],
        ),
        (
            "Description, objectifs et périmètre",
            [
                ("Description", context.get("description")),
                ("Objectifs", context.get("objectives")),
                ("Impact", context.get("impact")),
                ("Endiguement", context.get("containment")),
                ("Infrastructure", context.get("infrastructure")),
                ("Éléments à récupérer", context.get("requested")),
            ],
        ),
        (
            "Liste des actifs suspects",
            [("Actif", "Type", "Observations")]
            + [(e["label"], e["kind"], e.get("notes")) for e in data["entities"]],
        ),
        (
            "Chronologie",
            [("Date et heure", "Machine", "Description")]
            + [(e["time"], e["machine"], event_summary(e)) for e in selected_events(data)],
        ),
    ):
        heading(doc, title)
        table(doc, rows)
    return serialize(doc)


def certificate_tables(record, client, *, french):
    """Five reference form tables. Only the erasure log establishes a result."""

    def tr(en, fr):
        return fr if french else en

    missing = tr("Not recorded", "Non renseigné")
    files = record["files"]
    removed = sum(bool(f.get("deleted")) for f in files)
    verified = sum(bool(f.get("deleted") and f.get("verified")) for f in files)
    photos = (
        tr("See photo annex", "Voir annexe photographique")
        if record.get("attachments")
        else missing
    )
    columns = ("Type", tr("Serial number", "Numéro de série"), tr("Quantity", "Quantité"), "Photo")
    return [
        [
            (tr("Document reference", "REFERENCE DU DOCUMENT"),),
            (
                tr("Document reference", "Référence du document"),
                record["id"],
                tr("Document version", "Version du document"),
                "V1.0",
            ),
            (
                tr("Project code", "Code projet"),
                client.get("reference") or record.get("case_id") or missing,
                "Client",
                client.get("name") or missing,
            ),
            (tr("Assignment", "Mission"), record.get("case_name") or missing),
        ],
        [
            (tr("Items scheduled for destruction", "DETAILS DES ELEMENTS A DETRUIRE"),),
            columns,
            (tr("Case files", "Fichiers du dossier"), missing, len(files), photos),
        ],
        [
            (tr("Destruction operations performed", "DESTRUCTIONS REALISEES"),),
            columns,
            (tr("Verified and removed", "Vérifié et supprimé"), missing, verified, photos),
            (
                tr("Removed without verified overwrite", "Supprimé sans réécriture")
                if record["method"] == "quick"
                else tr("Removed without verification", "Supprimé sans vérification"),
                missing,
                removed - verified,
                photos,
            ),
        ],
        [
            (tr("Operation details", "DETAILS DES OPERATIONS DE DESTRUCTIONS"),),
            (tr("Method", "Méthode"), record.get("label") or record["method"]),
            ("Passes", record.get("passes", missing)),
            (tr("Status", "Statut"), record.get("status", missing)),
            (tr("Files remaining", "Fichiers restants"), len(files) - removed),
            (
                tr("Start / finish (UTC)", "Début / fin (UTC)"),
                f"{record.get('started') or missing} / {record.get('finished') or missing}",
            ),
            (tr("Reason", "Motif"), record.get("reason") or missing),
            (tr("Witness", "Témoin"), record.get("witness") or missing),
            (tr("Limitations", "Limites"), record.get("limitations") or missing),
        ],
        [
            (tr("Signatures", "SIGNATURE"),),
            ("CLIENT", tr("INVESTIGATION TEAM", "ÉQUIPE D’INVESTIGATION")),
            (
                tr("Digital signature", "Signature digitale"),
                "",
                tr("Digital signature", "Signature digitale"),
                "",
            ),
            (
                tr("Name", "Nom"),
                client.get("contact") or missing,
                tr("Name", "Nom"),
                record.get("operator") or missing,
            ),
            (tr("Position", "Fonction"), "", tr("Position", "Fonction"), ""),
            (tr("Location", "Lieu"), "", tr("Location", "Lieu"), ""),
            ("Date", "", "Date", ""),
        ],
    ]


def certificate_template():
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.opc.exceptions import PackageNotFoundError
    from docx.shared import Mm, Pt, RGBColor

    path = environ.get("FIREBLADE_DESTRUCTION_TEMPLATE")
    try:
        doc = Document(path) if path else Document()
    except PackageNotFoundError as exc:
        raise ValueError("The configured destruction template is unavailable or invalid.") from exc
    if path and (
        [len(grid.columns) for grid in doc.tables] != [4, 4, 4, 2, 4]
        or any(len(grid.rows) < 2 for grid in doc.tables)
    ):
        raise ValueError("The destruction template must contain its five reference form tables.")
    if not path:
        page = doc.sections[0]
        page.page_width, page.page_height = Mm(210), Mm(297)
        page.left_margin = page.right_margin = Mm(15)
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Mm(62)
        run = p.add_run("Procès-verbal de destruction des données")
        run.font.size = Pt(34)
        run.bold = True
        run.font.color.rgb = RGBColor.from_string("DD5800")
        doc.add_page_break()
    doc.core_properties.title = "Procès-verbal de destruction des données"
    return doc


def fill_certificate(doc, forms):
    """Fill physical cells, keeping the reference form's merges, row heights and margins."""
    import re

    existing = doc.tables
    for index, rows in enumerate(forms):
        cols = max(map(len, rows))
        if existing:
            grid = existing[index]
            if len(grid.columns) != cols or len(grid.rows) < 2:
                raise ValueError("Unexpected table structure in the destruction template.")
        else:
            if index in (3, 4):
                doc.add_page_break()
            grid = doc.add_table(rows=0, cols=cols)
            grid.style = "Table Grid"
        while len(grid.rows) < len(rows):
            grid.add_row()
        for i, row in enumerate(grid.rows):
            values = rows[i] if i < len(rows) else ()
            if not existing and len(values) == 1:
                row.cells[0].merge(row.cells[-1])
            elif not existing and index == 0 and i == 3:
                row.cells[1].merge(row.cells[-1])
            elif not existing and index == 4 and i == 1:
                row.cells[0].merge(row.cells[1])
                row.cells[2].merge(row.cells[3])
            cells = list({cell._tc: cell for cell in row.cells}.values())
            for col, cell in enumerate(cells):
                if existing and index == 4 and i == 1 and col == 1:
                    # The mounted blank form names its signing organization.
                    continue
                label = str(values[col]) if col < len(values) else ""
                p = cell.paragraphs[0]
                # Preserve typographic properties of the blank form and clear any sample values.
                for other in cell.paragraphs[1:]:
                    cell._tc.remove(other._p)
                runs = p.runs
                if runs:
                    for run in runs[1:]:
                        p._p.remove(run._r)
                    run = runs[0]
                else:
                    run = p.add_run()
                run.text = re.sub(r"[\x00-\x08\x0b-\x0c\x0e-\x1f]", "", label)
                if not existing and i == 0:
                    run.bold = True
        if not existing:
            doc.add_paragraph()


def destruction(record, client, images, *, doc=None):
    from docx.shared import Inches

    if doc is None:
        doc = certificate_template()
    fill_certificate(doc, certificate_tables(record, client, french=True))
    doc.add_page_break()
    heading(doc, "Annexe · Journal des fichiers")
    table(
        doc,
        [("Élément", "Octets", "Résultat", "SHA-256 avant / après")]
        + [
            (
                item.get("relative") or item.get("path"),
                item.get("size"),
                "Vérifié et supprimé"
                if item.get("verified") and item.get("deleted")
                else "Supprimé sans réécriture"
                if item.get("deleted")
                else item.get("error") or item.get("state"),
                f"{item.get('sha256_before') or '—'} / {item.get('sha256_after') or '—'}",
            )
            for item in record["files"]
        ],
    )
    if images:
        from docx.image.exceptions import UnrecognizedImageError

        heading(doc, "Annexes photographiques")
        for item in record.get("attachments", []):
            digest = item.get("sha256")
            if digest in images:
                doc.add_paragraph(f"{item.get('caption') or item.get('name')} · SHA-256 {digest}")
                try:
                    doc.add_picture(BytesIO(images[digest]), width=Inches(4.5))
                except UnrecognizedImageError:
                    doc.add_paragraph("Photographie disponible dans le procès-verbal HTML.")
    return serialize(doc)


def destruction_writer(certificate, reported, folder):
    """Prepare Word export before erasure, preserving the verified HTML on export error."""
    from fireblade.core.case_workspace import load

    client = load(folder)["client"]
    template = certificate_template()
    word = certificate.with_suffix(".docx")

    def write(record, images):
        from html import escape
        from uuid import uuid4

        from fireblade.core.destruction_certificate import write as write_html

        temporary = word.with_name(f".{word.name}.{uuid4().hex}.partial")
        try:
            if certificate.is_file():
                # Insert the model's five form tables before the engine's verified file and photo annex.
                original = certificate.read_text(encoding="utf-8")
                form = []
                for rows in certificate_tables(record, client, french=False):
                    width = max(map(len, rows))
                    form.append(
                        f'<table><thead><tr><th colspan="{width}">{escape(rows[0][0])}</th></tr></thead><tbody>'
                    )
                    for row in rows[1:]:
                        form.append(
                            "<tr>"
                            + "".join("<td>" + escape(str(v)) + "</td>" for v in row)
                            + "</tr>"
                        )
                    form.append("</tbody></table>")
                start = original.index("</h1>") + len("</h1>")
                annex = original.index("<h2>", start)
                signature = original.index("<h2>5. Signatures</h2>", annex)
                footer = original.index("<hr>", signature)
                write_html(
                    certificate,
                    {
                        "html": original[:start]
                        + "".join(form)
                        + original[annex:signature]
                        + original[footer:]
                    },
                )
            temporary.write_bytes(destruction(record, client, images, doc=template))
            temporary.replace(word)
            record["certificate_word"] = str(reported.with_suffix(".docx"))
        except Exception as exc:  # The verified HTML record has already been written.
            record["certificate_word_error"] = str(exc)
        finally:
            temporary.unlink(missing_ok=True)

    return write
