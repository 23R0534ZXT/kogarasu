"""Use Word model formatting to build a new document package from case content."""

import re
from collections import defaultdict
from copy import deepcopy
from io import BytesIO
from unicodedata import normalize
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.shared import Twips
from lxml.etree import XMLSyntaxError

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FIELD = re.compile(r"\{\{\s*(?:section\s*:\s*)?([^{}]+?)\s*\}\}")

_PARAGRAPH = frozenset(
    "keepNext keepLines pageBreakBefore widowControl tabs spacing ind contextualSpacing "
    "mirrorIndents jc textDirection textAlignment outlineLvl pBdr shd bidi".split()
)
_RUN = frozenset(
    "rFonts b bCs i iCs caps smallCaps strike dstrike outline shadow emboss imprint "
    "color spacing w kern position sz szCs highlight u bdr shd vertAlign rtl cs".split()
)
_TABLE = frozenset(
    "tblW jc tblCellSpacing tblInd tblBorders shd tblLayout tblCellMar "
    "tblLook bidiVisual tblStyleRowBandSize tblStyleColBandSize".split()
)
_CELL = frozenset("tcW tcBorders shd tcMar textDirection vAlign".split())
_ROW = frozenset("cantSplit trHeight jc tblCellSpacing".split())
_SECTION = frozenset("type pgSz pgMar cols vAlign docGrid bidi rtlGutter".split())
_NESTED = frozenset(
    _W + tag
    for tag in "tab col top left start bottom right end between bar insideH insideV tl2br tr2bl".split()
)
_FONT_ATTRS = frozenset(("ascii", "hAnsi", "eastAsia", "cs"))
_FORMAT_ATTRS = frozenset(
    "val w h b left start right end top bottom header footer gutter orient code firstLine "
    "firstLineChars hanging hangingChars before beforeLines beforeAutospacing after afterLines "
    "afterAutospacing startChars endChars leftChars rightChars line lineRule sz space pos leader "
    "color fill themeColor themeTint themeShade themeFill themeFillTint themeFillShade highlight "
    "type num sep equalWidth hRule linePitch charSpace firstRow lastRow firstColumn lastColumn "
    "noHBand noVBand asciiTheme hAnsiTheme eastAsiaTheme cstheme hint shadow frame".split()
)
_FORMAT_VALUES = frozenset(
    "true false on off auto nil none all single double triple dotted dashed thick wave doubleWave "
    "dashSmallGap dashLargeGap dotDash dotDotDash thickThinSmallGap thinThickSmallGap "
    "thinThickThinSmallGap thinThickMediumGap thickThinMediumGap thinThickThinMediumGap "
    "thinThickLargeGap thickThinLargeGap thinThickThinLargeGap dashDotStroked threeDEmboss "
    "threeDEngrave outset inset left start right end center both justify distribute leftColumn "
    "thaiDistribute mediumKashida highKashida lowKashida top bottom baseline subscript "
    "superscript between bar auto dxa pct clear solid horzStripe vertStripe reverseDiagStripe "
    "diagStripe horzCross diagCross thinHorzStripe thinVertStripe thinReverseDiagStripe "
    "thinDiagStripe thinHorzCross thinDiagCross exact atLeast fixed autofit portrait landscape "
    "continuous newColumn nextPage evenPage oddPage snapToChars lines linesAndChars "
    "dark1 dark2 light1 light2 accent1 accent2 accent3 accent4 accent5 accent6 hyperlink "
    "followedHyperlink background1 background2 text1 text2 black blue cyan green magenta red "
    "yellow white darkBlue darkCyan darkGreen darkMagenta darkRed darkYellow darkGray lightGray "
    "default eastAsia cs majorAscii majorHAnsi majorEastAsia majorBidi minorAscii minorHAnsi "
    "minorEastAsia minorBidi textTop textBottom lrTb tbRl btLr lrTbV tbRlV tbLrV "
    "decimal num dot hyphen underscore heavy middleDot heavyDash dashLong words".split()
)
_MEASURE_ATTRS = frozenset(
    "w h b left start right end top bottom header footer gutter code firstLine firstLineChars "
    "hanging hangingChars before beforeLines after afterLines startChars endChars leftChars "
    "rightChars line sz space pos num sep linePitch charSpace".split()
)
_FORMAT_NUMBER = re.compile(r"-?[0-9]{1,8}|[0-9a-fA-F]{2}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}")
_MEASURE = re.compile(r"-?[0-9]{1,6}")
_FONT_VALUE = re.compile(r"[\w .+,-]{1,80}")


def clean(value):
    return _ILLEGAL.sub("", str(value if value is not None else ""))


