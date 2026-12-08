"""Import the editable text of an ODT without rendering or opening its ancillary files."""

import re
import stat
import struct
import zlib
from html import escape
from io import BytesIO, StringIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from lxml import etree

from fireblade.core.case_package import safe_member
from fireblade.core.client_report import MAX_BYTES

MIME = "application/vnd.oasis.opendocument.text"
MAX_UPLOAD = 16 * 1024**2
MAX_EXPANDED = 64 * 1024**2
MAX_MEMBERS = 256
MAX_NODES = 200_000
MAX_DEPTH = 64
_PARTS = {
    "mimetype",
    "content.xml",
    "styles.xml",
    "meta.xml",
    "settings.xml",
    "manifest.rdf",
    "META-INF/manifest.xml",
    "Thumbnails/thumbnail.png",
    "layout-cache",
}
_BASE = "urn:oasis:names:tc:opendocument:xmlns:"
OFFICE, TEXT, TABLE, STYLE, FO = (
    "{" + _BASE + alias + ":1.0}"
    for alias in ("office", "text", "table", "style", "xsl-fo-compatible")
)
XLINK = "{http://www.w3.org/1999/xlink}"
_INVALID = "Choose a readable, unencrypted OpenDocument Text (.odt) file."
_UNSUPPORTED = "This ODT file contains unsupported active, linked or embedded content. Import a text-only copy."
_LIMIT = "This ODT file exceeds the import size or complexity limits."


def _content(stream):
    body = stream.read(MAX_UPLOAD + 1)
    if len(body) > MAX_UPLOAD:
        raise ValueError("The ODT file exceeds 16 MiB.")
    # Reject large or split central directories before ZipFile builds its member objects.
    offset = body.rfind(b"PK\x05\x06", max(0, len(body) - 65_557))
    if offset < 0 or offset + 22 > len(body):
        raise ValueError(_INVALID)
    disk, start_disk, entries, total, size, start, comment = struct.unpack_from(
        "<4H2LH", body, offset + 4
    )
    if (
        disk
        or start_disk
        or entries != total
        or start + size != offset
        or offset + 22 + comment != len(body)
    ):
        raise ValueError(_INVALID)
    if total > MAX_MEMBERS or size > 256 * 1024:
        raise ValueError(_LIMIT)
    try:
        with ZipFile(BytesIO(body)) as package:
            items = package.infolist()
            if len(items) != total or sum(item.file_size for item in items) > MAX_EXPANDED:
                raise ValueError(_LIMIT)
            seen = set()
            for item in items:
                name = item.orig_filename.removesuffix("/") if item.is_dir() else item.orig_filename
                try:
                    safe_member(name)
                except ValueError as exc:
                    raise ValueError(_INVALID) from exc
                kind = stat.S_IFMT(item.external_attr >> 16)
                if (
                    name.casefold() in seen
                    or kind not in (0, stat.S_IFDIR, stat.S_IFREG)
                    or item.flag_bits & 1
                    or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                ):
                    raise ValueError(_INVALID)
                seen.add(name.casefold())
                if item.is_dir() and (
                    name in ("META-INF", "Thumbnails", "Configurations2")
                    or name.startswith("Configurations2/")
                ):
                    continue
                if item.is_dir() or name not in _PARTS:
                    raise ValueError(_UNSUPPORTED)
            if (
                package.getinfo("mimetype").file_size != len(MIME)
                or package.read("mimetype") != MIME.encode()
            ):
                raise ValueError(_INVALID)
            if package.getinfo("content.xml").file_size > MAX_BYTES:
                raise ValueError(_LIMIT)
            return package.read("content.xml")
    except (BadZipFile, KeyError, NotImplementedError, RuntimeError, EOFError, zlib.error) as exc:
        raise ValueError(_INVALID) from exc


def _safe_element(item, allow_link):
    if item.tag.startswith(
        (
            "{" + _BASE + "script:",
            "{" + _BASE + "form:",
            "{" + _BASE + "drawing:",
            "{http://www.w3.org/2001/XInclude}",
        )
    ) or item.tag in (
        OFFICE + "binary-data",
        OFFICE + "event-listeners",
        TEXT + "section-source",
    ):
        raise ValueError(_UNSUPPORTED)
    for attr, value in item.attrib.items():
        if attr in (
            TEXT + "formula",
            TABLE + "formula",
            "{http://www.w3.org/XML/1998/namespace}base",
        ):
            raise ValueError(_UNSUPPORTED)
        if attr == XLINK + "href" and not (
            item.tag == TEXT + "a" and (value.startswith("#") or allow_link(value))
        ):
            raise ValueError(_UNSUPPORTED)
        if (
            attr == XLINK + "actuate"
            and value != "onRequest"
            or attr == XLINK + "show"
            and value == "embed"
        ):
            raise ValueError(_UNSUPPORTED)


