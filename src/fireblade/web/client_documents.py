"""Client investigation report, from attributed case records in the chosen language."""

from collections import defaultdict
from copy import deepcopy
from datetime import UTC, datetime
from html import escape
from os import environ
from pathlib import Path
from unicodedata import normalize

from fireblade.core.client_report import _Parts
from fireblade.core.model_texts import (
    ACTION_TYPE_LABELS,
    ENTITY_LABELS,
    IOC_STATUS_LABELS,
    OWNER_LABELS,
    PRIORITY_LABELS,
    STATUS_LABELS,
)
from fireblade.core.paths import evidence_name
from fireblade.web import tracking


def section_key(label):
    plain = normalize("NFKD", label).encode("ascii", "ignore").decode().casefold()
    if plain.startswith(("a propos de lequipe", "a propos de l'equipe")):
        return "team"
    if plain.startswith("annexe "):
        return plain[:8]
    return "".join(ch for ch in plain if ch.isalnum())


def report(
    case_name,
    data,
    events,
    evidence,
    *,
    language,
    title="",
    analyst="",
    description="",
    documents=(),
    findings=(),
    incidents=(),
    coverage=None,
    anonymous=False,
):
    if language not in ("en", "fr"):
        raise ValueError("Choose English or French for the report.")

    def tr(en, fr):
        return en if language == "en" else fr

    missing = tr(
        "Not found — complete after verification.", "Non trouvé — à compléter après vérification."
    )

    def text(value):
        return escape(str(value if value is not None and value != "" else missing))

    def paragraph(value):
        body.append(f"<p>{text(value)}</p>")

    def table(headers, rows):
        if not rows:
            rows = [(None,) * len(headers)]
        body.append(
            "<table><thead><tr>"
            + "".join(f"<th>{text(col)}</th>" for col in headers)
            + "</tr></thead><tbody>"
        )
        for row in rows:
            body.append("<tr>" + "".join(f"<td>{text(value)}</td>" for value in row) + "</tr>")
        body.append("</tbody></table>")

    def heading(en, fr, level=3):
        label = text(tr(en, fr))
        contents.append((level, label))
        body.append(f'<h{level} data-section="{section_key(fr)}">{label}</h{level}>')

    body = _Parts()
    contents = []
    client, mission = data["client"], data["engagement"]
    context = data.get("incident_context", {})
    actions, _timeline, collected, _indicators, hosts, accounts = tracking.tables(
        data, events, evidence
    )
    time_label = tr("Date and time", "Date et heure")
    source_label = tr("Evidence source", "Source de l’information")
    observation_headers = (
        time_label,
        tr("Host", "Machine"),
        "Description",
        source_label,
        tr("Assessment", "Évaluation"),
    )

    def code(value, labels):
        return labels.get(value, value) if language == "fr" else value.replace("_", " ")

    assessment_labels = {
        "open": "Ouvert",
        "confirmed": "Confirmé",
        "false_positive": "Faux positif",
        "supports": "En faveur",
        "contradicts": "Contredit",
        "supported": "Étayée",
        "refuted": "Réfutée",
        "inconclusive": "Indéterminée",
        **PRIORITY_LABELS,
    }

    def observation(event):
        origin = event["origin"]
        row = origin.get("line")
        source = " · ".join(
            filter(
                None,
                (
                    origin.get("file"),
                    origin.get("artifact"),
                    f"{tr('row', 'ligne')} {row}" if row is not None else "",
                    origin.get("column"),
                ),
            )
        )
        assessment = " · ".join(
            filter(
                None,
                (
                    code(event["verdict"], assessment_labels),
                    tr("Interest", "Intérêt") + " — " + code(event["level"], assessment_labels),
                    tr("Confidence", "Confiance")
                    + " — "
                    + code(event["confidence"], assessment_labels),
                    ", ".join(event["tags"]),
                    event.get("comment"),
                ),
            )
        )
        summary = tracking.event_summary(event)
        if language == "fr" and event["kind"] == "connection":
            direction = code(
                event["direction"],
                {"inbound": "entrant", "outbound": "sortant", "unknown": "indéterminé"},
            )
            summary = " · ".join(
                filter(
                    None,
                    (
                        event["description"],
                        f"{event['source_ip']} → {event['destination_ip']} ({direction})",
                    ),
                )
            )
        return event["time"], event["machine"], summary, source, assessment

    observation_rows = [observation(e) for e in events]
    action_rows = [
        (
            r[0],
            code(r[1], PRIORITY_LABELS),
            code(r[2], STATUS_LABELS),
            code(r[3], ACTION_TYPE_LABELS),
            a.get("intervenant") or code(a["owner"], OWNER_LABELS),
            r[5],
        )
        for a, r in zip(data["actions"], actions[2], strict=True)
    ]

    by_host = defaultdict(list)
    for row in observation_rows:
        if row[1]:
            by_host[row[1]].append(row)
    for entity in data["entities"]:
        if entity["kind"] == "machine":
            by_host.setdefault(entity.get("hostname") or entity["label"], [])

    heading("About the investigation team", "À propos de l’équipe d’investigation", 2)
    table(
        (tr("Role", "Fonction"), tr("Name", "Nom")),
        [
            (tr("Investigator", "Analyste"), analyst),
            (tr("Case lead", "Responsable de la mission"), mission.get("lead")),
            (tr("Client contact", "Contact client"), client.get("contact")),
        ],
    )
    heading("Executive summary", "Résumé exécutif", 2)
    heading("About this report", "À propos de ce rapport")
    paragraph(
        description
        or mission.get("notes")
        or tr(
            "This report presents the observations, evidence and actions recorded for the case.",
            "Ce rapport présente les observations, les preuves et les actions consignées au dossier.",
        )
    )
    heading("About the intrusion", "À propos de l’intrusion")
    paragraph(context.get("description"))
    field, value = tr("Field", "Champ"), tr("Recorded value", "Valeur consignée")
    table(
        (field, value),
        [
            (tr("Discovery time", "Date de découverte"), context.get("discovered")),
            (tr("Incident type", "Type d’incident"), context.get("incident_type")),
            (tr("Severity", "Sévérité"), context.get("severity")),
        ],
    )
    heading("Investigation objectives", "Objectifs des investigations")
    paragraph(context.get("objectives"))
    heading("Overall findings", "Constats globaux")
    paragraph(context.get("assessment"))
    if findings:
        table(
            (
                tr("Detection rule", "Règle de détection"),
                tr("Host", "Machine"),
                tr("Severity", "Sévérité"),
                tr("Alerts", "Alertes"),
                source_label,
            ),
            [
                (
                    f.title,
                    f.host,
                    code(f.level, assessment_labels),
                    f.count,
                    " · ".join(
                        filter(None, (f.source, f.rule_id, ", ".join(map(str, f.samples[:5]))))
                    ),
                )
                for f in findings
            ],
        )
    confirmed = [
        row
        for event, row in zip(events, observation_rows, strict=True)
        if event["verdict"] == "confirmed"
    ]
    if confirmed:
        table(observation_headers, confirmed)
    selected_sources = {
        event["id"]: row[3] for event, row in zip(events, observation_rows, strict=True)
    }
    for hypothesis in data.get("hypotheses", []):
        cited = [
            (code(link["stance"], assessment_labels), selected_sources[link["event"]])
            for link in hypothesis["links"]
            if link["event"] in selected_sources
        ]
        if cited and len(cited) == len(hypothesis["links"]):
            paragraph(
                hypothesis["question"] + " · " + code(hypothesis["verdict"], assessment_labels)
            )
            if hypothesis["notes"]:
                paragraph(hypothesis["notes"])
            table((tr("Evidence assessment", "Appréciation de la preuve"), source_label), cited)
    heading("General recommendations", "Recommandations générales")
    paragraph(context.get("recommendations"))
    heading("Impact of the attack", "Impact de l’attaque")
    paragraph(context.get("impact"))
    # Compare only reviewed observations with an explicit UTC offset and source.
    # The limits of this selection are not necessarily the beginning or end of the intrusion.
    timed = [
        row
        for row in confirmed
        if row[3] and (stamp := tracking.event_time(row[0])) and stamp.tzinfo
    ]

    def trace(manual, index):
        if context.get(manual):
            return context[manual]
        if timed:
            row = timed[index]
            return (
                tr("Confirmed observation", "Observation confirmée")
                + " · "
                + " · ".join((row[0], row[3]))
            )
        return None

    table(
        (field, value),
        [
            (
                tr("First confirmed trace in scope", "Première trace confirmée du périmètre"),
                trace("first_trace", 0),
            ),
            (
                tr("Last confirmed trace in scope", "Dernière trace confirmée du périmètre"),
                trace("last_trace", -1),
            ),
            (
                tr("Machines marked compromised", "Machines déclarées compromises"),
                len(hosts[2]) or missing,
            ),
            (
                tr("Accounts marked compromised", "Comptes déclarés compromis"),
                len(accounts[2]) or missing,
            ),
            (tr("Confidentiality", "Confidentialité"), context.get("confidentiality")),
            (tr("Availability", "Disponibilité"), context.get("availability")),
            (tr("Integrity", "Intégrité"), context.get("integrity")),
        ],
    )
    heading("MITRE ATT&CK", "MITRE ATT&CK")
    table(
        (
            tr("Tactic", "Tactique"),
            "Technique",
            tr("Detection rule", "Règle de détection"),
            tr("Host", "Machine"),
        ),
        [(f.tactics, f.techniques, f.title, f.host) for f in findings if f.tactics or f.techniques],
    )
    heading("General information", "Informations générales", 2)
    heading("Investigation timeline", "Chronologie de la mission")
    table(
        (field, value),
        [
            (tr("Case", "Dossier"), case_name),
            (tr("Reference", "Référence"), client.get("reference")),
            (tr("Contract", "Contrat"), mission.get("contract")),
            (tr("Start", "Début"), mission.get("start")),
            (tr("End", "Fin"), mission.get("end")),
        ],
    )
    table(
        (
            "Date",
            tr("Priority", "Priorité"),
            tr("Status", "État"),
            "Type",
            tr("Owner", "Intervenant"),
            tr("Details", "Détails"),
        ),
        action_rows,
    )
    heading(
        "Evidence collected for the investigation",
        "Éléments collectés pour la phase d’investigation",
    )
    table(
        (
            "Date",
            tr("Disk", "Disque"),
            tr("Name", "Nom"),
            tr("File", "Fichier"),
            "SHA-256",
            "Type",
            tr("Notes", "Notes"),
        ),
        [
            (
                *row[:6],
                " · ".join(
                    filter(
                        None,
                        (
                            tr("Created", "Créé") + " " + item["created"]
                            if item.get("created")
                            else "",
                            tr("Modified", "Modifié") + " " + item["modified"]
                            if item.get("modified")
                            else "",
                        ),
                    )
                ),
            )
            for item, row in zip(evidence, collected[2], strict=True)
        ],
    )
    if documents:
        table(
            (
                "Source",
                "SHA-256",
                tr("Imported rows", "Lignes importées"),
                tr("Analysis", "Analyse"),
            ),
            [
                (
                    evidence_name(d.source_info.get("path", "")),
                    d.source_info.get("sha256"),
                    d.source_info.get("rows"),
                    Path(d.path).name,
                )
                for d in documents
            ],
        )
    if context.get("requested"):
        paragraph(tr("Evidence requested", "Éléments à récupérer") + " — " + context["requested"])
    heading("Analysis", "Analyses", 2)
    heading("Overview", "Récapitulatif")
    table(observation_headers, observation_rows)
    if incidents:
        table(
            (
                tr("First alert", "Première alerte"),
                tr("Last alert", "Dernière alerte"),
                tr("Alerts", "Alertes"),
            ),
            [(i.start, i.end, i.hits) for i in incidents],
        )
    heading("Equipment analysis", "Analyse des équipements")
    paragraph(context.get("infrastructure"))
    table(
        ("Type", tr("Asset", "Actif"), tr("Host", "Hôte"), "IP", tr("Notes", "Notes")),
        [
            (
                code(e["kind"], ENTITY_LABELS),
                e["label"],
                e.get("hostname"),
                e.get("ip"),
                e.get("notes"),
            )
            for e in data["entities"]
        ],
    )
    for en, fr, key, terms in (
        (
            "Active Directory object analysis",
            "Analyse des objets Active Directory",
            "directory_analysis",
            ("active directory", "ntds"),
        ),
        (
            "Firewall event log analysis",
            "Analyse des journaux d’événements pare-feu",
            "firewall_analysis",
            ("firewall", "pare-feu"),
        ),
        (
            "Offensive tool analysis",
            "Analyse des outils offensifs",
            "tool_analysis",
            ("offensive tool", "outil offensif"),
        ),
    ):
        heading(en, fr)
        related = [
            row
            for event, row in zip(events, observation_rows, strict=True)
            if any(
                term
                in " ".join(
                    (
                        event["origin"].get("artifact") or "",
                        event["origin"].get("file") or "",
                        *event["tags"],
                    )
                ).casefold()
                for term in terms
            )
        ]
        if related:
            table(observation_headers, related)
        if context.get(key) or not related:
            paragraph(context.get(key))
    heading("Static analysis", "Analyse statique", 4)
    paragraph(context.get("static_analysis"))
    heading("Dynamic analysis", "Analyse dynamique", 4)
    paragraph(context.get("dynamic_analysis"))
    heading("Limitations", "Limites", 2)
    paragraph(context.get("limitations"))
    paragraph(
        tr(
            "Times and time zones follow the source records. A detection or temporal association alone does not establish compromise.",
            "Les heures et fuseaux sont ceux des sources. Une détection ou une proximité temporelle ne suffit pas à établir une compromission.",
        )
    )
    if coverage:
        heading("Collection coverage", "Couverture de la collecte", 4)
        paragraph(coverage.get("scope"))
        for item in coverage.get("findings", []):
            if item.get("severity") in ("error", "warning"):
                paragraph(" · ".join(str(item.get(k) or "") for k in ("stage", "path", "reason")))
    heading("Recommendations", "Recommandations", 2)
    heading("Prevention", "Prévention")
    paragraph(context.get("prevention"))
    heading("Remediation", "Remédiation")
    if context.get("containment"):
        paragraph(context["containment"])
    remediation = [
        row
        for row, action in zip(action_rows, data["actions"], strict=True)
        if action["type"] == "remediation"
    ]
    table(
        (
            tr("Priority", "Priorité"),
            tr("Status", "État"),
            tr("Owner", "Intervenant"),
            tr("Action", "Action"),
        ),
        [(row[1], row[2], row[4], row[5]) for row in remediation],
    )
    heading("Annex A · Indicators of compromise", "Annexe A · Indicateurs de compromission", 2)
    table(
        ("Type", tr("Value", "Valeur"), tr("Notes and source", "Commentaire et source")),
        [
            (
                i["kind"],
                i["value"],
                "\n".join(
                    filter(
                        None,
                        (
                            i.get("label"),
                            code(i["status"], IOC_STATUS_LABELS),
                            i.get("source"),
                            *(tracking.origin_text(o) for o in i.get("observations", [])),
                        ),
                    )
                ),
            )
            for i in data["iocs"]
        ],
    )
    heading("Annex B · List of compromised assets", "Annexe B · Liste des éléments compromis", 2)
    table(
        (
            time_label,
            tr("Host", "Machine"),
            "IP",
            tr("Evidence", "Preuve"),
            tr("Acquisition", "Acquisition"),
        ),
        hosts[2],
    )
    table(
        (tr("Account", "Compte"), tr("Rights", "Droits"), "SID", time_label, source_label),
        accounts[2],
    )
    heading(
        "Annex C · Detailed analysis by machine", "Annexe C · Analyses détaillées par machines", 2
    )
    if not by_host:
        paragraph(missing)
    for host, rows in sorted(by_host.items()):
        body.append(f"<h3>{text(host)}</h3>")
        table(observation_headers, rows)
    if data.get("destruction"):
        heading("Disposition of evidence", "Devenir des preuves")
        table(
            ("Date", tr("Method", "Méthode"), tr("Status", "Statut"), tr("Operator", "Opérateur")),
            [
                (r.get("started"), r.get("method"), r.get("status"), r.get("operator"))
                for r in data["destruction"]
            ],
        )

    report_type = tr("Investigation report", "Rapport d’investigation")
    title = title or case_name
    confidentiality = tr("CONFIDENTIAL", "CONFIDENTIEL")
    toc = "".join(
        f'<p class="level-{level}">{label}</p>' for level, label in contents if level <= 3
    )
    out = _Parts()
    layout = ' data-layout="anonymous"' if anonymous else ""
    out.append(
        f'<!doctype html><html{layout} lang="{language}"><head><meta charset="utf-8"><title>{text(title)}</title><style>{STYLE}</style></head><body>'
    )
    out.append(
        f'<section class="cover"><h1>{report_type}</h1><p>{text(title)}</p><p>{text(client.get("name"))}</p><p>{datetime.now(UTC):%Y-%m-%d}</p><p class="confidential">{confidentiality}</p></section>'
    )
    out.append(
        f'<div class="page-break"></div><h2>{tr("Contents", "Sommaire")}</h2>{toc}<div class="page-break"></div>'
    )
    out.append("".join(body))
    out.append("</body></html>")
    return "".join(out)