def apply_column_widths(table, declared, template_table=None):
    """Scale complete percentage headers to the available page or cell width."""
    columns = list(table.columns)
    if not columns or len(declared) != len(columns):
        return
    if template_table is not None:
        grid = _child(template_table, "tblGrid")
        if grid is not None and len(grid) == len(columns):
            return
    weights = []
    for value in declared:
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,2})?%", value):
            value = float(value[:-1])
        if not isinstance(value, (int, float)) or not 0 < value <= 100:
            return
        weights.append(value)
    available = sum(column.width.twips for column in columns)
    total = sum(weights)
    widths = [round(available * weight / total) for weight in weights]
    widths[-1] += available - sum(widths)
    lengths = [Twips(width) for width in widths]
    table.autofit = False
    for column, length in zip(columns, lengths, strict=True):
        column.width = length
    for row in table._tbl.tr_lst:
        for cell, length in zip(row.tc_lst, lengths):
            cell.width = length


def label_key(text):
    """Canonical identifier for known headings and placeholders in either language."""
    plain = normalize("NFKD", text).casefold()
    return "".join(char for char in plain if char.isalnum())


def _shown_text(node):
    if node is None:
        return ""
    # Field instructions, deleted text and drawing descriptions supply no anchors.
    return "".join(n.text or "" for n in node.iter(qn("w:t"))).strip()


def _key(node):
    text = _shown_text(node)
    field = _FIELD.fullmatch(text)
    return label_key(field.group(1) if field else text)


def _child(node, name):
    return node.find(qn("w:" + name)) if node is not None else None


def _value(node, name="val"):
    return node.get(qn("w:" + name)) if node is not None else None


def _format_node(source):
    name = source.tag.removeprefix(_W)
    node = OxmlElement("w:" + name)
    for attr, value in source.attrib.items():
        if not attr.startswith(_W):
            continue
        key = attr.removeprefix(_W)
        if name == "rFonts" and key in _FONT_ATTRS and _FONT_VALUE.fullmatch(value):
            node.set(attr, value)
        elif key in _MEASURE_ATTRS:
            if _MEASURE.fullmatch(value):
                node.set(attr, value)
        elif key in _FORMAT_ATTRS and (
            value in _FORMAT_VALUES
            or _FORMAT_NUMBER.fullmatch(value)
            or re.fullmatch(r"pct[0-9]{1,2}", value)
        ):
            node.set(attr, value)
    if name == "color" and re.fullmatch(r"[0-9a-fA-F]{6}", _value(node) or ""):
        for attr in ("themeColor", "themeTint", "themeShade"):
            node.attrib.pop(qn("w:" + attr), None)
    if name == "shd" and re.fullmatch(r"[0-9a-fA-F]{6}", _value(node, "fill") or ""):
        for attr in ("themeFill", "themeFillTint", "themeFillShade"):
            node.attrib.pop(qn("w:" + attr), None)
    for child in source:
        if child.tag in _NESTED:
            node.append(_format_node(child))
    return node


def _apply_properties(target, source, allowed):
    for child in () if source is None else source:
        if not isinstance(child.tag, str) or not child.tag.startswith(_W):
            continue
        if child.tag.removeprefix(_W) not in allowed:
            continue
        copy = _format_node(child)
        # A malformed model's incomplete page dimensions must leave the generic page usable.
        if child.tag == qn("w:pgSz") and not all(
            re.fullmatch(r"[0-9]{1,6}", _value(copy, name) or "") for name in ("h", "w")
        ):
            continue
        if child.attrib and not copy.attrib and not len(copy):
            continue
        old = target.find(child.tag)
        if old is not None:
            target.replace(old, copy)
        else:
            target.append(copy)


def _parse_template(payload):
    """Read the layout parts alone, with bounded expansion for direct renderer calls."""
    try:
        with ZipFile(BytesIO(payload)) as archive:
            parts = []
            for name in ("word/document.xml", "word/styles.xml"):
                try:
                    info = archive.getinfo(name)
                except KeyError:
                    parts.append(None)
                    continue
                if info.file_size > 16 * 1024 * 1024:
                    raise ValueError("The Word model's layout is too large.")
                parts.append(parse_xml(archive.read(info)))
        body = _child(parts[0], "body")
        if body is None:
            raise ValueError("The Word model does not contain a document body.")
        return body, parts[1]
    except (BadZipFile, XMLSyntaxError, RuntimeError, NotImplementedError) as exc:
        raise ValueError("The Word model is unavailable or invalid.") from exc


