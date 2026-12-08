"""Write the reviewed rich report draft to Word using native Word markup."""

import re
from copy import deepcopy
from urllib.parse import urlsplit

from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from lxml import html

from fireblade.web.report_master import _COVER_ROLES, _report_roles
from fireblade.web.word_templates import WordLayout, apply_column_widths, clean

_BLOCK = frozenset(
    "p div section article h1 h2 h3 h4 h5 h6 blockquote pre ul ol li table hr".split()
)
_CONTAINERS = frozenset(("div", "section", "article"))
_HEADINGS = {f"h{level}": f"Heading {level - 1}" for level in range(2, 7)}
_PARAGRAPH_STYLE = {"h1": "Title", "blockquote": "Quote", **_HEADINGS}
_SEMANTIC = {
    "strong": {"font-weight": "bold"},
    "b": {"font-weight": "bold"},
    "em": {"font-style": "italic"},
    "i": {"font-style": "italic"},
    "u": {"text-decoration-line": "underline"},
    "s": {"text-decoration-line": "line-through"},
    "strike": {"text-decoration-line": "line-through"},
    "del": {"text-decoration-line": "line-through"},
    "sub": {"vertical-align": "sub"},
    "sup": {"vertical-align": "super"},
    "th": {"font-weight": "bold"},
    "pre": {"font-family": "Courier New", "white-space": "pre"},
    "code": {"font-family": "Courier New"},
}
_ALIGN = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "start": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "end": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}
_VERTICAL = {
    "top": WD_CELL_VERTICAL_ALIGNMENT.TOP,
    "middle": WD_CELL_VERTICAL_ALIGNMENT.CENTER,
    "bottom": WD_CELL_VERTICAL_ALIGNMENT.BOTTOM,
}
_NAMED_COLORS = {
    "black": "000000",
    "white": "FFFFFF",
    "red": "FF0000",
    "green": "008000",
    "blue": "0000FF",
    "yellow": "FFFF00",
    "orange": "FFA500",
    "purple": "800080",
    "gray": "808080",
    "grey": "808080",
    "silver": "C0C0C0",
    "lime": "00FF00",
    "teal": "008080",
    "cyan": "00FFFF",
    "aqua": "00FFFF",
    "navy": "000080",
    "olive": "808000",
    "maroon": "800000",
    "fuchsia": "FF00FF",
    "magenta": "FF00FF",
}


def _css(node, inherited):
    styles = dict(inherited)
    if node.tag in ("u", "s", "strike", "del"):
        previous = styles.get("text-decoration-line", styles.get("text-decoration", ""))
        decoration = _SEMANTIC[node.tag]["text-decoration-line"]
        styles["text-decoration-line"] = f"{previous} {decoration}"
    else:
        styles.update(_SEMANTIC.get(node.tag, {}))
    for property_value in (node.get("style") or "").split(";"):
        name, sep, value = property_value.partition(":")
        if sep:
            styles[name.strip().lower()] = value.strip()
    if node.tag == "font" and node.get("color"):
        styles["color"] = node.get("color")
    if node.get("align"):
        styles["text-align"] = node.get("align").lower()
    return styles


def _rgb(value):
    if value is None:
        return None
    value = value.strip().casefold()
    alpha = 1.0
    if re.fullmatch(r"#[0-9a-f]{3,4}|#[0-9a-f]{6}|#[0-9a-f]{8}", value):
        hexadecimal = value[1:]
        if len(hexadecimal) < 5:
            hexadecimal = "".join(char * 2 for char in hexadecimal)
        components = [int(hexadecimal[i : i + 2], 16) for i in range(0, 6, 2)]
        if len(hexadecimal) == 8:
            alpha = int(hexadecimal[6:], 16) / 255
    elif match := re.fullmatch(
        r"rgba?\(\s*(\d{1,3}),\s*(\d{1,3}),\s*(\d{1,3})(?:,\s*(0|1|0?\.\d{1,3}))?\s*\)",
        value,
    ):
        components = list(map(int, match.groups()[:3]))
        if max(components) > 255:
            return None
        alpha = float(match[4]) if match[4] else 1.0
    else:
        return _NAMED_COLORS.get(value)
    if not alpha:
        return None
    return "".join(
        f"{round(255 * (1 - alpha) + component * alpha):02X}" for component in components
    )