STYLE = """
@page{size:A4;margin:25mm}body{max-width:178mm;margin:20mm auto;color:#222;font:11pt Arial,sans-serif}
.cover{padding:65mm 0 12mm 17mm}.cover h1{color:#db5800;font-size:26pt;margin-bottom:4mm}
.cover p{font-size:16pt}.cover .confidential{margin-top:76mm;text-align:center;color:#944500;font-size:9pt}
h2{color:#a64400;margin:9mm 0 3mm;font-size:16pt}h3{font-size:13pt}h4{font-size:11pt}
h2,h3,h4{break-after:avoid}.level-2{font-weight:bold}.level-3{margin:1mm 0 1mm 8mm}
table{width:100%;border-collapse:collapse;table-layout:fixed}td,th{border:1px solid #bbb;padding:4px;
vertical-align:top;overflow-wrap:anywhere;white-space:pre-wrap}th{background:#eee;text-align:left}
@media print{body{margin:0}.page-break{break-before:page}.cover{padding-top:75mm}}
"""


def word(markup, title, *, subject="Client report"):
    """Render the reviewed text, retaining the mounted model's typography and cover."""
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.shared import Mm, Pt, RGBColor
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    from fireblade.web.pdf import _Blocks

    clean = ILLEGAL_CHARACTERS_RE.sub
    # Private letterhead can identify an organization through pictures, linked parts,
    # split header runs or document properties that are absent from the reviewed text.
    anonymous = markup.startswith('<!doctype html><html data-layout="anonymous"')
    path = None if anonymous else environ.get("FIREBLADE_REPORT_TEMPLATE")
    doc = Document(path) if path else Document()
    if path:
        from fireblade.web.report_master import populate

        if populate(doc, markup):
            from fireblade.web.incident_documents import serialize

            doc.core_properties.title = clean("", title)
            return serialize(doc, subject=subject)
    cover = next(
        (p for p in doc.paragraphs if p.text.strip().casefold() == "rapport d’investigation"), None
    )
    cover_format = deepcopy(cover._p.pPr) if cover is not None else None
    cover_font = (
        next(
            (deepcopy(r._r.rPr) for r in cover.runs if r.text.strip() and r._r.rPr is not None),
            None,
        )
        if cover is not None
        else None
    )
    table_style = doc.tables[0].style if doc.tables else "Table Grid"
    section = deepcopy(doc.sections[0]._sectPr)
    doc.element.body.clear_content()
    doc.element.body.replace(doc.element.body.sectPr, section)
    if not path:
        page = doc.sections[0]
        page.page_width, page.page_height = Mm(210), Mm(297)
        page.left_margin = page.right_margin = page.top_margin = page.bottom_margin = Mm(25)
        doc.styles["Normal"].font.name = "Arial"
        doc.styles["Normal"].font.size = Pt(11)
    doc.core_properties.title = clean("", title)
    doc.core_properties.author = "Kogarasu"
    doc.core_properties.last_modified_by = "Kogarasu"
    parser = _Blocks()
    parser.feed(markup)
    parser.close()
    for kind, value in parser.blocks:
        if kind == "page-break":
            doc.add_page_break()
        elif kind == "h1":
            p = doc.add_paragraph(style="Title" if "Title" in doc.styles else None)
            if cover_format is not None:
                p._p.replace(p._p.get_or_add_pPr(), cover_format)
            else:
                p.paragraph_format.space_before = Mm(64)
            run = p.add_run(clean("", value))
            if cover_font is not None:
                run._r.insert(0, cover_font)
            else:
                run.font.color.rgb = RGBColor.from_string("C95100")
        elif kind.startswith("h"):
            doc.add_heading(clean("", value), level=int(kind[1]) - 1)
        elif kind == "table":
            grid = doc.add_table(rows=0, cols=len(value[0]))
            grid.style = table_style
            for row in value:
                added = grid.add_row()
                if all(cell[1] for cell in row):
                    added._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                for cell, (label, bold, _width) in zip(added.cells, row, strict=True):
                    cell.paragraphs[0].add_run(clean("", label)).bold = bold
        else:
            doc.add_paragraph(clean("", value))
    from fireblade.web.incident_documents import serialize

    return serialize(doc, subject=subject)


def pdf(markup, title, target):
    """Render the same editable document, with its section layout and Unicode fonts."""
    import shutil
    import subprocess
    from tempfile import TemporaryDirectory

    writer = shutil.which("soffice") or shutil.which("libreoffice")
    if not writer:
        raise ValueError("Install LibreOffice Writer to generate client PDFs.")
    with TemporaryDirectory(prefix=".client-pdf-", dir=target.parent) as tmp:
        folder = Path(tmp).resolve()
        source = folder / "report.docx"
        source.write_bytes(word(markup, title))
        try:
            result = subprocess.run(
                [
                    writer,
                    "-env:UserInstallation=" + (folder / "profile").as_uri(),
                    "--headless",
                    "--convert-to",
                    'pdf:writer_pdf_Export:{"SelectPdfVersion":{"type":"long","value":"1"}}',
                    "--outdir",
                    str(folder),
                    str(source),
                ],
                capture_output=True,
                timeout=180,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("The PDF renderer timed out. The HTML report is available.") from exc
        rendered = folder / "report.pdf"
        if result.returncode or not rendered.is_file():
            raise ValueError("LibreOffice could not render the client PDF.")
        rendered.replace(target)