class WordLayout:
    """Recognize the generated document's anchors and copy formatting only."""

    def __init__(self, payload, aliases=(), *, neutral_fonts=False):
        self.doc = Document()
        self._default_section = deepcopy(self.doc.element.body.sectPr)
        self.source, styles = _parse_template(payload)
        if neutral_fonts:
            for root in (self.source, styles):
                if root is not None:
                    for fonts in root.iter(qn("w:rFonts")):
                        for attribute in _FONT_ATTRS:
                            fonts.attrib.pop(qn("w:" + attribute), None)
        self._styles = {
            _value(style, "styleId"): style
            for style in (() if styles is None else styles)
            if style.tag == qn("w:style")
        }
        self._style_names = {
            label_key(_value(_child(style, "name")) or ""): style_id
            for style_id, style in self._styles.items()
        }
        self._normal = self._style_names.get("normal", "Normal")
        self.samples = {}
        self.table_samples = []
        self.breaks = defaultdict(list)
        self.page_breaks = set()
        self.title_sample = None
        self.paragraph_sample = None
        self._cover = []
        self._heading_styles = {}
        self._apply_defaults(_child(styles, "docDefaults"))
        keys = {label_key(alias): role for alias, role in dict(aliases).items()}
        geometries = [
            section
            for node in self.source
            for section in [_child(_child(node, "pPr"), "sectPr")]
            if section is not None
        ]
        geometries.append(_child(self.source, "sectPr"))
        self._set_geometry(geometries[0])
        position = 0
        pending = []
        page_break = False
        active = None
        for node in self.source:
            if node.tag == qn("w:p"):
                key = _key(node)
                role = keys.get(key)
                if role is not None and role not in self.samples:
                    self.samples[role] = node
                    active = role
                    if pending:
                        self.breaks[role] = pending
                        pending = []
                    if page_break:
                        self.page_breaks.add(role)
                self._scan_paragraph(node, key, role)
                if key:
                    page_break = False
                if any(_value(br, "type") == "page" for br in node.iter(qn("w:br"))):
                    page_break = True
                if _child(_child(node, "pPr"), "sectPr") is not None:
                    position += 1
                    pending.append(geometries[position])
            elif node.tag == qn("w:tbl"):
                self.table_samples.append((active, node))
        self._apply_heading_styles()

    def _style_chain(self, style_id):
        chain = []
        while style_id in self._styles and len(chain) < 20:
            style = self._styles[style_id]
            chain.append(style)
            style_id = _value(_child(style, "basedOn"))
        return reversed(chain)

    def _apply_defaults(self, defaults):
        style = self.doc.styles["Normal"].element
        for kind, allowed in (("pPr", _PARAGRAPH), ("rPr", _RUN)):
            default = _child(_child(defaults, kind + "Default"), kind)
            target = getattr(style, "get_or_add_" + kind)()
            _apply_properties(target, default, allowed)
            for source in self._style_chain(self._normal):
                _apply_properties(target, _child(source, kind), allowed)

    def _scan_paragraph(self, node, key, role):
        if not key:
            return
        props = _child(node, "pPr")
        style_id = _value(_child(props, "pStyle"))
        style = self._styles.get(style_id)
        style_name = label_key(_value(_child(style, "name")) or "")
        outline = _value(_child(props, "outlineLvl"))
        if outline is None:
            outline = _value(_child(_child(style, "pPr"), "outlineLvl"))
        conventional = re.fullmatch(r"(?:heading|titre)([1-9])", style_name)
        if conventional:
            self._heading_styles.setdefault(int(conventional.group(1)), node)
        elif outline is not None and outline in "012345678":
            self._heading_styles.setdefault(int(outline) + 1, node)
        elif style_name in {"title", "titre"} and self.title_sample is None:
            self.title_sample = node
        elif (
            role is None and self.paragraph_sample is None and style_id not in (None, self._normal)
        ):
            self.paragraph_sample = node
        if len(self._cover) < 6 and not self.table_samples and not self._heading_styles:
            self._cover.append(node)

    def _apply_heading_styles(self):
        for level in range(1, 10):
            target = self.doc.styles[f"Heading {level}"].element
            style_id = self._style_names.get(f"heading{level}") or self._style_names.get(
                f"titre{level}"
            )
            for style in self._style_chain(style_id):
                _apply_properties(target.get_or_add_pPr(), _child(style, "pPr"), _PARAGRAPH)
                _apply_properties(target.get_or_add_rPr(), _child(style, "rPr"), _RUN)

    def _set_geometry(self, section):
        if section is None:
            return
        body = self.doc.element.body
        target = deepcopy(self._default_section)
        body.replace(body.sectPr, target)
        _apply_properties(target, section, _SECTION)

    def before(self, role, *, paged=False):
        """Insert a model break only where the current document has a matching role."""
        for section in self.breaks.pop(role, ()):
            self.doc.add_section()
            self._set_geometry(section)
        if not paged and role in self.page_breaks:
            self.doc.add_page_break()

    def paragraph(self, value, *, role=None, style=None, cover_index=None):
        p = self.doc.add_paragraph(style=style)
        level = int(style[-1]) if style and style.startswith("Heading ") else None
        sample = self.samples.get(role)
        if sample is None and level:
            sample = self._heading_styles.get(level)
        if sample is None and style == "Title":
            sample = self.title_sample
        if sample is None and cover_index is not None and cover_index < len(self._cover):
            sample = self._cover[cover_index]
        if sample is None and style is None and cover_index is None:
            sample = self.paragraph_sample
        self._set_paragraph(p, value, sample)
        return p

    def _set_paragraph(self, paragraph, value, sample):
        run = paragraph.add_run(clean(value))
        if sample is None:
            return
        props = _child(sample, "pPr")
        style_id = _value(_child(props, "pStyle"))
        source_run = next((r for r in sample.iter(qn("w:r")) if _shown_text(r)), None)
        char_style = _value(_child(_child(source_run, "rPr"), "rStyle"))
        for style in self._style_chain(style_id):
            _apply_properties(paragraph._p.get_or_add_pPr(), _child(style, "pPr"), _PARAGRAPH)
            _apply_properties(run._r.get_or_add_rPr(), _child(style, "rPr"), _RUN)
        _apply_properties(paragraph._p.get_or_add_pPr(), props, _PARAGRAPH)
        for style in self._style_chain(char_style):
            _apply_properties(run._r.get_or_add_rPr(), _child(style, "rPr"), _RUN)
        _apply_properties(run._r.get_or_add_rPr(), _child(source_run, "rPr"), _RUN)

    @staticmethod
    def _grid(table):
        grid = _child(table, "tblGrid")
        return [] if grid is None else list(grid)

    def select_table(self, rows, *, role=None):
        """Prefer matching labels, then a table under the same heading or with the same width."""
        if not self.table_samples:
            return None
        labels = {label_key(clean(cell)) for row in rows[:8] for cell in row if cell}
        columns = max(map(len, rows))
        best, best_score = None, (False, 0, False)
        for anchor, table in self.table_samples:
            first = table.findall(qn("w:tr"))[:4]
            known = {_key(cell) for tr in first for cell in tr.findall(qn("w:tc"))}
            score = (
                role is not None and role == anchor,
                len(labels & known),
                columns == len(self._grid(table)),
            )
            if score > best_score:
                best, best_score = table, score
        return best

    def format_table(self, table, source):
        if source is None:
            return
        src_cols = self._grid(source)
        dst_cols = list(table._tbl.tblGrid)
        same_width = len(src_cols) == len(dst_cols)
        props = _child(source, "tblPr")
        style_id = _value(_child(props, "tblStyle"))
        for style in self._style_chain(style_id):
            _apply_properties(table._tbl.tblPr, _child(style, "tblPr"), _TABLE)
        _apply_properties(table._tbl.tblPr, props, _TABLE)
        if same_width:
            for old, new in zip(src_cols, dst_cols, strict=True):
                width = _value(old, "w")
                if width and re.fullmatch(r"[0-9]{1,6}", width):
                    new.set(qn("w:w"), width)

        model_rows = source.findall(qn("w:tr"))
        for index, row in enumerate(table.rows):
            if not model_rows:
                break
            tr = model_rows[min(index, len(model_rows) - 1)]
            src_cells = tr.findall(qn("w:tc"))
            dst_cells = list({cell._tc: cell for cell in row.cells}.values())
            if len(src_cells) != len(dst_cells):
                tr = next(
                    (
                        sample
                        for sample in model_rows
                        if len(sample.findall(qn("w:tc"))) == len(dst_cells)
                    ),
                    tr,
                )
                src_cells = tr.findall(qn("w:tc"))
            if not src_cells:
                continue
            row_pr = row._tr.get_or_add_trPr()
            _apply_properties(row_pr, _child(tr, "trPr"), _ROW)
            height = _child(row_pr, "trHeight")
            if height is not None and _value(height, "hRule") == "exact":
                height.set(qn("w:hRule"), "atLeast")
            for i, cell in enumerate(dst_cells):
                src = src_cells[i * len(src_cells) // len(dst_cells)]
                allowed = (
                    _CELL if same_width and len(src_cells) == len(dst_cells) else _CELL - {"tcW"}
                )
                _apply_properties(cell._tc.get_or_add_tcPr(), _child(src, "tcPr"), allowed)
                p = cell.paragraphs[0]
                value = p.text
                bold = p.runs[0].bold if p.runs else None
                p.clear()
                self._set_paragraph(p, value, _child(src, "p"))
                if bold is not None and p.runs[0].bold is None:
                    p.runs[0].bold = bold

    def reference_tables(self, columns, titles):
        """Identify a complete form from its grid and generated form labels."""
        tables = [table for _, table in self.table_samples]
        if tuple(len(self._grid(table)) for table in tables) != tuple(columns):
            return ()
        keys = {_key(_child(_child(table, "tr"), "tc")) for table in tables}
        if len(keys & {label_key(title) for title in titles}) < 2:
            return ()
        return tables
