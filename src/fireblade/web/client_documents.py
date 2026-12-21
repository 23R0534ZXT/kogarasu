"""Client investigation report, from attributed case records in the chosen language."""

import re
from collections import defaultdict
from datetime import UTC, datetime
from html import escape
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
from fireblade.core.timestamps import case_time
from fireblade.web import tracking
from fireblade.web.word_templates import label_key


def section_key(label):
    plain = normalize("NFKD", label).encode("ascii", "ignore").decode().casefold()
    if plain.startswith(("a propos de lequipe", "a propos de l'equipe")):
        return "team"
    if plain.startswith("annexe "):
        return plain[:8]
    return "".join(ch for ch in plain if ch.isalnum())


class _ClientSections:
    def __init__(self, language):
        self.language = language
        self.body = _Parts()

    def tr(self, english, french):
        return french if self.language == "fr" else english

    def heading(self, english, french, level=2, *, template=None):
        old_en, old_fr = template or (english, french)
        self.body.append(
            f'<h{level} data-section="{section_key(old_fr)}" '
            f'data-section-fr="{label_key(old_fr)}" data-section-en="{label_key(old_en)}">'
            f"{escape(self.tr(english, french))}</h{level}>"
        )

    def paragraph(self, value):
        if value:
            self.body.append(f"<p>{escape(str(value))}</p>")

    def table(self, headers, rows, *, widths=None):
        sizes = widths or [None] * len(headers)
        self.body.append("<table><thead><tr>")
        for label, width in zip(headers, sizes, strict=True):
            style = f' style="width: {width}%"' if width else ""
            self.body.append(f"<th{style}>{escape(label)}</th>")
        self.body.append("</tr></thead><tbody>")
        for row in rows:
            self.body.append("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>")
        self.body.append("</tbody></table>")

    def overflow(self, count, en_one, en_many, fr_one, fr_many):
        if count:
            self.paragraph(
                f"{count} "
                + self.tr(en_one if count == 1 else en_many, fr_one if count == 1 else fr_many)
            )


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
    findings=None,
    incidents=(),
    coverage=None,
    anonymous=False,
    display_timezone="UTC",
    case_information=None,
):
    """Generate client-facing prose from the selected records; raw incident clusters are unused."""
    from fireblade.web import client_report_scope

    info = case_information or {}
    selection = client_report_scope.select(
        data,
        events,
        evidence,
        documents=documents,
        findings=findings,
        archives=info.get("archives", []),
        language=language,
    )
    return render_client_report(
        case_name,
        data,
        selection,
        language=language,
        title=title,
        analyst=analyst,
        description=description,
        coverage=coverage,
        anonymous=anonymous,
        display_timezone=display_timezone,
        case_information=info,
    )