def _shade(properties, value):
    if fill := _rgb(value):
        shade = properties.find(qn("w:shd"))
        if shade is None:
            shade = OxmlElement("w:shd")
            properties.append(shade)
        shade.set(qn("w:val"), "clear")
        shade.set(qn("w:fill"), fill)
        for attr in ("themeFill", "themeFillTint", "themeFillShade"):
            shade.attrib.pop(qn("w:" + attr), None)


def _safe_link(value):
    if not value or any(char.isspace() or ord(char) < 32 for char in value):
        return None
    try:
        target = urlsplit(value)
        if (
            target.scheme in ("https", "http")
            and target.hostname
            and not target.username
            and "\\" not in target.netloc
        ):
            return value
        if target.scheme == "mailto" and "@" in target.path:
            return value
    except ValueError:
        pass
    return None


def _points(value, base):
    if size := re.fullmatch(r"(\d{1,4}(?:\.\d{1,3})?)(px|pt|em|rem|%)", value or ""):
        scale = {"px": 0.75, "pt": 1, "em": base, "rem": 11, "%": base / 100}
        return float(size[1]) * scale[size[2]]
    return None


def _add_run(paragraph, value, css, base=None):
    run = paragraph.add_run(value)
    if base is not None:
        run._r.insert(0, deepcopy(base))
    font = run.font
    if color := _rgb(css.get("color")):
        font.color.rgb = RGBColor.from_string(color)
    if (points := _points(css.get("font-size"), font.size.pt if font.size else 11)) is not None:
        font.size = Pt(min(96, max(5, points)))
    if family := css.get("font-family"):
        name = family.split(",")[0].strip(" \"'")
        if re.fullmatch(r"[\w -]{1,60}", name):
            font.name = name
    if weight := css.get("font-weight"):
        font.bold = weight in ("bold", "bolder") or (weight.isdecimal() and int(weight) >= 600)
    if slant := css.get("font-style"):
        font.italic = slant in ("italic", "oblique")
    if style := css.get("text-decoration-line", css.get("text-decoration")):
        font.underline = "underline" in style
        font.strike = "line-through" in style
    if valign := css.get("vertical-align"):
        font.subscript = valign == "sub"
        font.superscript = valign == "super"
    if css.get("background-color"):
        _shade(run._r.get_or_add_rPr(), css["background-color"])
    return run


def _take_pattern(paragraph):
    """Use a model run's typography as the default for authored runs."""
    for run in paragraph.runs:
        if not run.text:
            pattern = run._r.rPr
            paragraph._p.remove(run._r)
            return pattern
    return None


def _number(value, default=1, maximum=63):
    return (
        min(maximum, max(1, int(value)))
        if value and value.isdecimal() and len(value) <= 8
        else default
    )


def _table_layout(node):
    """Validate the logical grid before an editable report can lose cells."""
    rows = node.xpath("./tr | ./thead/tr | ./tbody/tr | ./tfoot/tr")
    entries, width = [], 0
    blocked_until = [0] * 63
    for row_index, row in enumerate(rows):
        column = 0
        for cell in row.xpath("./th | ./td"):
            raw_span = cell.get("colspan", "")
            across = _number(raw_span, maximum=64)
            down = min(_number(cell.get("rowspan"), maximum=len(rows)), len(rows) - row_index)
            while column + across <= 63 and any(
                blocked_until[c] > row_index for c in range(column, column + across)
            ):
                column += 1
            if column + across > 63:
                raise ValueError("Report tables support at most 63 columns, including spans.")
            for c in range(column, column + across):
                blocked_until[c] = row_index + down
            entries.append((row_index, column, down, across, cell))
            column += across
        width = max(width, column)
    return rows, entries, width


