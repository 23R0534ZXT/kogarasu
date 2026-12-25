"""Editable incident intake and destruction records derived from case facts."""

from io import BytesIO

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


def heading(doc, label):
    doc.add_paragraph(label, style="Heading 1" if "Heading 1" in doc.styles else None)


def table(doc, rows):
    from fireblade.web.word_templates import clean

    grid = doc.add_table(rows=0, cols=len(rows[0]))
    if "Table Grid" in doc.styles:
        grid.style = "Table Grid"
    for row in rows:
        for cell, value in zip(grid.add_row().cells, row, strict=True):
            cell.text = clean(value)
    return grid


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


_INTAKE_TITLE = "Formulaire de réponse à incident"
_INTAKE_GROUPS = (
    "Récapitulatif et contacts",
    "Description, objectifs et périmètre",
    "Liste des actifs suspects",
    "Chronologie",
    "Description des informations disponibles",
)
_INTAKE_EVIDENCE = (
    ("Constats", "assessment"),
    ("Première trace confirmée", "first_trace"),
    ("Dernière trace confirmée", "last_trace"),
    ("Confidentialité", "confidentiality"),
    ("Disponibilité", "availability"),
    ("Intégrité", "integrity"),
    ("Analyse Active Directory", "directory_analysis"),
    ("Analyse du pare-feu", "firewall_analysis"),
    ("Analyse des outils offensifs", "tool_analysis"),
    ("Analyse statique", "static_analysis"),
    ("Analyse dynamique", "dynamic_analysis"),
    ("Limites", "limitations"),
    ("Recommandations", "recommendations"),
    ("Mesures de prévention", "prevention"),
)


def intake(name, data, *, template: bytes | None = None, display_timezone="UTC"):
    from docx import Document

    from fireblade.core.timestamps import case_time
    from fireblade.web.tracking import event_summary, selected_events
    from fireblade.web.word_templates import WordLayout, clean

    client = data["client"]
    context = dict(data.get("incident_context", {}))
    context["discovered"] = case_time(context.get("discovered"), display_timezone)
    entities = [(e["label"], e["kind"], e.get("notes")) for e in data["entities"]]
    events = [
        (case_time(e["time"], display_timezone), e["machine"], event_summary(e))
        for e in selected_events(data)
    ]
    groups = (
        [
            ("Organisation", client.get("name")),
            ("Référence", client.get("reference")),
            ("Contact", client.get("contact")),
            ("Date de découverte", context.get("discovered")),
            ("Type d’incident", context.get("incident_type")),
            ("Sévérité", context.get("severity")),
        ],
        [
            ("Description", context.get("description")),
            ("Objectifs", context.get("objectives")),
            ("Impact", context.get("impact")),
            ("Endiguement", context.get("containment")),
            ("Infrastructure", context.get("infrastructure")),
            ("Éléments à récupérer", context.get("requested")),
        ],
        [("Actif", "Type", "Observations"), *entities],
        [("Date et heure", "Machine", "Description"), *events],
        [(label, context.get(key)) for label, key in _INTAKE_EVIDENCE],
    )
    if template is None:
        doc = Document()
        doc.add_paragraph(_INTAKE_TITLE, style="Title")
        doc.add_paragraph(clean(name))
        for label, rows in zip(_INTAKE_GROUPS, groups, strict=True):
            heading(doc, label)
            table(doc, rows)
    else:
        aliases = {title: title for title in _INTAKE_GROUPS}
        aliases.update(
            {
                _INTAKE_TITLE: "document_type",
                "document_type": "document_type",
                "title": "case_name",
                "case_name": "case_name",
                "Récapitulatif": _INTAKE_GROUPS[0],
                "Contacts": _INTAKE_GROUPS[0],
                "Description": _INTAKE_GROUPS[1],
            }
        )
        model = WordLayout(template, aliases)
        doc = model.doc
        model.paragraph(_INTAKE_TITLE, role="document_type", style="Title", cover_index=0)
        model.paragraph(name, role="case_name", cover_index=1)
        reference = model.reference_tables(
            (4, 4, 2, 4, 2, 3, 3, 3), ("Récapitulatif", "Contacts", "Objectifs")
        )
        if reference:
            _reference_intake(model, reference, name, client, context, entities, events)
        else:
            for label, rows in zip(_INTAKE_GROUPS, groups, strict=True):
                model.before(label)
                model.paragraph(label, role=label, style="Heading 1")
                grid = table(doc, rows)
                model.format_table(grid, model.select_table(rows, role=label))
    doc.core_properties.title = _INTAKE_TITLE
    return serialize(doc)