def render_client_report(
    case_name,
    data,
    selection,
    *,
    language,
    title="",
    analyst="",
    description="",
    coverage=None,
    anonymous=False,
    display_timezone="UTC",
    case_information=None,
):
    """Render the same immutable selection used for the preview’s public scope counts."""
    info = case_information or {}
    case_name = info.get("case_name") or case_name
    title = title or case_name
    page = _ClientSections(language)
    tr, heading, paragraph, table = page.tr, page.heading, page.paragraph, page.table
    context = data.get("incident_context", {})
    client, mission = data.get("client", {}), data.get("engagement", {})
    scope, omitted = selection["scope"], selection["omitted"]

    def date(value):
        return case_time(value, display_timezone) if value else "—"

    authors = []
    if info.get("analyst"):
        authors.append((tr("Case analyst", "Analyste du dossier"), info["analyst"]))
    if analyst and analyst != info.get("analyst"):
        label = (
            tr("Report author", "Auteur du rapport")
            if info.get("analyst")
            else tr("Investigator", "Analyste")
        )
        authors.append((label, analyst))
    if mission.get("lead"):
        authors.append((tr("Case lead", "Responsable de la mission"), mission["lead"]))
    if authors:
        heading("About the investigation team", "À propos de l’équipe d’investigation")
        table((tr("Role", "Fonction"), tr("Name", "Nom")), authors, widths=(30, 70))

    heading("Executive summary", "Résumé exécutif")
    if context.get("assessment"):
        heading(
            "Analyst assessment",
            "Évaluation de l’analyste",
            3,
            template=("Overall findings", "Constats globaux"),
        )
        paragraph(context["assessment"])
    else:
        paragraph(
            tr(
                "No analyst assessment has been recorded. The observations alone do not establish compromise.",
                "L’analyste n’a consigné aucune conclusion. Les observations seules ne permettent pas d’établir une compromission.",
            )
        )
    if description:
        heading("About this report", "À propos de ce rapport", 3)
        paragraph(description)
    if scope["confirmed"]:
        count = scope["confirmed"]
        source_count = len({row["source_number"] for row in selection["observations"]})
        paragraph(
            tr(
                f"The chronology presents {count} confirmed observation{'s' if count != 1 else ''} from {source_count} source{'s' if source_count != 1 else ''}. Each entry identifies the row reviewed.",
                f"La chronologie présente {count} observation{'s' if count != 1 else ''} confirmée{'s' if count != 1 else ''} provenant de {source_count} source{'s' if source_count != 1 else ''}. Chaque entrée indique la ligne examinée.",
            )
        )
    else:
        paragraph(
            tr(
                "No confirmed observations with a source row have been recorded for this report.",
                "Aucune observation confirmée et rattachée à une ligne source n’est consignée pour ce rapport.",
            )
        )

    heading(
        "Scope and objectives",
        "Périmètre et objectifs",
        template=("Investigation objectives", "Objectifs des investigations"),
    )
    details = [
        (tr("Case", "Dossier"), case_name),
        (tr("Client", "Client"), client.get("name")),
        (tr("Reference", "Référence"), client.get("reference")),
        (tr("Contract", "Contrat"), mission.get("contract")),
        (
            tr("Reported discovery", "Découverte déclarée"),
            date(context["discovered"]) if context.get("discovered") else "",
        ),
        (
            tr("Engagement start", "Début de mission"),
            date(mission["start"]) if mission.get("start") else "",
        ),
        (
            tr("Engagement end", "Fin de mission"),
            date(mission["end"]) if mission.get("end") else "",
        ),
    ]
    table(
        (tr("Field", "Champ"), tr("Recorded value", "Valeur consignée")),
        [(k, v) for k, v in details if v],
        widths=(30, 70),
    )
    paragraph(context.get("objectives"))
    if context.get("description"):
        heading(
            "Reported context",
            "Contexte déclaré",
            3,
            template=("About the intrusion", "À propos de l’intrusion"),
        )
        paragraph(context["description"])
    if scope["inventory_count"] or scope["analyses"]:
        entries, analyses = scope["inventory_count"], scope["analyses"]
        paragraph(
            tr(
                f"The collection inventory contains {entries} {'entry' if entries == 1 else 'entries'}. The case has {analyses} registered {'analysis' if analyses == 1 else 'analyses'}.",
                f"L’inventaire de collecte compte {entries} entrée{'s' if entries > 1 else ''}. Le dossier compte {analyses} analyse{'s' if analyses > 1 else ''} enregistrée{'s' if analyses > 1 else ''}.",
            )
        )
    if selection["archives"]:
        heading("Source archives", "Archives sources", 4)
        missing = tr("Not recorded", "Non renseigné")
        table(
            (
                tr("Archive name", "Nom de l’archive"),
                tr("Size (bytes)", "Taille (octets)"),
                "SHA-256",
                tr("Content description", "Description du contenu"),
            ),
            (
                (
                    r["name"] or missing,
                    r["size"] if r["size"] is not None else missing,
                    r["sha256"] or missing,
                    r["description"] or missing,
                )
                for r in selection["archives"]
            ),
            widths=(21, 14, 30, 35),
        )
        page.overflow(
            omitted["archives"],
            "more archive receipt in the case.",
            "more archive receipts in the case.",
            "autre reçu d’archive dans le dossier.",
            "autres reçus d’archives dans le dossier.",
        )

    heading("Confirmed observations", "Observations confirmées", template=("Analysis", "Analyses"))
    if selection["observations"]:
        paragraph(
            tr(
                f"Times are shown in {display_timezone}. Source numbers distinguish files with identical names.",
                f"Les heures sont exprimées dans le fuseau {display_timezone}. Les numéros de source distinguent les fichiers homonymes.",
            )
        )
        table(
            (
                tr("Ref.", "Réf."),
                tr("Date and time", "Date et heure"),
                tr("Asset", "Actif"),
                "Observation",
                tr("Source and row", "Source et ligne"),
            ),
            (
                (
                    f"O{r['number']}",
                    date(r["time"]),
                    r["machine"] or "—",
                    r["text"],
                    f"S{r['source_number']} · {r['source']} · {tr('row', 'ligne')} {r['line']}",
                )
                for r in selection["observations"]
            ),
            widths=(7, 21, 15, 37, 20),
        )
    else:
        paragraph(
            tr(
                "There are no source rows to cite in the chronology.",
                "Aucune ligne source n’est à citer dans la chronologie.",
            )
        )
    page.overflow(
        scope["observations_omitted"],
        "more confirmed observation is in the case.",
        "more confirmed observations are in the case.",
        "autre observation confirmée figure dans le dossier.",
        "autres observations confirmées figurent dans le dossier.",
    )
    if selection["hypotheses"]:
        heading("Reviewed hypotheses", "Hypothèses évaluées", 3)
        verdicts = {"supported": tr("Supported", "Étayée"), "refuted": tr("Refuted", "Réfutée")}
        stances = {
            "supports": tr("Supports", "En faveur"),
            "contradicts": tr("Contradicts", "Contredit"),
        }
        table(
            (
                tr("Question", "Question"),
                tr("Verdict", "Verdict"),
                tr("Cited observations", "Observations citées"),
            ),
            (
                (
                    r["question"],
                    verdicts[r["verdict"]],
                    ", ".join(f"{stances[key]} O{number}" for key, number in r["citations"]),
                )
                for r in selection["hypotheses"]
            ),
            widths=(48, 18, 34),
        )
        page.overflow(
            omitted["hypotheses"],
            "more reviewed hypothesis in the case.",
            "more reviewed hypotheses in the case.",
            "autre hypothèse évaluée dans le dossier.",
            "autres hypothèses évaluées dans le dossier.",
        )
    for key, en, fr in (
        ("infrastructure", "Equipment analysis", "Analyse des équipements"),
        (
            "directory_analysis",
            "Active Directory object analysis",
            "Analyse des objets Active Directory",
        ),
        (
            "firewall_analysis",
            "Firewall event log analysis",
            "Analyse des journaux d’événements pare-feu",
        ),
        ("tool_analysis", "Offensive tool analysis", "Analyse des outils offensifs"),
        ("static_analysis", "Static analysis", "Analyse statique"),
        ("dynamic_analysis", "Dynamic analysis", "Analyse dynamique"),
    ):
        if context.get(key):
            heading(en, fr, 3)
            paragraph(context[key])

    heading(
        "Business impact", "Impact métier", template=("Impact of the attack", "Impact de l’attaque")
    )
    impacts = [
        (tr("Confidentiality", "Confidentialité"), context.get("confidentiality")),
        (tr("Integrity", "Intégrité"), context.get("integrity")),
        (tr("Availability", "Disponibilité"), context.get("availability")),
    ]
    impacts = [(key, value) for key, value in impacts if value]
    paragraph(context.get("impact"))
    if impacts:
        table(
            (tr("Area", "Domaine"), tr("Recorded assessment", "Évaluation consignée")),
            impacts,
            widths=(30, 70),
        )
    if not context.get("impact") and not impacts:
        paragraph(
            tr(
                "Business impact has not been established from the recorded assessment.",
                "L’impact métier n’a pas été établi dans l’évaluation consignée.",
            )
        )

    def action_rows(items, completed):
        for r in items:
            owner = r["owner"] or "unassigned"
            owners = {
                "us": tr("Investigation team", "Équipe d’investigation"),
                "unassigned": tr("Unassigned", "Non attribué"),
            }
            owner_text = owners.get(
                owner,
                OWNER_LABELS.get(owner, owner) if language == "fr" else owner.replace("_", " "),
            )
            state = (
                STATUS_LABELS.get(r["status"], r["status"])
                if language == "fr"
                else r["status"].replace("_", " ")
            )
            yield r["title"], state, owner_text, date(r.get("closed" if completed else "due"))

    if context.get("containment") or selection["completed"]:
        heading("Completed actions", "Actions achevées", template=("Remediation", "Remédiation"))
        paragraph(context.get("containment"))
        if selection["completed"]:
            table(
                (
                    "Action",
                    tr("Recorded status", "État consigné"),
                    tr("Owner", "Intervenant"),
                    tr("Closed", "Clôture"),
                ),
                action_rows(selection["completed"], True),
                widths=(41, 17, 21, 21),
            )
        page.overflow(
            omitted["completed"],
            "more completed action in the case.",
            "more completed actions in the case.",
            "autre action achevée dans le dossier.",
            "autres actions achevées dans le dossier.",
        )
    if selection["next_steps"] or any(
        context.get(k) for k in ("recommendations", "prevention", "requested")
    ):
        heading(
            "Recommendations and next steps",
            "Recommandations et suites à donner",
            template=("Recommendations", "Recommandations"),
        )
        for key, en, fr in (
            ("recommendations", "General recommendations", "Recommandations générales"),
            ("prevention", "Prevention", "Prévention"),
            ("requested", "Evidence requested", "Éléments à recueillir"),
        ):
            if context.get(key):
                heading(en, fr, 3)
                paragraph(context[key])
        if selection["next_steps"]:
            table(
                (
                    "Action",
                    tr("Recorded status", "État consigné"),
                    tr("Owner", "Intervenant"),
                    tr("Due date", "Échéance"),
                ),
                action_rows(selection["next_steps"], False),
                widths=(41, 17, 21, 21),
            )
        page.overflow(
            omitted["next_steps"],
            "more pending action in the case.",
            "more pending actions in the case.",
            "autre action à suivre dans le dossier.",
            "autres actions à suivre dans le dossier.",
        )
    heading("Limitations", "Limites")
    paragraph(context.get("limitations"))
    paragraph(
        tr(
            "The assessment is limited to the evidence reviewed for this case. Missing records can leave activity outside the observed period.",
            "Les conclusions se limitent aux éléments examinés dans ce dossier. Des enregistrements manquants peuvent laisser certaines activités hors de la période observée.",
        )
    )
    if coverage is not None:
        heading("Collection coverage", "Couverture de la collecte", 3)
    if coverage is not None and coverage.get("available", True):
        if coverage.get("stale"):
            paragraph(
                tr(
                    f"Outdated collection check ({date(coverage.get('created')) or 'date unavailable'}). Refresh it before relying on current coverage.",
                    f"Contrôle de collecte à actualiser ({date(coverage.get('created')) or 'date indisponible'}). Il ne démontre pas la couverture actuelle.",
                )
            )
        diagnostics = coverage.get("findings", [])
        warnings = sum(r.get("severity") == "warning" for r in diagnostics)
        errors = sum(r.get("severity") == "error" for r in diagnostics)
        paragraph(
            tr(
                f"The saved collection check recorded {warnings} warning{'s' if warnings != 1 else ''} and {errors} error{'s' if errors != 1 else ''}.",
                f"Le contrôle de collecte enregistré compte {warnings} avertissement{'s' if warnings > 1 else ''} et {errors} erreur{'s' if errors > 1 else ''}.",
            )
        )
    elif coverage is not None:
        paragraph(
            tr(
                "No saved collection check was available.",
                "Aucun contrôle de collecte enregistré n’était disponible.",
            )
        )
    if scope["detector_summary_included"]:
        heading("Automated triage", "Triage automatisé", 3)
        groups, hits = scope["detector_groups"], scope["detector_hits"]
        paragraph(
            tr(
                f"Machine-generated, unvalidated detector output contained {groups} group{'s' if groups != 1 else ''} and {hits} alert occurrence{'s' if hits != 1 else ''}. These counts describe the review queue.",
                f"Les résultats de détection produits automatiquement et non validés comptent {groups} groupe{'s' if groups > 1 else ''} et {hits} occurrence{'s' if hits > 1 else ''} d’alerte. Ces nombres décrivent la file de triage.",
            )
        )
    if selection["indicators"]:
        heading(
            "Annex · Confirmed indicators",
            "Annexe · Indicateurs confirmés",
            template=(
                "Annex A · Indicators of compromise",
                "Annexe A · Indicateurs de compromission",
            ),
        )
        table(
            ("Type", tr("Value", "Valeur"), tr("Analyst label", "Libellé analyste")),
            ((r["kind"], r["value"], r["label"] or "—") for r in selection["indicators"]),
            widths=(15, 43, 42),
        )
        page.overflow(
            omitted["indicators"],
            "more confirmed indicator in the case.",
            "more confirmed indicators in the case.",
            "autre indicateur confirmé dans le dossier.",
            "autres indicateurs confirmés dans le dossier.",
        )

    layout = ' data-layout="anonymous"' if anonymous else ""
    client_label = client.get("name") or f"{tr('Case', 'Dossier')} · {case_name}"
    report_type = tr("Investigation report", "Rapport d’investigation")
    cover = (
        f'<section class="cover"><h1>{report_type}</h1><p>{escape(title)}</p>'
        f"<p>{escape(client_label)}</p><p>{date(datetime.now(UTC))[:10]}</p>"
        f'<p class="confidential">{tr("CONFIDENTIAL", "CONFIDENTIEL")}</p></section>'
    )
    return (
        f'<!doctype html><html{layout} lang="{language}"><head><meta charset="utf-8">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head><body>{cover}"
        f'<div class="page-break"></div>{"".join(page.body)}</body></html>'
    )


