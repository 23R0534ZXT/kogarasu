"""Read the files a forensic parser ignores: plain text and saved HTML pages.

A seized tree always contains files that matter to the investigation but carry no
artefact: a saved web page, an email exported as text, a note, a printer spool. They
are not evidence of execution, but they are evidence, and leaving them unread means
the examiner has to open another tool and remember what was inside.

This reader turns them into the same shape as every other source: one row per line,
with the file it came from, so the timeline, the search and the report keep working.
Structured text exports keep the raw lines beside their detected table, log or
key/value fields. Timestamps come from the source text.
"""

import codecs
import csv
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from itertools import islice
from pathlib import Path

from fireblade.core.encodings import filesystem_display

HEADERS = ("Source", "Ligne", "Horodatage", "Texte", "Lien")
HOST_HEADERS = ("Source", "Line", "Timestamp", "Text", "Link")
STRUCTURED_SUFFIXES = {".txt", ".text", ".log", ".out", ".lst", ".psv", ".md", ".conf", ".ini"}
DELIMITERS = ("\t", ";", "|", ",")
LAYOUT_LINES = 64
MAX_FIELDS = 256
MAX_STRUCTURED_LINE = 64 * 1024
MAX_QUOTED_LINES = 64

HEADER_NAME = re.compile(r"^[^\W\d][\w .:/()%+#@-]{0,79}$", re.UNICODE)
COMMON_HEADING = re.compile(
    r"\b(?:account|action|address|adresse|category|chemin|code|computer|compte|count|date|description|duration|event|file|fichier|heure|host|hôte|id|ip|level|message|name|nom|ordinateur|owner|path|pid|port|process|result|size|source|state|status|statut|time|timestamp|type|user|utilisateur|valeur|value)\b",
    re.I,
)
TYPED_VALUE = re.compile(
    r"^(?:[+-]?\d+(?:[.,]\d+)?(?:e[+-]?\d+)?|(?:0x)?[0-9a-f]{16,}|(?:\d{1,3}\.){3}\d{1,3}|true|false|null|\d{4}-\d{2}-\d{2}(?:[ T].*)?)$",
    re.I,
)
RULER = re.compile(r"^\s*[-=]{2,}(?:\s+[-=]{2,})*\s*$")
MARKDOWN_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")
FIXED_GAPS = re.compile(r" {2,}")
SYSLOG_DATE = re.compile(
    r"^\s*(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}(?=\s)",
    re.I,
)

TEXT_SUFFIXES = (
    ".txt",
    ".log",
    ".md",
    ".text",
    ".csv",
    ".conf",
    ".ini",
    ".yaml",
    ".yml",
    ".json",
    ".xml",
    ".rtf",
    ".eml",
    ".msg",
    ".nfo",
    ".lst",
    ".dat.txt",
)
HTML_SUFFIXES = (".html", ".htm", ".xhtml", ".mht", ".mhtml")

# Saved pages are read whole, but a page is not supposed to be a disk image.
LIMIT_PAGE_BYTES = 16 * 1024 * 1024
LIMIT_BYTES = 8 * 1024 * 1024
LIMIT_LINES = 200000

# A byte-order mark is a promise about the encoding, not a guess. Windows writes
# UTF-16 with one whenever PowerShell redirects output or Notepad saves "Unicode",
# and a reader that ignores it shows every second byte as a NUL.
BOMS = (
    (b"\xff\xfe\x00\x00", "utf-32"),
    (b"\x00\x00\xfe\xff", "utf-32"),
    (b"\xff\xfe", "utf-16"),
    (b"\xfe\xff", "utf-16"),
    (b"\xef\xbb\xbf", "utf-8-sig"),
)

CHARSET = re.compile(r'(?:^|;)\s*charset\s*=\s*["\']?([\w.-]+)', re.IGNORECASE)
XML_ENCODING = re.compile(rb"""^<\?xml\s+[^?>]*?\bencoding\s*=\s*["']([\w.-]+)["']""")

