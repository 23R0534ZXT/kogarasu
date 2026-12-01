"""Populate the editable investigation master while retaining its Word layout."""

from collections import defaultdict
from copy import deepcopy

from docx.enum.text import WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml import html
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from fireblade.web.client_documents import section_key


def _text(element):
    return ILLEGAL_CHARACTERS_RE.sub("", element.text_content())


def _replace(p, value):
    """Keep direct formatting and page breaks on the model's existing runs."""
    nodes = [r for run in p.runs for r in run._r.findall(qn("w:t")) if (r.text or "").strip()]
    if nodes:
        nodes[0].text = value
        for node in nodes[1:]:
            node.text = ""
    else:
        p.add_run(value)


def _table(doc, node, source):
    rows = [[_text(c) for c in r] for r in node.xpath(".//tr")]
    if not rows:
        return
    columns = len(rows[0])
    if source is None:
        grid = doc.add_table(rows=0, cols=columns)
        grid.style = "Table Grid"
        for row in rows:
            for cell, value in zip(grid.add_row().cells, row, strict=True):
                cell.text = value
        return

    # Keep the master's width, grid, shading, borders, header and body cell geometry.
    # Pack additional provenance fields into the final column with their own labels.
    grid = Table(deepcopy(source), doc)
    doc.element.body.insert_element_before(grid._tbl, "w:sectPr")
    samples = [r for r in grid.rows if len(r._tr.tc_lst) == len(grid.columns)]
    if not samples:
        samples = list(grid.rows)
    header = deepcopy(samples[0]._tr)
    detail = deepcopy(samples[min(1, len(samples) - 1)]._tr)
    for row in list(grid._tbl.tr_lst):
        grid._tbl.remove(row)
    for i, values in enumerate(rows):
        tr = deepcopy(detail if i else header)
        grid._tbl.append(tr)
        for index, tc in enumerate(tr.tc_lst):
            last = index == len(tr.tc_lst) - 1
            labels = values[index:] if last else values[index : index + 1]
            if i and last and len(labels) > 1:
                labels = [f"{key} — {v}" for key, v in zip(rows[0][index:], labels, strict=True)]
            value = "\n".join(labels)
            p = Paragraph(tc.p_lst[0], grid)
            font = next((deepcopy(r._r.rPr) for r in p.runs if r._r.rPr is not None), None)
            p.clear()
            for other in list(tc):
                if other not in (tc.tcPr, p._p):
                    tc.remove(other)
            run = p.add_run(value)
            if font is not None:
                run._r.insert(0, font)
        if not i:
            tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))


def _toc(doc, sections):
    for n, node in enumerate(sections):
        style = "toc 1" if node.tag == "h2" else "toc 2"
        p = doc.add_paragraph(style=style if style in doc.styles else None)
        p.paragraph_format.tab_stops.add_tab_stop(
            Mm(152), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS
        )
        p.add_run(_text(node) + "\t")
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), f"PAGEREF ReportSection{n} \\h")
        p._p.append(field)


def populate(doc, markup):
    """Return False for a custom style-only template with a different structure."""
    source = list(doc.element.body)
    toc = next(
        (
            i
            for i, p in enumerate(source)
            if p.tag == qn("w:p") and Paragraph(p, doc).text.strip() == "Sommaire"
        ),
        None,
    )
    if toc is None or not any(p.text.strip() == "Nom de l’alerte" for p in doc.paragraphs):
        return False
    root = html.fromstring(markup)
    body = root.find("body")
    sections = body.xpath("h2[@data-section] | h3[@data-section]")
    anchors = {p.get("data-section"): n for n, p in enumerate(sections)}
    original = {}
    tables = defaultdict(list)
    breaks = defaultdict(list)
    current = None
    for node in source[toc + 1 :]:
        if node.tag == qn("w:p"):
            p = Paragraph(node, doc)
            key = section_key(p.text.strip())
            if key in anchors and key not in original and p.style.name.startswith("Heading"):
                original[key] = node
                current = key
            if current:
                for sect in node.xpath("./w:pPr/w:sectPr"):
                    breaks[current].append(deepcopy(sect))
                if node.xpath(".//w:br[@w:type='page']") and not (
                    current.startswith("annexe c") and not key
                ):
                    breaks[current].append(None)
        elif node.tag == qn("w:tbl") and current:
            tables[current].append(node)

    cover = body.find("section")
    # Confidentiality is already part of the master's repeating footer.
    label = _text(cover.find("h1"))
    for relation in doc.part.rels.values():
        if relation.reltype.rsplit("/", 1)[-1] in ("header", "footer"):
            for node in relation.target_part.element.iter(qn("w:t")):
                if (node.text or "").strip() == "Rapport d’investigation":
                    node.text = label
    title, client, date = [_text(n) for n in cover.findall("p")[:3]]
    first_break = next(
        (
            i
            for i, n in enumerate(source[:toc])
            if n.tag == qn("w:p") and n.xpath(".//w:br[@w:type='page']")
        ),
        toc,
    )
    for n in source[:toc]:
        p = Paragraph(n, doc)
        replacement = {"Rapport d’investigation": label, "Nom de l’alerte": title, "CLIENT": client}
        if p.text.strip() in replacement:
            _replace(p, replacement[p.text.strip()])
    date_line = Paragraph(source[first_break], doc).insert_paragraph_before(date)
    date_line.paragraph_format.left_indent = Mm(17)
    end = doc.element.body.sectPr
    for node in source[toc + 1 :]:
        if node is not end:
            doc.element.body.remove(node)
    _replace(Paragraph(source[toc], doc), _text(body.find("h2")))
    _toc(doc, sections)
    doc.add_page_break()

    def finish(key):
        for sect in breaks.pop(key, []):
            if sect is None:
                doc.add_page_break()
            else:
                doc.add_paragraph()._p.get_or_add_pPr().append(sect)

    active = None
    for node in list(body)[list(body).index(sections[0]) :]:
        key = node.get("data-section")
        if key in anchors:
            finish(active)
            active = key
            if key in original:
                p = Paragraph(deepcopy(original[key]), doc)
                end.addprevious(p._p)
                # Section properties on the source heading are moved to finish().
                for sect in p._p.xpath("./w:pPr/w:sectPr"):
                    sect.getparent().remove(sect)
                _replace(p, _text(node))
            else:
                p = doc.add_heading(_text(node), level=int(node.tag[1]) - 1)
            bookmark_id = str(1000 + anchors[key])
            start = OxmlElement("w:bookmarkStart")
            start.set(qn("w:id"), bookmark_id)
            start.set(qn("w:name"), f"ReportSection{anchors[key]}")
            stop = OxmlElement("w:bookmarkEnd")
            stop.set(qn("w:id"), bookmark_id)
            p._p.append(start)
            p._p.append(stop)
        elif node.tag == "table":
            models = tables[active]
            _table(doc, node, models.pop(0) if len(models) > 1 else models[0] if models else None)
        elif node.tag.startswith("h"):
            doc.add_heading(_text(node), level=int(node.tag[1]) - 1)
        elif node.tag == "p":
            doc.add_paragraph(
                _text(node), style="OCD Normal" if "OCD Normal" in doc.styles else None
            )
    finish(active)
    return True