def _tree(data, allow_link):
    parser = etree.XMLPullParser(
        events=("start", "end", "pi"),
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        attribute_defaults=False,
        huge_tree=False,
        recover=False,
        remove_comments=True,
    )
    depth = nodes = 0
    try:
        for offset in range(0, len(data), 16_384):
            parser.feed(data[offset : offset + 16_384])
            for event, item in parser.read_events():
                if event == "end":
                    if item.tag == OFFICE + "scripts" and (len(item) or (item.text or "").strip()):
                        raise ValueError(_UNSUPPORTED)
                    depth -= 1
                    continue
                if event == "pi":
                    raise ValueError(_UNSUPPORTED)
                depth += 1
                nodes += 1
                if depth > MAX_DEPTH or nodes > MAX_NODES:
                    raise ValueError(_LIMIT)
                if depth == 1 and (
                    item.tag != OFFICE + "document-content" or item.getroottree().docinfo.doctype
                ):
                    raise ValueError(_INVALID)
                if depth == 2 and item.tag not in (
                    OFFICE + "scripts",
                    OFFICE + "automatic-styles",
                    OFFICE + "font-face-decls",
                    OFFICE + "body",
                ):
                    raise ValueError(_UNSUPPORTED)
                _safe_element(item, allow_link)
        root = parser.close()
    except etree.XMLSyntaxError as exc:
        raise ValueError(_INVALID) from exc
    bodies = root.findall(OFFICE + "body")
    if len(bodies) != 1 or len(bodies[0]) != 1 or bodies[0][0].tag != OFFICE + "text":
        raise ValueError(_INVALID)
    return root, bodies[0][0]


def _number(node, attr, maximum, default=1):
    value = node.get(attr)
    if value is None:
        return default
    if not re.fullmatch(r"[0-9]{1,6}", value) or not 1 <= int(value) <= maximum:
        raise ValueError(_LIMIT)
    return int(value)