def _reference_intake(model, sources, name, client, context, entities, events):
    """Rebuild the recognizable multi-table intake form with existing case fields."""
    missing = "Non renseigné"
    context = {key: value or missing for key, value in context.items()}

    def field(name):
        return context.get(name, missing)

    forms = [
        [
            ("Récapitulatif",),
            ("Dossier", name, "Date de découverte", field("discovered")),
            ("Type d’incident", field("incident_type"), "Sévérité", field("severity")),
        ],
        [
            ("Contacts",),
            (
                "Nom",
                client.get("contact") or missing,
                "Organisation",
                client.get("name") or missing,
            ),
            ("Référence client", client.get("reference") or missing, "Fonction", missing),
        ],
        [("Objectifs",), ("Objectifs d’investigation", field("objectives"))],
        [
            ("Description de l’incident",),
            ("Description", field("description")),
            ("Date de découverte", field("discovered"), "Type d’incident", field("incident_type")),
            ("Actifs affectés et impact", field("impact")),
            ("Sévérité", field("severity")),
            ("Endiguement", field("containment")),
        ],
        [
            ("Périmètre",),
            ("Infrastructure", field("infrastructure")),
            ("Éléments à récupérer", field("requested")),
        ],
        [("Liste des actifs suspects",), ("Actif", "Type", "Observations"), *entities],
        [("Chronologie",), ("Date et heure", "Machine", "Description"), *events],
        [
            (_INTAKE_GROUPS[-1],),
            *((label, field(key)) for label, key in _INTAKE_EVIDENCE),
        ],
    ]
    model.doc.add_page_break()
    for index, (source, rows, columns) in enumerate(
        zip(sources, forms, (4, 4, 2, 4, 2, 3, 3, 3), strict=True)
    ):
        if index == 6:
            model.doc.add_page_break()
        grid = model.doc.add_table(rows=0, cols=columns)
        grid.style = "Table Grid"
        _fill_form(grid, rows)
        model.format_table(grid, source)
        model.doc.add_paragraph()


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
            *(
                [
                    (
                        tr("Final case volume", "Volume final du dossier"),
                        tr("Removed", "Supprimé")
                        if record["volume_removed"]
                        else tr("Retained", "Conservé"),
                    )
                ]
                if "volume_removed" in record
                else []
            ),
            *(
                (tr(label, french_label), record[key])
                for key, label, french_label in (
                    ("volume_error", "Volume cleanup error", "Erreur de retrait du volume"),
                    ("operation_error", "Operation error", "Erreur de l’opération"),
                    ("journal", "Operation journal", "Journal de l’opération"),
                )
                if record.get(key)
            ),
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


_DESTRUCTION_TITLE = "Procès-verbal de destruction des données"


def certificate_template():
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Mm, Pt, RGBColor

    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Mm(210), Mm(297)
    page.left_margin = page.right_margin = Mm(15)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Mm(62)
    run = p.add_run(_DESTRUCTION_TITLE)
    run.font.size = Pt(34)
    run.bold = True
    run.font.color.rgb = RGBColor.from_string("314763")
    doc.add_page_break()
    return doc


def _fill_form(grid, rows, *, signature=False):
    from fireblade.web.word_templates import clean

    for index, values in enumerate(rows):
        row = grid.add_row()
        if signature and index == 1:
            row.cells[0].merge(row.cells[1])
            row.cells[2].merge(row.cells[3])
        elif len(values) < len(grid.columns):
            row.cells[len(values) - 1].merge(row.cells[-1])
        cells = list({cell._tc: cell for cell in row.cells}.values())
        for cell, label in zip(cells, values, strict=True):
            cell.paragraphs[0].add_run(clean(label)).bold = index == 0


def fill_certificate(doc, forms, model=None):
    """Create the five form tables with geometry from a recognized local model."""
    titles = [rows[0][0] for rows in forms]
    exact = model.reference_tables((4, 4, 4, 2, 4), titles) if model else ()
    for index, rows in enumerate(forms):
        if index in (3, 4):
            doc.add_page_break()
        if model:
            model.before(titles[index], paged=index in (0, 3, 4))
        grid = doc.add_table(rows=0, cols=max(map(len, rows)))
        grid.style = "Table Grid"
        _fill_form(grid, rows, signature=index == 4)
        if model:
            source = exact[index] if exact else model.select_table(rows, role=titles[index])
            model.format_table(grid, source)
        doc.add_paragraph()


def _destruction_layout(template):
    from fireblade.web.word_templates import WordLayout

    aliases = {
        _DESTRUCTION_TITLE: "document_type",
        "document_type": "document_type",
        "titre": "document_type",
        "title": "document_type",
        "case_name": "case_name",
    }
    return WordLayout(template, aliases)


def destruction(record, client, images, *, template: bytes | None = None):
    from docx.shared import Inches

    model = _destruction_layout(template) if template is not None else None
    if model:
        doc = model.doc
        model.paragraph(_DESTRUCTION_TITLE, role="document_type", style="Title", cover_index=0)
        if "case_name" in model.samples:
            model.paragraph(record.get("case_name") or "Non renseigné", role="case_name")
        doc.add_page_break()
    else:
        doc = certificate_template()
    doc.core_properties.title = _DESTRUCTION_TITLE
    fill_certificate(doc, certificate_tables(record, client, french=True), model)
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


def destruction_writer(certificate, reported, folder, *, template: bytes | None = None):
    """Prepare Word export before erasure, preserving the verified HTML on export error."""
    from fireblade.core.case_workspace import load

    client = load(folder)["client"]
    if template is not None:
        _destruction_layout(template)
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
            temporary.write_bytes(destruction(record, client, images, template=template))
            temporary.replace(word)
            record["certificate_word"] = str(reported.with_suffix(".docx"))
        except Exception as exc:  # The verified HTML record has already been written.
            record["certificate_word_error"] = str(exc)
        finally:
            temporary.unlink(missing_ok=True)

    return write
