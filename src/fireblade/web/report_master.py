"""Render Word report models from verified and translated report content."""

from collections import defaultdict

from docx.oxml import OxmlElement
from lxml import html

from fireblade.web.word_templates import WordLayout, apply_column_widths, clean, label_key

_COVER_ROLES = {
    "report-kind": (
        "Report type",
        "Document type",
        "Investigation report",
        "Rapport d’investigation",
    ),
    "title": ("Title", "Report title", "Nom de l’alerte", "Case name"),
    "client": ("Client", "Client name", "Organisation", "Organization"),
    "date": ("Date", "Report date", "Date du rapport"),
    "confidentiality": ("Confidentiality", "Confidential", "Confidentiel"),
    "contents": ("Contents", "Table of contents", "Sommaire", "Table des matières"),
}
_DETAILS = {
    "aboutthisreport": ("report_description",),
    "abouttheintrusion": ("incident_description", "description"),
    "investigationobjectives": ("objectives",),
    "overallfindings": ("assessment",),
    "generalrecommendations": ("recommendations",),
    "impactoftheattack": ("impact",),
    "equipmentanalysis": ("infrastructure",),
    "activedirectoryobjectanalysis": ("directory_analysis",),
    "firewalleventloganalysis": ("firewall_analysis",),
    "offensivetoolanalysis": ("tool_analysis",),
    "staticanalysis": ("static_analysis",),
    "dynamicanalysis": ("dynamic_analysis",),
    "limitations": ("limitations_text",),
    "prevention": ("prevention_measures",),
    "remediation": ("containment",),
}


def _report_roles(root):
    aliases = {alias: key for key, names in _COVER_ROLES.items() for alias in names}
    aliases.update({key: key for key in _COVER_ROLES})
    for fields in _DETAILS.values():
        aliases.update({field: fields[0] for field in fields})
    headings = {}
    details = {}
    for node in root.xpath("//h2|//h3|//h4|//h5|//h6"):
        label = " ".join(node.text_content().split())
        key = node.get("data-section-en") or label_key(label)
        role = aliases.get(label, "heading:" + key)
        headings[label] = role
        if fields := _DETAILS.get(key):
            details[role] = fields[0]
        for alias in (
            label,
            node.get("data-section"),
            node.get("data-section-en"),
            node.get("data-section-fr"),
        ):
            if alias:
                aliases[alias] = role
    has_cover = bool(root.xpath("//section[@class='cover']"))
    return aliases, headings, details, has_cover


def render(markup, title, subject, template):
    """Translate recognized anchors and re-create every paragraph and table from the report."""
    from fireblade.web.client_documents import add_embedded_png
    from fireblade.web.incident_documents import serialize
    from fireblade.web.pdf import _Blocks

    parser = _Blocks()
    parser.feed(markup)
    parser.close()
    root = html.fromstring(markup or "<html></html>")
    aliases, headings, details, has_cover = _report_roles(root)
    aliases[title] = "title"
    model = WordLayout(template, aliases, neutral_fonts=root.get("data-layout") == "anonymous")
    active = None
    role_counts = defaultdict(int)
    cover_roles = ["report-kind", "title", "client", "date", "confidentiality"] if has_cover else []
    paged = False
    for index, (kind, value) in enumerate(parser.blocks):
        if kind == "page-break":
            model.doc.add_page_break()
            paged = True
            continue
        if kind == "h1":
            role = cover_roles[0] if has_cover else "title"
            model.before(role, paged=paged)
            model.paragraph(value, role=role, style="Title", cover_index=0)
        elif kind == "image":
            add_embedded_png(model.doc, value)
        elif kind.startswith("h"):
            active = headings.get(value, "heading:" + label_key(value))
            model.before(active, paged=paged)
            model.paragraph(value, role=active, style=f"Heading {int(kind[1]) - 1}")
        elif kind == "table":
            rows = [[label for label, _bold, _width in row] for row in value]
            grid = model.doc.add_table(rows=0, cols=max(map(len, rows)))
            grid.style = "Table Grid"
            for row in value:
                added = grid.add_row()
                if all(cell[1] for cell in row):
                    added._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                for cell, (label, bold, _width) in zip(added.cells, row):
                    cell.paragraphs[0].add_run(clean(label)).bold = bold
            sample = model.select_table(rows, role=active)
            apply_column_widths(grid, [cell[2] for cell in value[0]], sample)
            model.format_table(grid, sample)
        else:
            if index < len(cover_roles):
                model.paragraph(value, role=cover_roles[index], cover_index=index)
            else:
                details_role = details.get(active) if not role_counts[active] else None
                model.paragraph(value, role=details_role)
                role_counts[active] += 1
        paged = False
    model.doc.core_properties.title = clean(title)
    return serialize(model.doc, subject=subject)