class _Body:
    def __init__(self, root):
        self.out = StringIO()
        self.size = self.elements = 0
        self.styles = {}
        self.lists = {}
        self.cache = {}
        auto = root.find(OFFICE + "automatic-styles")
        if auto is None:
            return
        for style in auto:
            name = style.get(STYLE + "name", "")
            if style.tag == STYLE + "style" and style.get(STYLE + "family") in (
                "paragraph",
                "text",
            ):
                self.styles[name] = style
            elif style.tag == TEXT + "list-style":
                levels = {}
                for level in style:
                    if level.tag in (
                        TEXT + "list-level-style-number",
                        TEXT + "list-level-style-bullet",
                    ):
                        levels[_number(level, TEXT + "level", 10)] = (
                            "ol" if level.tag.endswith("-number") else "ul",
                            _number(level, TEXT + "start-value", 9999),
                        )
                self.lists[name] = levels

    def emit(self, text):
        self.size += len(text.encode("utf-8"))
        if self.size > MAX_BYTES:
            raise ValueError(_LIMIT)
        self.out.write(text)

    def css(self, name):
        if name in self.cache:
            return self.cache[name]
        chain = []
        label = name
        while label in self.styles:
            if label in chain or len(chain) >= 32:
                raise ValueError(_LIMIT)
            chain.append(label)
            label = self.styles[label].get(STYLE + "parent-style-name", "")
        css = {}
        break_before = break_after = False
        if label in ("Strong_20_Emphasis", "Strong Emphasis"):
            css["font-weight"] = "bold"
        if label == "Emphasis":
            css["font-style"] = "italic"
        for key in reversed(chain):
            for props in self.styles[key]:
                if props.tag not in (STYLE + "text-properties", STYLE + "paragraph-properties"):
                    continue
                if props.tag == STYLE + "paragraph-properties":
                    before, after = props.get(FO + "break-before"), props.get(FO + "break-after")
                    if before is not None:
                        break_before = before == "page"
                    if after is not None:
                        break_after = after == "page"
                for attr in (
                    "font-weight",
                    "font-style",
                    "color",
                    "background-color",
                    "font-size",
                    "text-align",
                ):
                    value = props.get(FO + attr)
                    if value and len(value) <= 64 and ";" not in value:
                        css[attr] = value
                decor = []
                for attr, kind in [
                    ("text-underline-style", "underline"),
                    ("text-line-through-style", "line-through"),
                ]:
                    if props.get(STYLE + attr, "none") != "none":
                        decor.append(kind)
                if decor:
                    css["text-decoration"] = " ".join(decor)
        value = "; ".join(key + ": " + val for key, val in css.items())
        self.cache[name] = (value, label, break_before, break_after)
        return self.cache[name]

    def children(self, item, *, depth=0, list_style="", header=False, inline=False):
        if item.text and (inline or item.text.strip()):
            self.emit(escape(item.text, quote=False))
        for child in item:
            self.element(child, depth=depth, list_style=list_style, header=header, inline=inline)
            if child.tail and (inline or child.tail.strip()):
                self.emit(escape(child.tail, quote=False))

    def element(self, item, *, depth, list_style, header, inline):
        self.elements += 1
        if self.elements > MAX_NODES:
            raise ValueError(_LIMIT)
        tag = item.tag
        attrs = ""
        repeats = 1
        break_before = break_after = False
        if tag in (
            TEXT + "sequence-decls",
            TEXT + "bookmark",
            TEXT + "bookmark-start",
            TEXT + "bookmark-end",
            TEXT + "reference-mark",
            TEXT + "reference-mark-start",
            TEXT + "reference-mark-end",
            TABLE + "table-column",
            TABLE + "covered-table-cell",
        ):
            return
        if tag == TEXT + "s" or tag == TEXT + "tab":
            spaces = " " * _number(item, TEXT + "c", 2048) if tag == TEXT + "s" else "\t"
            self.emit('<span style="white-space: pre-wrap">' + spaces + "</span>")
            return
        if tag == TEXT + "soft-page-break":
            # This is a layout hint from the previous renderer, not an
            # authored break. Explicit page properties below carry intent.
            return
        if tag == TEXT + "line-break":
            self.emit("<br>")
            return
        if tag in (TEXT + "p", TEXT + "h", TEXT + "span"):
            css, parent, before, after = self.css(item.get(TEXT + "style-name", ""))
            if tag != TEXT + "span":
                break_before, break_after = before, after
            kind = "p" if tag == TEXT + "p" else "span"
            if tag == TEXT + "h":
                kind = "h" + str(min(6, _number(item, TEXT + "outline-level", 10)))
            elif tag == TEXT + "p" and parent == "Title":
                kind = "h1"
            if css:
                attrs = ' style="' + escape(css, quote=True) + '"'
            inline = True
        elif tag == TEXT + "list":
            depth += 1
            list_style = item.get(TEXT + "style-name", list_style)
            kind, start = self.lists.get(list_style, {}).get(depth, ("ul", 1))
            first = item.find(TEXT + "list-item")
            if first is not None:
                start = _number(first, TEXT + "start-value", 9999, start)
            if kind == "ol" and start != 1:
                attrs = f' start="{start}"'
        elif tag in (TEXT + "list-item", TEXT + "list-header"):
            kind = "li"
        elif tag == TABLE + "table":
            kind = "table"
        elif tag in (TABLE + "table-header-rows", TABLE + "table-rows"):
            header = tag == TABLE + "table-header-rows"
            kind = "thead" if header else "tbody"
        elif tag == TABLE + "table-row":
            kind = "tr"
            repeats = _number(item, TABLE + "number-rows-repeated", 1000)
        elif tag == TABLE + "table-cell":
            kind = "th" if header else "td"
            repeats = _number(item, TABLE + "number-columns-repeated", 1000)
            for attr, html_attr in [
                ("number-columns-spanned", "colspan"),
                ("number-rows-spanned", "rowspan"),
            ]:
                n = _number(item, TABLE + attr, 100)
                if n > 1:
                    attrs += f' {html_attr}="{n}"'
        elif tag == TEXT + "section":
            kind = "section"
        elif tag == TEXT + "a":
            href = item.get(XLINK + "href", "")
            kind = "span" if not href or href.startswith("#") else "a"
            if kind == "a":
                attrs = ' href="' + escape(href, quote=True) + '"'
        elif tag in (
            TABLE + "table-column-group",
            TABLE + "table-columns",
            TABLE + "table-row-group",
        ):
            self.children(item, depth=depth, list_style=list_style, header=header, inline=False)
            return
        else:
            raise ValueError(_UNSUPPORTED)
        for _ in range(repeats):
            self.elements += 1
            if self.elements > MAX_NODES:
                raise ValueError(_LIMIT)
            if break_before:
                self.emit('<div class="page-break"></div>')
            self.emit("<" + kind + attrs + ">")
            self.children(item, depth=depth, list_style=list_style, header=header, inline=inline)
            self.emit("</" + kind + ">")
            if break_after:
                self.emit('<div class="page-break"></div>')


def editable_body(stream, *, allow_link):
    root, text = _tree(_content(stream), allow_link)
    body = _Body(root)
    body.children(text)
    value = body.out.getvalue()
    if not value:
        raise ValueError("The ODT file has no editable text, lists or tables.")
    return value
