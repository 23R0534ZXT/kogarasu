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
STRUCTURED_SUFFIXES = {".txt", ".text"}
DELIMITERS = ("\t", ";", "|", ",")
LAYOUT_LINES = 32
MAX_FIELDS = 64
MAX_STRUCTURED_LINE = 64 * 1024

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
    r"^\s*\[?(?P<stamp>(?:\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:[.,]\d{1,9})?)?"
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


def read_text(path, encoding=None, limit_bytes=None, limit_lines=None, *, force_encoding=False):
    """Bound bytes and physical lines before materializing the decoded evidence."""
    byte_cap = LIMIT_BYTES if limit_bytes is None else limit_bytes
    with Path(path).open("rb") as stream:
        raw = stream.read(byte_cap + 1)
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


def _table_layout(lines, forced):
    sample = [(i, line) for i, line in enumerate(lines[:LAYOUT_LINES]) if line.strip()]
    if len(sample) < 2:
        return None, None, []
    header_line, first = sample[0]
    if LEADING_DATE.match(first) or KEY_VALUE.match(first):
        return None, None, []
    best, layout = (0, 0), (None, None, [])
    for delimiter in (forced,) if forced in DELIMITERS else DELIMITERS:
        names = [name.strip() for name in _fields(first, delimiter)]
        if not 2 <= len(names) <= MAX_FIELDS or any(
            not name or len(name) > 80 or not any(ch.isalpha() for ch in name) for name in names
        ):
            continue
        matches = sum(len(_fields(line, delimiter)) == len(names) for _, line in sample[1:])
        if matches * 2 >= len(sample) - 1 and (matches, len(names)) > best:
            best, layout = (matches, len(names)), (header_line, delimiter, names)
    return layout


def _column_names(names, reserved):
    used = {name.casefold() for name in reserved}
    result = []
    for name in names:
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


def _line_fields(line, stamp):
    if len(line) > MAX_STRUCTURED_LINE:
        return {}
    if stamp:
        message = line[stamp.end() :]
        if level := LOG_LEVEL.match(message):
            return {"Level": level[1], "Message": level[2]}
        if event := SYSLOG_MESSAGE.match(message):
            return event.groupdict(default="")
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
):
    """Keep the original physical line next to fields derived from its contents."""
    path = Path(path)
    line_cap = LIMIT_LINES if limit_lines is None else limit_lines
    lines, used, read = read_text(
        path, encoding, limit_bytes, line_cap + 1, force_encoding=force_encoding
    )
    truncated = path.stat().st_size > read or len(lines) > line_cap
    del lines[line_cap:]
    header_line, delimiter, names = _table_layout(lines, delimiter)
    if names:
        extra = _column_names(names, headers)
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

    def records():
        for index, line in enumerate(lines):
            stamp = LEADING_DATE.match(line)
            values = blanks
            if names and index > header_line:
                record = _fields(line, delimiter)
                if len(record) == len(names):
                    values = record
            elif extra and not names:
                data = _line_fields(line, stamp)
                values = [data.get(key, "") for key in extra]
            yield (
                source,
                index + 1,
                stamp.group("stamp") if stamp else "",
                line,
                "",
                *values,
            )

    return TextTable((*headers, *extra), records(), used, delimiter, len(lines), truncated)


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
        headers, produced, count, truncated = (
            table.headers,
            table.rows,
            table.count,
            table.truncated,
        )
    else:
        headers = HEADERS
        produced, truncated = _rows_with_status(path, resolved, LIMIT_LINES, encoding)
        count = len(produced)
    target = Path(target)
    with target.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(produced)
    return {
        "rows": count,
        "csv": str(target),
        "kind": resolved,
        "size": size,
        "truncated": truncated,
        **({"encoding_override": encoding} if encoding else {}),
    }