class _Writer:
    def __init__(self, doc, model, headings, details, *, anonymous, writer_outline):
        self.doc = doc
        self.model = model
        self.headings = headings
        self.details = details
        self.details_used = set()
        self.anonymous = anonymous
        self.writer_outline = writer_outline
        self.active = None
        self.cover = None
        self.paged = False

    def _text(self, paragraph, value, css, pattern, link=None):
        value = clean(value)
        whitespace = css.get("white-space")
        if whitespace not in ("pre", "pre-wrap", "break-spaces"):
            pattern_to_fold = r"[^\S\n]+" if whitespace == "pre-line" else r"\s+"
            value = re.sub(pattern_to_fold, " ", value)
            if len(paragraph._p) == (1 if paragraph._p.pPr is not None else 0):
                value = value.lstrip()
        if value:
            run = _add_run(paragraph, value, css, pattern)
            if link is not None:
                link.append(run._r)

    def _inline(self, paragraph, node, css, pattern, link=None):
        self._text(paragraph, node.text, css, pattern, link)
        for child in node:
            if not isinstance(child.tag, str):
                continue
            styles = _css(child, css)
            if child.tag == "br":
                run = _add_run(paragraph, "", styles, pattern)
                run.add_break()
                if link is not None:
                    link.append(run._r)
            elif child.tag == "a" and link is None and not self.anonymous:
                target = _safe_link(child.get("href"))
                if target:
                    anchor = OxmlElement("w:hyperlink")
                    anchor.set(
                        qn("r:id"), paragraph.part.relate_to(target, RT.HYPERLINK, is_external=True)
                    )
                    paragraph._p.append(anchor)
                    styles.setdefault("color", "#0563C1")
                    styles.setdefault("text-decoration-line", "underline")
                    self._inline(paragraph, child, styles, pattern, anchor)
                else:
                    self._inline(paragraph, child, styles, pattern)
            else:
                self._inline(paragraph, child, styles, pattern, link)
            self._text(paragraph, child.tail, css, pattern, link)

    def _paragraph(self, container, node, css, *, existing=None, number=None, depth=0):
        kind = node.tag
        role = None
        style = _PARAGRAPH_STYLE.get(kind)
        if kind in _HEADINGS:
            role = self.headings.get(" ".join(node.text_content().split()))
            if container is self.doc:
                self.active = role
        positions = tuple(_COVER_ROLES)[:5]
        cover_index = None
        if container is self.doc and self.cover is not None and self.cover < len(positions):
            cover_index = self.cover
            role = positions[cover_index]
            self.cover += 1
        elif kind == "h1":
            role = "title"
        elif (
            container is self.doc and kind in ("p", "pre") and self.active not in self.details_used
        ):
            role = self.details.get(self.active)
            self.details_used.add(self.active)
        if existing is not None:
            paragraph = existing
            if style:
                paragraph.style = style
        elif container is self.doc and self.model is not None:
            if role:
                self.model.before(role, paged=self.paged)
            paragraph = self.model.paragraph("", role=role, style=style, cover_index=cover_index)
        else:
            paragraph = container.add_paragraph(style=style)
            if cover_index == 0 and kind == "h1":
                paragraph.paragraph_format.space_before = Mm(64)
        self.paged = False
        if (align := _ALIGN.get(css.get("text-align"))) is not None:
            paragraph.alignment = align
        if self.writer_outline and kind in ("h1", *_HEADINGS):
            outline = OxmlElement("w:outlineLvl")
            outline.set(qn("w:val"), str(int(kind[1]) - 1))
            paragraph._p.get_or_add_pPr().append(outline)
        if (margin := _points(css.get("margin-left"), 11)) is not None:
            paragraph.paragraph_format.left_indent = Pt(margin)
        if number is not None:
            paragraph.paragraph_format.left_indent = Mm(6 * (depth + 1))
            paragraph.paragraph_format.first_line_indent = Mm(-5)
        pattern = _take_pattern(paragraph)
        if number is not None:
            _add_run(paragraph, number + " ", css, pattern)
        self._inline(paragraph, node, css, pattern)
        return paragraph

    def _writer_numbering(self, node):
        from docx.opc.constants import CONTENT_TYPE as CT
        from docx.parts.numbering import NumberingPart

        try:
            part = self.doc.part.part_related_by(RT.NUMBERING)
        except KeyError:
            package = self.doc.part.package
            part = NumberingPart(
                package.next_partname("/word/numbering%d.xml"),
                CT.WML_NUMBERING,
                OxmlElement("w:numbering"),
                package,
            )
            self.doc.part.relate_to(part, RT.NUMBERING)
        root = part.element
        identifier = max(map(int, root.xpath("./w:abstractNum/@w:abstractNumId")), default=-1) + 1
        abstract = OxmlElement("w:abstractNum")
        abstract.set(qn("w:abstractNumId"), str(identifier))

        def property(element, tag, value):
            prop = OxmlElement("w:" + tag)
            prop.set(qn("w:val"), str(value))
            element.append(prop)

        property(abstract, "multiLevelType", "multilevel")
        levels = [node]
        depth = 0
        formats = []
        while levels:
            if depth >= 9:
                raise ValueError("ODT exchange supports up to nine nested list levels.")
            sample = levels[0]
            fmt = sample.tag
            formats.append(fmt)
            level = OxmlElement("w:lvl")
            level.set(qn("w:ilvl"), str(depth))
            property(level, "start", _number(sample.get("start"), maximum=9999))
            property(level, "numFmt", "decimal" if fmt == "ol" else "bullet")
            property(level, "lvlText", f"%{depth + 1}." if fmt == "ol" else "•")
            abstract.append(level)
            levels = [child for parent in levels for child in parent.xpath("./li/ul|./li/ol")]
            depth += 1
        root.insert_element_before(abstract, "w:num")
        return root.add_num(identifier).numId, formats

    def _list(self, container, node, css, depth=0, numbering=None):
        counter = _number(node.get("start"), maximum=100000)
        if self.writer_outline and (numbering is None or numbering[1][depth] != node.tag):
            numbering = self._writer_numbering(node)
            depth = 0
        for item in node.findall("li"):
            marker = f"{counter}." if node.tag == "ol" else "•"
            item_css = _css(item, css)
            first = True
            pending = html.Element("p")
            pending.text = item.text

            def paragraph(block, styles, marker=marker):
                nonlocal first
                rendered = self._paragraph(
                    container,
                    block,
                    styles,
                    number=marker if first and not numbering else None,
                    depth=depth,
                )
                if first and numbering:
                    properties = rendered._p.get_or_add_pPr().get_or_add_numPr()
                    properties.get_or_add_ilvl().val = depth
                    properties.get_or_add_numId().val = numbering[0]
                elif not first:
                    rendered.paragraph_format.left_indent = Mm(6 * (depth + 1))
                    rendered.paragraph_format.first_line_indent = Mm(0)
                first = False

            def flush(*, force=False, item_css=item_css):
                nonlocal pending
                if force or len(pending) or (pending.text and pending.text.strip()):
                    paragraph(pending, item_css)
                pending = html.Element("p")

            for child in item:
                if child.tag in ("ol", "ul"):
                    flush(force=first)
                    self._list(container, child, _css(child, item_css), depth + 1, numbering)
                elif child.tag in _BLOCK:
                    flush()
                    if child.tag == "table":
                        if first:
                            flush(force=True)
                        self._table(container, child, _css(child, item_css))
                    else:
                        paragraph(child, _css(child, item_css))
                else:
                    pending.append(deepcopy(child))
                    continue
                pending.text = child.tail
            flush(force=first)
            counter += 1

    def _table(self, container, node, css):
        rows, entries, width = _table_layout(node)
        values = [[cell.text_content() for cell in row.xpath("./th | ./td")] for row in rows]
        if not width:
            return
        if (caption := node.find("caption")) is not None:
            self._paragraph(container, caption, _css(caption, css)).style = "Caption"
        table = container.add_table(rows=len(rows), cols=width)
        table.style = "Table Grid"
        sample = (
            self.model.select_table(values, role=self.active)
            if container is self.doc and self.model is not None
            else None
        )
        header_cells = rows[0].xpath("./th | ./td")
        apply_column_widths(table, [_css(cell, {}).get("width") for cell in header_cells], sample)
        positions = [list(row.cells) for row in table.rows]
        cells = []
        for row, col, down, across, node in entries:
            styles = _css(node, _css(rows[row], css))
            cell = positions[row][col]
            if down > 1 or across > 1:
                cell = cell.merge(positions[row + down - 1][col + across - 1])
            cells.append((cell, node, styles))
        if container is self.doc and self.model is not None:
            self.model.format_table(table, sample)
        for index, row in enumerate(rows):
            header = row.getparent().tag == "thead" or (
                len(row) and all(c.tag == "th" for c in row)
            )
            if header:
                table.rows[index]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for cell, node, styles in cells:
            _shade(cell._tc.get_or_add_tcPr(), styles.get("background-color"))
            if (valign := _VERTICAL.get(styles.get("vertical-align"))) is not None:
                cell.vertical_alignment = valign
            self.blocks(cell, node, styles, first=cell.paragraphs[0])

    def _divider(self, container):
        paragraph = container.add_paragraph()
        border = OxmlElement("w:pBdr")
        line = OxmlElement("w:bottom")
        line.set(qn("w:val"), "single")
        line.set(qn("w:sz"), "6")
        border.append(line)
        paragraph._p.get_or_add_pPr().append(border)

    def blocks(self, container, root, css, *, first=None):
        """Group loose inlines into paragraphs and keep native block structure."""
        pending = html.Element("p")
        pending.text = root.text

        def flush():
            nonlocal pending, first
            if len(pending) or (pending.text and pending.text.strip()):
                self._paragraph(container, pending, css, existing=first)
                first = None
            pending = html.Element("p")

        for node in root:
            if not isinstance(node.tag, str):
                continue
            if node.tag not in _BLOCK:
                pending.append(deepcopy(node))
                continue
            flush()
            styles = _css(node, css)
            classes = (node.get("class") or "").split()
            if "page-break" in classes and container is self.doc:
                self.doc.add_page_break()
                self.paged = True
            elif node.tag in _CONTAINERS:
                before = self.cover
                if "cover" in classes and container is self.doc:
                    self.cover = 0
                self.blocks(container, node, styles, first=first)
                self.cover = before
                first = None
            elif node.tag in ("ul", "ol"):
                self._list(container, node, styles)
                first = None
            elif node.tag == "table":
                self._table(container, node, styles)
                first = None
            elif node.tag == "hr":
                self._divider(container)
                first = None
            else:
                self._paragraph(container, node, styles, existing=first)
                first = None
            pending.text = node.tail
        flush()


def render(markup, title, subject, template, *, writer_outline=False):
    from fireblade.web.client_documents import _generic_word
    from fireblade.web.incident_documents import serialize

    root = html.fromstring(markup, parser=html.HTMLParser(no_network=True, huge_tree=True))
    aliases, headings, details, _ = _report_roles(root)
    aliases[title] = "title"
    anonymous = root.get("data-layout") == "anonymous"
    model = WordLayout(template, aliases, neutral_fonts=anonymous) if template is not None else None
    doc = model.doc if model is not None else _generic_word()
    writer = _Writer(
        doc,
        model,
        headings,
        details,
        anonymous=anonymous,
        writer_outline=writer_outline,
    )
    if (body := root.find("body")) is not None:
        writer.blocks(doc, body, {})
    doc.core_properties.title = clean(title)
    return serialize(doc, subject=subject)