def tracking_report(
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
    display_timezone="UTC",
    case_information=None,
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

    def local_time(value):
        return case_time(value, display_timezone)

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
        body.append(
            f'<h{level} data-section="{section_key(fr)}" '
            f'data-section-fr="{label_key(fr)}" data-section-en="{label_key(en)}">{label}</h{level}>'
        )

    body = _Parts()
    contents = []
    client, mission = data["client"], data["engagement"]
    info = case_information or {}
    case_name = info.get("case_name") or case_name
    not_recorded = tr("Not recorded", "Non renseigné")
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

    def evidence_file(item, source):
        # The member label identifies the original evidence across machines.
        # The extraction directory only identifies this server's working copy.
        if item.get("container"):
            archive, separator, member = (item.get("label") or "").partition("!/")
            if separator:
                return evidence_name(archive) + separator + member
            return " · ".join(
                filter(None, (evidence_name(item["container"]), evidence_name(source)))
            )
        return evidence_name(source) if item.get("kind") == "archive" else source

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
        if not tracking.citation_resolved(origin):
            source = " · ".join(
                filter(
                    None,
                    (
                        source,
                        tr(
                            "Historical reference — unresolved",
                            "Référence historique — non résolue",
                        ),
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
        return local_time(event["time"]), event["machine"], summary, source, assessment

    observation_rows = [observation(e) for e in events]
    action_rows = [
        (
            local_time(r[0]),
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
    if case_information is None:
        team = [(tr("Investigator", "Analyste"), analyst)]
    else:
        case_analyst = info.get("analyst") or ""
        team = [(tr("Case analyst", "Analyste du dossier"), case_analyst or not_recorded)]
        if analyst and analyst != case_analyst:
            team.append((tr("Report author", "Auteur du rapport"), analyst))
    team.extend(
        [
            (tr("Case lead", "Responsable de la mission"), mission.get("lead")),
            (tr("Client contact", "Contact client"), client.get("contact")),
        ]
    )
    table((tr("Role", "Fonction"), tr("Name", "Nom")), team)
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
            (tr("Discovery time", "Date de découverte"), local_time(context.get("discovered"))),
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
        for event, row in zip(events, observation_rows, strict=True)
        if event["verdict"] == "confirmed"
        and row[3]
        and tracking.citation_resolved(event["origin"])
        and (stamp := tracking.event_time(event["time"]))
        and stamp.tzinfo
    ]

    def trace(manual, index):
        if context.get(manual):
            return local_time(context[manual])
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
            (tr("Start", "Début"), local_time(mission.get("start"))),
            (tr("End", "Fin"), local_time(mission.get("end"))),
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
                local_time(row[0]),
                *row[1:3],
                evidence_file(item, row[3]),
                *row[4:6],
                " · ".join(
                    filter(
                        None,
                        (
                            tr("Created", "Créé") + " " + local_time(item["created"])
                            if item.get("created")
                            else "",
                            tr("Modified", "Modifié") + " " + local_time(item["modified"])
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
    if archives := info.get("archives"):
        heading("Source archives", "Archives sources", 4)
        table(
            (
                tr("Archive name", "Nom de l’archive"),
                tr("Size (bytes)", "Taille (octets)"),
                "SHA-256",
                tr("Content description", "Description du contenu"),
            ),
            [
                (
                    evidence_name(archive.get("name")) or not_recorded,
                    archive["size"] if archive.get("size") is not None else not_recorded,
                    archive.get("sha256") or not_recorded,
                    archive.get("description") or not_recorded,
                )
                for archive in archives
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
            [(local_time(i.start), local_time(i.end), i.hits) for i in incidents],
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
            f"The case time zone is {display_timezone}. Source citations are recorded references, not a new verification that the original row is currently available. Corroborate detections and time correlations with independent evidence.",
            f"Le fuseau du dossier est {display_timezone}. Les citations sont des références enregistrées, pas une nouvelle vérification de la disponibilité actuelle des lignes originales. Recoupez les détections et les rapprochements temporels avec des preuves indépendantes.",
        )
    )
    if coverage:
        heading("Collection coverage", "Couverture de la collecte", 4)
        if coverage.get("stale"):
            paragraph(
                tr(
                    f"Outdated collection check ({local_time(coverage.get('created')) or 'date unavailable'}). Refresh it before relying on current coverage.",
                    f"Contrôle de collecte à actualiser ({local_time(coverage.get('created')) or 'date indisponible'}). Il ne démontre pas la couverture actuelle.",
                )
            )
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
                (local_time(r.get("started")), r.get("method"), r.get("status"), r.get("operator"))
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
        f'<section class="cover"><h1>{report_type}</h1><p>{text(title)}</p><p>{text(client.get("name"))}</p><p>{local_time(datetime.now(UTC))[:10]}</p><p class="confidential">{confidentiality}</p></section>'
    )
    out.append(
        f'<div class="page-break"></div><h2>{tr("Contents", "Sommaire")}</h2>{toc}<div class="page-break"></div>'
    )
    out.append("".join(body))
    out.append("</body></html>")
    return "".join(out)


STYLE = """
@page {size: A4; margin: 20mm 18mm}
body {max-width: 174mm; margin: 14mm auto 22mm; padding: 0 6mm;
      color: #23303b; background: #fff; font: 10.5pt/1.5 Arial, sans-serif}
.cover {margin: 0 0 8mm; padding: 9mm 0 5mm; border-top: 5px solid #244e68; border-bottom: 1px solid #aebec8}
.cover h1 {margin: 0; font-size: 13pt; color: #34566a; font-weight: 600}
.cover p {margin: 1.5mm 0}
.cover p:first-of-type {font-size: 26pt; line-height: 1.18; font-weight: 700; color: #173a53}
.cover .confidential {font-size: 8pt; font-weight: bold; color: #456171; letter-spacing: .06em}
h2,h3,h4 {break-after: avoid-page; page-break-after: avoid; line-height: 1.25}
h2 {margin: 9mm 0 3mm; color: #163d56; font-size: 16pt}
h3 {margin: 5mm 0 2mm; color: #31596f; font-size: 12.5pt}
h4 {margin: 4mm 0 2mm; font-size: 11pt} p {margin: 2mm 0; orphans: 3; widows: 3}
.level-2 {font-weight: bold} .level-3 {margin-left: 6mm}
table {width: 100%; margin: 3mm 0; border-collapse: collapse; table-layout: fixed; font-size: 9pt}
thead {display: table-header-group} tr {break-inside: avoid; page-break-inside: avoid}
td,th {border-bottom: 1px solid #c9d4db; padding: 2mm; text-align: left; vertical-align: top;
       overflow-wrap: anywhere; white-space: pre-wrap}
th {background: #e5eef3; color: #17374b; border-top: 1px solid #aebec8}
@media print {body {max-width: none; margin: 0; padding: 0}
              .page-break {break-before: page} thead {display: table-header-group}
              th {print-color-adjust: exact}}
"""


def _generic_word():
    from docx import Document
    from docx.shared import Mm, Pt

    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Mm(210), Mm(297)
    page.left_margin = page.right_margin = page.top_margin = page.bottom_margin = Mm(25)
    doc.styles["Normal"].font.name = "Arial"
    doc.styles["Normal"].font.size = Pt(11)
    return doc


_RICH_DRAFT = re.compile(r"""<html\b[^>]*\bdata-report-draft\s*=\s*(?:"true"|'true')""", re.I)


def add_embedded_png(doc, data):
    """Embed only the report's local, bounded timeline picture."""
    from io import BytesIO

    from docx.shared import Emu, Mm
    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if image.format != "PNG" or not width or not height or width * height > 16_000_000:
                raise ValueError("The report image is too large or is not a PNG.")
            image.verify()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError("The report image could not be verified.") from exc
    page = doc.sections[-1]
    horizontal = page.page_width - page.left_margin - page.right_margin
    vertical = page.page_height - page.top_margin - page.bottom_margin - Mm(12)
    scale = min(horizontal / width, vertical / height)
    if scale <= 0:
        raise ValueError("The report layout has no room for its timeline image.")
    doc.add_picture(BytesIO(data), width=Emu(int(width * scale)), height=Emu(int(height * scale)))


def word(markup, title, *, subject="Client report", template: bytes | None = None):
    """Render the reviewed text in a generic or locally selected Word layout."""
    from docx.oxml import OxmlElement
    from docx.shared import Mm, RGBColor

    from fireblade.web.pdf import _Blocks
    from fireblade.web.word_templates import apply_column_widths, clean

    if _RICH_DRAFT.search(markup[:4096]):
        from fireblade.web.rich_word import render

        return render(markup, title, subject, template)

    if template is not None:
        from fireblade.web.report_master import render

        return render(markup, title, subject, template)

    doc = _generic_word()
    doc.core_properties.title = clean(title)
    doc.core_properties.author = "Kogarasu"
    doc.core_properties.last_modified_by = "Kogarasu"
    parser = _Blocks()
    parser.feed(markup)
    parser.close()
    for kind, value in parser.blocks:
        if kind == "page-break":
            doc.add_page_break()
        elif kind == "image":
            add_embedded_png(doc, value)
        elif kind == "h1":
            p = doc.add_paragraph(style="Title")
            p.paragraph_format.space_before = Mm(64)
            run = p.add_run(clean(value))
            run.font.color.rgb = RGBColor.from_string("314763")
        elif kind.startswith("h"):
            doc.add_heading(clean(value), level=int(kind[1]) - 1)
        elif kind == "table":
            grid = doc.add_table(rows=0, cols=max(map(len, value)))
            grid.style = "Table Grid"
            apply_column_widths(grid, [cell[2] for cell in value[0]])
            for row in value:
                added = grid.add_row()
                if all(cell[1] for cell in row):
                    added._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                for cell, (label, bold, _width) in zip(added.cells, row):
                    cell.paragraphs[0].add_run(clean(label)).bold = bold
        else:
            doc.add_paragraph(clean(value))
    from fireblade.web.incident_documents import serialize

    return serialize(doc, subject=subject)


def pdf(markup, title, target, *, template: bytes | None = None, subject="Client report"):
    """Render the same editable document, with its section layout and Unicode fonts."""
    _writer_export(markup, title, target, "pdf", template=template, subject=subject)


def odt(markup, title, target, *, template: bytes | None = None, subject="Client report"):
    """Convert a locally generated Word document to editable OpenDocument Text."""
    _writer_export(markup, title, target, "odt", template=template, subject=subject)


def _writer_export(markup, title, target, output, *, template, subject):
    import shutil
    import subprocess
    from tempfile import TemporaryDirectory

    writer = shutil.which("soffice") or shutil.which("libreoffice")
    if not writer:
        raise ValueError(f"{output.upper()} conversion is unavailable on this host.")
    # Keep the profile short, while staging report files beside the final target
    # so publication remains an atomic replacement on the same volume.
    with (
        TemporaryDirectory(prefix="fw-") as profile_tmp,
        TemporaryDirectory(prefix=f".client-{output}-", dir=target.parent) as tmp,
    ):
        folder = Path(tmp).resolve()
        source = folder / "report.docx"
        if output == "odt":
            from fireblade.web.rich_word import render

            source.write_bytes(render(markup, title, subject, template, writer_outline=True))
            conversion = "odt:writer8"
        else:
            source.write_bytes(word(markup, title, subject=subject, template=template))
            conversion = 'pdf:writer_pdf_Export:{"SelectPdfVersion":{"type":"long","value":"1"}}'
        try:
            result = subprocess.run(
                [
                    writer,
                    "-env:UserInstallation=" + Path(profile_tmp).resolve().as_uri(),
                    "--headless",
                    "--convert-to",
                    conversion,
                    "--outdir",
                    str(folder),
                    str(source),
                ],
                capture_output=True,
                timeout=180,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError(
                f"The {output.upper()} renderer timed out. The HTML report is available."
            ) from exc
        rendered = folder / ("report." + output)
        if result.returncode or not rendered.is_file() or not rendered.stat().st_size:
            raise ValueError(f"The {output.upper()} report could not be generated.")
        if output == "odt":
            from fireblade.web.writer_export import include_list_styles

            editable = folder / "editable.odt"
            if include_list_styles(rendered, editable, markup=markup):
                rendered = editable
        rendered.replace(target)