# A leading date is worth keeping as a column, but only when it is unambiguous:
# the reader never guesses a year, and never fills a timestamp from the file name.
LEADING_DATE = re.compile(
    r"^\s*\[?(?P<stamp>(?:\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?"
    r"|\d{2}/\d{2}/\d{4} \d{2}:\d{2}(?::\d{2})?"
    r"|\d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2}))"
)

KEY_VALUE = re.compile(r"^\s*([^\W\d][\w .()/\-]{0,63}?)\s*(?:=|:(?=\s|$))\s*(.*)$")
LOG_LEVEL = re.compile(
    r"^\s*\]?\s*\[?(TRACE|DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|CRITICAL|FATAL)\b"
    r"\]?\s*(?:[-:]\s*)?(.*)$",
    re.I,
)

SYSLOG_MESSAGE = re.compile(
    r"^\s+(?P<Host>[\w.-]+)\s+(?P<Process>[\w./-]+)(?:\[(?P<PID>\d+)\])?:\s*(?P<Message>.*)$"
)
BLOCK_TAGS = ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "td", "th", "dt", "dd")


class PageText(HTMLParser):
    """Visible text and links of a saved page, without a browser or a dependency."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.links = []
        self.title = ""
        self.charset = None
        self._in_title = False
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "meta" and self.charset is None:
            name = attributes.get("charset")
            if not name and (attributes.get("http-equiv") or "").casefold() == "content-type":
                match = CHARSET.search(attributes.get("content") or "")
                name = match[1] if match else None
            if name:
                try:
                    self.charset = codecs.lookup(name.strip()).name
                except LookupError:
                    pass
        elif tag == "a":
            href = attributes.get("href")
            if href:
                self.links.append(href.strip())
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
            self.parts.append("\n")
        elif tag in BLOCK_TAGS:
            # A following inline/plain text node belongs outside this block.
            # Without the closing boundary "Section" and "Summary" concatenate.
            self.parts.append("\n")

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title += data
        self.parts.append(data)

    def text(self):
        # HTMLParser(convert_charrefs=True) already decodes entities. A second
        # unescape changes literal document text, e.g. &amp;lt; into "<".
        raw = "".join(self.parts)
        lines = (" ".join(line.split()) for line in raw.splitlines())
        return [line for line in lines if line]


def sniff(path):
    """What the file is, by suffix first and by content when the suffix lies."""
    try:
        return _sniff(path)
    except OSError:
        return None


def _sniff(path):
    path = Path(path)
    suffix = path.suffix.casefold()
    with path.open("rb") as stream:
        head = stream.read(2048)
    probe = head
    declared = bom_encoding(head) or unicode_without_bom(head)
    if declared:
        text, _ = decode_bytes(head, declared, partial=True)
        probe = text.encode("utf-8", "ignore")
    if suffix in (".mht", ".mhtml"):
        # MIME related parts may themselves contain binary data.
        return "html"
    if b"\0" in probe:
        return None
    if suffix in HTML_SUFFIXES:
        return "html"
    if suffix in TEXT_SUFFIXES:
        return "text"
    lowered = probe.lower()
    if b"<html" in lowered or b"<!doctype html" in lowered:
        return "html"
    return "text" if decodes(head) else None


def bom_encoding(data):
    """The encoding a byte-order mark declares, or None."""
    for mark, encoding in BOMS:
        if data.startswith(mark):
            return encoding
    return None


def unicode_without_bom(data):
    """Recognize unmarked UTF-16/32 only when the decoded sample looks printable."""
    sample = data[:4096]
    if len(sample) < 8 or b"\0" not in sample:
        return None
    wide = sample[: len(sample) // 4 * 4]
    if wide[:4].count(0) >= 2:
        for encoding in ("utf-32-le", "utf-32-be"):
            try:
                decoded = wide.decode(encoding)
            except UnicodeDecodeError:
                continue
            if sum(ch.isprintable() or ch in "\r\n\t" for ch in decoded) >= len(decoded) * 0.95:
                return encoding
    return utf16_without_bom(sample)


def utf16_without_bom(data):
    """Recognize alternating zero bytes only when the decoded sample looks printable."""
    sample = data[:4096]
    sample = sample[: len(sample) // 2 * 2]
    if len(sample) < 8 or b"\0" not in sample:
        return None
    for encoding, high, low in (("utf-16-le", 1, 0), ("utf-16-be", 0, 1)):
        high_bytes, low_bytes = sample[high::2], sample[low::2]
        if (
            high_bytes.count(0) < len(high_bytes) * 0.55
            or low_bytes.count(0) > len(low_bytes) * 0.05
        ):
            continue
        decoded = sample.decode(encoding, errors="replace")
        if sum(ch.isprintable() or ch in "\r\n\t" for ch in decoded) >= len(decoded) * 0.95:
            return encoding
    return None


def page_encoding(data):
    """The charset a saved page declares, when it declares a usable one."""
    sample = data[:4096]
    if b"charset" not in sample.lower():
        return None
    parser = PageText()
    parser.feed(sample.decode("latin-1"))
    return parser.charset


def decode_bytes(data, encoding=None, *, partial=False, force_encoding=False):
    """Text and the encoding it took: BOM, then the declared one, UTF-8, cp1252."""
    if force_encoding and encoding and encoding != "auto":
        # An examiner's explicit re-read is not an automatic detector. Refuse an invalid
        # codec/read instead of silently falling back to a different interpretation.
        codec = (
            "utf-8-sig" if encoding == "utf-8" and data.startswith(b"\xef\xbb\xbf") else encoding
        )
        decoder = codecs.getincrementaldecoder(codec)(errors="strict")
        text = decoder.decode(data, final=not partial)
        return text.removeprefix("\ufeff") if codec.startswith("utf-") else text, codec
    declared = bom_encoding(data) or encoding or unicode_without_bom(data) or xml_encoding(data)
    if declared and declared != "auto":
        try:
            decoder = codecs.getincrementaldecoder(declared)(errors="replace")
            return decoder.decode(data, final=not partial), declared
        except (UnicodeError, LookupError):
            pass
    try:
        # A deliberate byte cap is not a decoding error. Keep the complete
        # characters and report truncation separately instead of adding U+FFFD.
        decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
        return decoder.decode(data, final=not partial), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace"), "cp1252"


def decodes(data):
    """True when the bytes look like text: a BOM, UTF-8, or the French code page."""
    if bom_encoding(data):
        return True
    if data and sum(byte < 9 or 13 < byte < 32 for byte in data) >= len(data) * 0.02:
        return False
    for encoding in ("utf-8", "cp1252"):
        try:
            codecs.getincrementaldecoder(encoding)(errors="strict").decode(data, final=False)
            return True
        except UnicodeDecodeError:
            continue
    return False


def xml_encoding(data):
    declaration = XML_ENCODING.match(data[:4096])
    return declaration[1].decode("ascii") if declaration else None


def read_text(
    path, encoding=None, limit_bytes=None, limit_lines=None, *, force_encoding=False, data=None
):
    """Bound bytes and physical lines before materializing the decoded evidence."""
    byte_cap = LIMIT_BYTES if limit_bytes is None else limit_bytes
    if data is None:
        with Path(path).open("rb") as stream:
            data = stream.read(byte_cap + 1)
    raw = data[: byte_cap + 1]
    partial = len(raw) > byte_cap
    raw = raw[:byte_cap]
    text, used = decode_bytes(
        raw,
        encoding if encoding != "auto" else None,
        partial=partial,
        force_encoding=force_encoding,
    )
    with io.StringIO(text, newline=None) as incoming:
        lines = [line.removesuffix("\n") for line in islice(incoming, limit_lines)]
    return lines, used, len(raw)


def _fields(line, delimiter):
    if len(line) > MAX_STRUCTURED_LINE:
        return []
    try:
        return next(csv.reader([line], delimiter=delimiter, strict=True))
    except csv.Error:
        return []


@dataclass(frozen=True)
class TextLayout:
    kind: str = "text"
    start: int = 0
    header: int | None = None
    names: tuple = ()
    delimiter: str | None = None
    positions: tuple = ()
    markdown: bool = False


def _delimited_row(lines, start, delimiter):
    """Use a complete quoted record when one begins on this physical line."""
    line = lines[start]
    if len(line) > MAX_STRUCTURED_LINE:
        return [], start + 1
    try:
        return next(csv.reader([line], delimiter=delimiter, strict=True)), start + 1
    except csv.Error as error:
        if "unexpected end of data" not in str(error):
            return [], start + 1
    incoming = csv.reader(
        (f"{physical}\n" for physical in lines[start : start + MAX_QUOTED_LINES]),
        delimiter=delimiter,
        strict=True,
    )
    try:
        row = next(incoming)
    except csv.Error:
        return [], start + 1
    return row, start + incoming.line_num


def _fixed_fields(line, positions):
    if len(line) > MAX_STRUCTURED_LINE:
        return []
    if positions:
        ends = (*positions[1:], None)
        return [line[start:end].strip() for start, end in zip(positions, ends, strict=True)]
    return FIXED_GAPS.split(line.strip())


def _table_fields(lines, start, layout):
    line = lines[start]
    if layout.kind == "w3c":
        return line.split(), start + 1
    if layout.kind == "fixed-width":
        return _fixed_fields(line, layout.positions), start + 1
    if layout.markdown:
        content = line.strip().removeprefix("|")
        if content.endswith("|") and not content.endswith(r"\|"):
            content = content[:-1]
        return [
            field.strip().replace(r"\|", "|") for field in re.split(r"(?<!\\)\|", content)
        ], start + 1
    return _delimited_row(lines, start, layout.delimiter)


def _formatting_line(line, *, markdown=False):
    return bool(MARKDOWN_RULE.fullmatch(line) if markdown else RULER.fullmatch(line))


def _w3c_fields(line):
    prefix, _, values = line.lstrip().partition(":")
    fields = tuple(values.split())
    return fields if prefix.casefold() == "#fields" and 2 <= len(fields) <= MAX_FIELDS else ()


def _sample_record(lines, start, style, records):
    if start not in records:
        row, end = _table_fields(lines, start, style)
        # A row outside the supported widths still counts as a sampled record,
        # but cannot provide column names or align with a candidate header.
        fields = [field.strip() for field in row] if 2 <= len(row) <= MAX_FIELDS else []
        types = [bool(TYPED_VALUE.fullmatch(field)) for field in fields]
        records[start] = fields, end, types
    return records[start]


def _table_layout(lines, forced):
    sample = lines[:LAYOUT_LINES]
    indexes = [index for index, line in enumerate(sample) if line.strip()]
    if not indexes:
        return TextLayout()
    for index in indexes:
        if names := _w3c_fields(sample[index]):
            return TextLayout("w3c", index, index, names)

    first = indexes[0]
    directive = re.fullmatch(r"\s*sep=(.)\s*", sample[first], re.I)
    preferred = forced or (directive[1] if directive and directive[1] in DELIMITERS else None)
    candidates = (preferred,) if preferred else (*DELIMITERS, None)
    best, layout = None, TextLayout()
    following_lines = dict(zip(indexes, (*indexes[1:], len(sample)), strict=True))
    header_candidates = [index for index in indexes if not sample[index].lstrip().startswith("#")]
    for separator in candidates:
        if separator in DELIMITERS and not any(separator in line for line in sample):
            continue
        # Candidates with the same separator and formatting share their record
        # boundaries, including quoted records spanning several physical lines.
        parsed = {}
        for index in header_candidates[:12]:
            line = sample[index]
            if directive and index == first:
                continue
            following = following_lines[index]
            next_line = sample[following] if following < len(sample) else ""
            markdown = (
                separator == "|"
                and line.strip().startswith("|")
                and bool(MARKDOWN_RULE.fullmatch(next_line))
            )
            ruled = separator is None and bool(RULER.fullmatch(next_line))
            positions = (
                tuple(match.start() for match in re.finditer(r"[-=]{2,}", next_line))
                if ruled
                else ()
            )
            style = TextLayout(
                "delimited" if separator else "fixed-width",
                delimiter=separator,
                positions=positions,
                markdown=markdown,
            )
            records = parsed.setdefault((positions, markdown), {})

            fields, end, field_types = _sample_record(sample, index, style, records)
            width = len(fields)
            if not any(fields):
                continue
            other, formatted = [], markdown or ruled
            while end < len(sample):
                value = sample[end]
                if not value.strip() or _formatting_line(value, markdown=markdown):
                    end += 1
                    continue
                _row, end, row_types = _sample_record(sample, end, style, records)
                other.append(row_types)
            aligned = [row for row in other if len(row) == width]
            if not aligned and not formatted:
                continue
            header = (
                formatted
                or all(not value or HEADER_NAME.fullmatch(value) for value in fields)
                and (
                    bool(directive)
                    or any(COMMON_HEADING.search(value.replace("_", " ")) for value in fields)
                    or any(
                        name
                        and not field_types[column]
                        and sum(row[column] for row in aligned) * 2 > len(aligned)
                        for column, name in enumerate(fields)
                    )
                )
            )
            if other and len(aligned) * 4 < len(other) * 3 and not (formatted or preferred):
                # A recognized header and two matching rows still define a
                # table when a later row is malformed. Preserve its raw text
                # and report the gap instead of dropping every parsed field.
                if not (header and len(aligned) >= 2 and len(aligned) * 2 >= len(other)):
                    continue
            log = (
                LEADING_DATE.match(line)
                or SYSLOG_DATE.match(line)
                or LOG_LEVEL.match(line)
                or KEY_VALUE.match(line)
            )
            if log and not (
                formatted
                or preferred
                or separator
                and len(aligned) >= 2
                and not KEY_VALUE.match(line)
            ):
                continue
            # Commas and spaces occur in ordinary prose. A bare two-field sample
            # needs a recognizable heading, a typed value, or an explicit delimiter.
            if not (
                header
                or preferred
                or formatted
                or any(field_types)
                or any(map(any, aligned))
                or separator in {"\t", "|", ";"}
                and len(aligned) >= 2
            ):
                continue
            if not header and not formatted and len(aligned) < 2 and not preferred:
                continue
            names = tuple(
                fields if header else (f"Column {number}" for number in range(1, width + 1))
            )
            score = (len(aligned) + int(header), int(formatted), int(header), -index, width)
            if best is None or score > best:
                best = score
                layout = TextLayout(
                    style.kind,
                    index,
                    index if header else None,
                    names,
                    separator,
                    positions,
                    markdown,
                )
    return layout


def _column_names(names, reserved):
    used = {name.casefold() for name in reserved}
    result = []
    for position, name in enumerate(names, 1):
        name = name or f"Column {position}"
        label = name
        number = 1
        while label.casefold() in used:
            number += 1
            label = f"{name} ({number})"
        result.append(label)
        used.add(label.casefold())
    return result


@dataclass
class TextTable:
    headers: tuple
    rows: Iterator[tuple]
    encoding: str
    delimiter: str | None
    count: int
    truncated: bool
    layout: str = "text"
    unmapped: int = 0
    field_count: int = 0


def _line_fields(line, stamp):
    if len(line) > MAX_STRUCTURED_LINE:
        return {}
    if stamp:
        message = line[stamp.end() :]
        if level := LOG_LEVEL.match(message):
            return {"Level": level[1], "Message": level[2]}
        if event := SYSLOG_MESSAGE.match(message):
            return event.groupdict(default="")
    elif prefix := SYSLOG_DATE.match(line):
        if event := SYSLOG_MESSAGE.match(line[prefix.end() :]):
            return event.groupdict(default="")
    elif level := LOG_LEVEL.match(line):
        return {"Level": level[1], "Message": level[2]}
    elif pair := KEY_VALUE.match(line):
        return {"Key": pair[1], "Value": pair[2]}
    return {}


def text_table(
    path,
    *,
    headers=HEADERS,
    limit_bytes=None,
    limit_lines=None,
    delimiter=None,
    encoding=None,
    force_encoding=False,
    source_bytes=None,
    compact_plain=False,
    structured_first=False,
):
    """Keep the original physical line next to fields derived from its contents."""
    path = Path(path)
    line_cap = LIMIT_LINES if limit_lines is None else limit_lines
    lines, used, read = read_text(
        path, encoding, limit_bytes, line_cap + 1, force_encoding=force_encoding, data=source_bytes
    )
    truncated = path.stat().st_size > read or len(lines) > line_cap
    del lines[line_cap:]
    layout = _table_layout(lines, delimiter)
    columns = layout.names
    if layout.kind == "w3c":
        columns = tuple(
            dict.fromkeys(
                name
                for line in lines
                if line.lstrip().startswith("#")
                for name in _w3c_fields(line)
            )
        )[:MAX_FIELDS]
    if columns:
        extra = _column_names(columns, headers)
    else:
        observed = set()
        for line in lines[:LAYOUT_LINES]:
            observed.update(_line_fields(line, LEADING_DATE.match(line)))
        extra = [
            key
            for key in ("Key", "Value", "Host", "Process", "PID", "Level", "Message")
            if key in observed
        ]

    source = filesystem_display(path)
    blanks = ("",) * len(extra)
    compact = (
        compact_plain
        and not extra
        and not any(LEADING_DATE.match(line) for line in lines[:LAYOUT_LINES])
    )
    fields_first = structured_first and bool(extra)
    table = TextTable(
        ("Line", "Text") if compact else (*extra, *headers) if fields_first else (*headers, *extra),
        iter(()),
        used,
        layout.delimiter,
        0,
        truncated,
        layout.kind if layout.names else "records" if extra else "text",
        field_count=len(extra),
    )
    timestamp_columns = [
        position
        for position, field in enumerate(columns)
        if field.casefold()
        in {"timestamp", "datetime", "date/time", "eventtime", "event time", "horodatage"}
    ]

    def compact_records():
        for index, line in enumerate(lines, 1):
            table.count = index
            yield index, line

    def records():
        index = 0
        active_w3c = layout.names
        while index < len(lines):
            line = lines[index]
            end = index + 1
            stamp = LEADING_DATE.match(line)
            values = blanks
            if layout.names and index >= layout.start and index != layout.header and line.strip():
                if layout.kind == "w3c" and line.lstrip().startswith("#"):
                    if fields := _w3c_fields(line):
                        active_w3c = fields
                elif not _formatting_line(line, markdown=layout.markdown):
                    record, end = _table_fields(lines, index, layout)
                    if layout.kind == "w3c" and len(record) == len(active_w3c):
                        by_name = dict(zip(active_w3c, record, strict=True))
                        values = [by_name.get(name, "") for name in columns]
                        if set(active_w3c) - set(columns):
                            table.unmapped += 1
                    elif layout.kind != "w3c" and 1 < len(record) <= len(extra):
                        values = (*record, *blanks[len(record) :])
                        if len(record) != len(extra):
                            table.unmapped += 1
                    else:
                        table.unmapped += 1
            elif extra and not layout.names:
                data = _line_fields(line, stamp)
                values = [data.get(key, "") for key in extra]
            raw = line if end == index + 1 else "\n".join(lines[index:end])
            if stamp is None and timestamp_columns:
                stamp = next(
                    (
                        match
                        for position in timestamp_columns
                        if (match := LEADING_DATE.fullmatch(values[position].strip()))
                    ),
                    None,
                )
            table.count += 1
            provenance = (source, index + 1, stamp.group("stamp") if stamp else "", raw, "")
            if fields_first:
                yield *values, *provenance
            else:
                yield *provenance, *values
            index = end

    table.rows = compact_records() if compact else records()
    return table


def _saved_page(path, data):
    """Decode the HTML body of an MHT/MHTML page, without loading related resources."""
    if path.suffix.casefold() in (".mht", ".mhtml"):
        message = BytesParser(policy=policy.default).parsebytes(data)
        if message.get("Content-Type") or message.get("MIME-Version"):
            part = message.get_body(preferencelist=("html",))
            if part is None:
                raise ValueError("MHTML saved page contains no HTML document")
            return part.get_payload(decode=True) or b"", part.get_content_charset()
    # Also accept a raw HTML page with a misleading extension.
    return data, None


def _rows_with_status(path, kind, limit_lines, encoding):
    path = Path(path)
    kind = kind or sniff(path)
    if kind is None:
        return [], False
    source = filesystem_display(path)
    produced = []
    if kind == "html":
        parser = PageText()
        with path.open("rb") as stream:
            raw = stream.read(LIMIT_PAGE_BYTES + 1)
        partial = len(raw) > LIMIT_PAGE_BYTES
        page_bytes, mime_charset = _saved_page(path, raw[:LIMIT_PAGE_BYTES])
        override = encoding if encoding and encoding != "auto" else None
        # A page saved by a French machine is often cp1252, and one printed by a
        # Windows tool can be UTF-16: decode it for real instead of replacing.
        body, _ = decode_bytes(
            page_bytes,
            override or mime_charset or page_encoding(page_bytes),
            partial=partial,
            force_encoding=bool(override),
        )
        parser.feed(body)
        lines = parser.text()
        for index, line in enumerate(lines[:limit_lines], start=1):
            stamp = stamp_of(line)
            produced.append((source, index, stamp, line, ""))
        for link in parser.links[:limit_lines]:
            produced.append((source, "", "", "", link))
        truncated = partial or len(lines) > limit_lines or len(parser.links) > limit_lines
        return produced, truncated
    if path.suffix.casefold() in STRUCTURED_SUFFIXES:
        table = text_table(
            path, limit_lines=limit_lines, encoding=encoding, force_encoding=bool(encoding)
        )
        return list(table.rows), table.truncated
    lines, _, read = read_text(
        path, encoding, limit_lines=limit_lines + 1, force_encoding=bool(encoding)
    )
    truncated = path.stat().st_size > read or len(lines) > limit_lines
    for index, line in enumerate(lines[:limit_lines], start=1):
        produced.append((source, index, stamp_of(line), line, ""))
    return produced, truncated


def rows(path, kind=None, limit_lines=None, *, encoding=None):
    """Rows in the same shape as every other source, ready for the importer."""
    limit_lines = LIMIT_LINES if limit_lines is None else limit_lines
    produced, _truncated = _rows_with_status(path, kind, limit_lines, encoding)
    return produced


def stamp_of(line):
    match = LEADING_DATE.match(line)
    return match.group("stamp") if match else ""


def write_csv(path, target, kind=None, *, encoding=None):
    """Write the reader's rows to a CSV the importer accepts, and report the counts."""
    resolved = kind or _sniff(path)
    size = Path(path).stat().st_size
    if resolved == "text" and Path(path).suffix.casefold() in STRUCTURED_SUFFIXES:
        table = text_table(path, encoding=encoding, force_encoding=bool(encoding))
        headers, produced, truncated = table.headers, table.rows, table.truncated
    else:
        table = None
        headers = HEADERS
        produced, truncated = _rows_with_status(path, resolved, LIMIT_LINES, encoding)
        count = len(produced)
    target = Path(target)
    with target.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(produced)
    return {
        "rows": table.count if table else count,
        "csv": str(target),
        "kind": resolved,
        "size": size,
        "truncated": truncated,
        **({"encoding_override": encoding} if encoding else {}),
    }
