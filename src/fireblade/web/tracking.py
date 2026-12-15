"""Case tracking projections shared by the browser, spreadsheet and report."""

import re
from copy import copy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import BytesIO
from itertools import islice
from os import environ
from pathlib import Path
from unicodedata import normalize
from xml.etree.ElementTree import ParseError, iterparse
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.styles.numbers import BUILTIN_FORMATS
from openpyxl.utils.cell import (
    column_index_from_string,
    coordinate_to_tuple,
    get_column_letter,
    range_boundaries,
)
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.table import Table
from openpyxl.worksheet.worksheet import Worksheet

from fireblade.core import case_workspace as ws

LEVELS = ("low", "medium", "high", "critical")
CONFIDENCE = ("low", "medium", "high", "confirmed")
KINDS = ("observation", "connection", "file_creation", "process", "authentication")
DIRECTIONS = ("inbound", "outbound", "unknown")
TAGGED_GRAPH_PAGE_SIZE = 60
TAGGED_GRAPH_WINDOW = timedelta(minutes=30)


def observation_time(value, assumed_zone="UTC"):
    """UTC ISO instant for the observation API; retain its established +00:00 suffix."""
    from fireblade.core.timestamps import canonical_time

    return canonical_time(value, assumed_zone).replace("Z", "+00:00") if value else None


def event_fields(payload, assumed_zone="UTC"):
    fields = {}
    for key, size in (
        ("description", 4000),
        ("comment", 2000),
        ("machine", 200),
        ("source_ip", 64),
        ("destination_ip", 64),
        ("file", 1024),
    ):
        fields[key] = ws._text(payload.get(key, ""), key, size, allow_empty=True)
    fields["tags"] = ws._tags(payload.get("tags"))
    fields["time"] = observation_time(ws._date(payload.get("time"), "Event time"), assumed_zone)
    for key, allowed, default in (
        ("level", LEVELS, "medium"),
        ("confidence", CONFIDENCE, "medium"),
        ("kind", KINDS, "observation"),
        ("direction", DIRECTIONS, "unknown"),
        ("verdict", ("open", "confirmed", "false_positive"), "open"),
    ):
        fields[key] = ws._choice(payload.get(key, default), key, allowed)
    if fields["kind"] == "connection":
        from ipaddress import ip_address

        try:
            for name in ("source_ip", "destination_ip"):
                fields[name] = str(ip_address(fields[name]))
        except ValueError as exc:
            raise ValueError("A connection needs two valid IP addresses.") from exc
    return fields


def suggest_fields(values, *, with_sources=False):
    """Recognize network and file evidence, preserving its actual source columns."""
    from ipaddress import ip_address

    names = {
        re.sub(r"[^a-z0-9]", "", key.casefold()): key
        for key, value in values.items()
        if value is not None and str(value).strip()
    }
    fields, sources = {}, {}

    def first(*aliases):
        return next((names[key] for key in aliases if key in names), None)

    def add(key, value, *columns):
        fields[key] = value
        sources[key] = list(columns)

    direction = first("direction", "connectiondirection")
    observed = str(values.get(direction, "")).strip().casefold()
    if observed in ("in", "ingress", "receive", "inbound"):
        add("direction", "inbound", direction)
    elif observed in ("out", "egress", "send", "outbound"):
        add("direction", "outbound", direction)

    src = first("sourceip", "srcip", "sourceaddress", "srcaddr")
    dst = first("destinationip", "destip", "dstip", "destinationaddress", "dstaddr")
    local, remote = first("localip"), first("remoteip")
    endpoints = [("source_ip", src), ("destination_ip", dst)]
    if "direction" in fields:
        incoming = fields["direction"] == "inbound"
        endpoints = [
            ("source_ip", src or (remote if incoming else local)),
            ("destination_ip", dst or (local if incoming else remote)),
        ]
    for key, column in endpoints:
        if column:
            try:
                address = str(ip_address(str(values[column]).strip()))
            except ValueError:
                continue
            add(key, address, column)
            if column in (local, remote):
                sources[key].append(direction)
    if "source_ip" in fields and "destination_ip" in fields:
        columns = dict.fromkeys(sources["source_ip"] + sources["destination_ip"])
        add("kind", "connection", *columns)
    else:
        action = first("actiontype", "action", "eventtype")
        if str(values.get(action, "")).casefold().replace(" ", "") in (
            "filecreated",
            "filecreation",
            "createfile",
        ):
            add("kind", "file_creation", action)
            path = first("targetfilename", "filepath", "filename")
            if path:
                add("file", str(values[path])[:1024], path)
    return (fields, sources) if with_sources else fields


def event_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def time_precision(value):
    fraction = re.search(r"[.,]([0-9]+)", value or "")
    return int(fraction.group(1)[6:9].ljust(3, "0")) if fraction else 0


def selected_events(data, tags=(), include_fp=False, *, machine="", query=""):
    wanted = {tag.casefold() for tag in tags}
    machine = machine.strip().casefold()
    query = query.strip().casefold()
    events = [
        e
        for e in data.get("evidence_events", [])
        if (include_fp or e["verdict"] != "false_positive")
        and (not wanted or wanted.intersection(tag.casefold() for tag in e["tags"]))
        and (not machine or e["machine"].strip().casefold() == machine)
        and (not query or query in observation_search_text(e))
    ]

    def key(entry):
        time = event_time(entry["time"])
        return (
            time is None,
            time.replace(tzinfo=time.tzinfo or UTC) if time else datetime.max.replace(tzinfo=UTC),
            time_precision(entry["time"]),
            entry["id"],
        )

    return sorted(events, key=key)


def observation_search_text(event):
    fields = ("description", "comment", "machine", "source_ip", "destination_ip", "file", "kind")
    origin = event["origin"]
    return " ".join(
        [
            *(event.get(key) or "" for key in fields),
            *event["tags"],
            *(origin.get(key) or "" for key in ("file", "artifact", "column")),
            event.get("context", {}).get("summary", ""),
            *(str(value) for value in (event.get("sheet_values") or {}).values()),
        ]
    ).casefold()


def saved_tags(data):
    labels = {}
    for event in data.get("evidence_events", []):
        for tag in event["tags"]:
            labels.setdefault(tag.casefold(), tag)
    return [labels[key] for key in sorted(labels)]


def restore_observation_rows(folder, data):
    """Resolve observation references from cases imported before package rebinding."""
    if not data.get("evidence_events") or not (folder / "package-provenance.json").is_file():
        return
    records = {
        event["origin"]["record"]
        for event in data["evidence_events"]
        if not event["origin"].get("record_resolution")
    }
    if not records:
        return
    from fireblade.core.case_package import portable_row_relocations, rebind_observation_rows

    relocations = portable_row_relocations(folder)
    moved, uncertain = {}, set()
    for record in records & relocations.keys():
        target = relocations[record]
        if target == record:
            continue
        if (folder / record).is_file():
            uncertain.add(record)
        elif (folder / target).is_file():
            moved[record] = target
    rebind_observation_rows(data, moved, uncertain)


def observation_record(event):
    origin = event["origin"]
    if origin.get("record_resolution") != "ambiguous":
        return origin["record"], origin["line"]
    return None


def citation_resolved(origin):
    """Whether the saved reference is bound, not a fresh verification of source bytes."""
    return (
        isinstance(origin.get("record"), str)
        and bool(origin["record"].strip())
        and type(origin.get("line")) is int
        and 1 <= origin["line"] < 2**63
        and origin.get("record_resolution") in (None, "", "bound")
        and not origin.get("unavailable")
    )


def tagged_graph(data, tag="", offset=0):
    events = [
        event
        for event in selected_events(data, (tag,) if tag else (), include_fp=True)
        if event["tags"]
    ]
    size = TAGGED_GRAPH_PAGE_SIZE
    last_page = max(0, len(events) - 1) // size
    offset = min(offset // size, last_page) * size
    nodes, edges = [], []
    previous_by_machine = {}
    for event in events[offset : offset + size]:
        origin = event["origin"]
        record = {
            "event": event["id"],
            "record": origin["record"] if observation_record(event) else "",
            "unresolved": origin.get("record_resolution") == "ambiguous",
            "line": origin["line"],
            "file": origin["file"],
            "machine": event["machine"],
            "description": event["description"],
        }
        nodes.append(
            {
                "id": event["id"],
                "kind": "observation",
                "label": event["description"] or f"Row {origin['line']}",
                "tags": event["tags"],
                "machine": event["machine"],
                "time": event["time"],
                "evidence": {
                    "what": "A source row with a tag assigned in the investigation log.",
                    "how": "This card opens the saved observation and its original row.",
                    "declared": {
                        "Tags": event["tags"],
                        "Time": event["time"] or "Undated",
                        "Verdict": event["verdict"].replace("_", " "),
                    },
                    "records": [record],
                    "records_total": 1,
                },
            }
        )
        machine = event["machine"].casefold()
        when = event_time(event["time"])
        if not machine or not when or not when.tzinfo:
            continue
        stamp = (when, time_precision(event["time"]))
        previous = previous_by_machine.get(machine)
        if previous:
            earlier, source = previous
            elapsed = (when - earlier[0], stamp[1] - earlier[1])
            if earlier < stamp and elapsed <= (TAGGED_GRAPH_WINDOW, 0):
                edges.append(
                    {
                        "id": f"{source['event']}>{event['id']}",
                        "source": source["event"],
                        "target": event["id"],
                        "label": "later",
                        "evidence": {
                            "what": "The second tagged row follows the first on the same machine.",
                            "how": "Matched machine names and timestamps within 30 minutes. The link represents time order.",
                            "records": [source, record],
                            "records_total": 2,
                        },
                    }
                )
        previous_by_machine[machine] = (stamp, record)
    return {
        "scope": "tagged",
        "nodes": nodes,
        "edges": edges,
        "tags": saved_tags(data),
        "offset": offset,
        "page_size": size,
        "total": len(events),
        "message": "No rows match this tag." if tag else "Tag an analysis row to start this graph.",
    }


def relationships(events, minutes):
    """Show directed network observations and bounded same-host temporal associations."""
    from bisect import bisect_right

    if not 1 <= minutes <= 1440:
        raise ValueError("The correlation window must be between 1 and 1440 minutes.")
    files = {}
    for event in events:
        when = event_time(event["time"])
        if (
            event["kind"] in ("file_creation", "process", "authentication")
            and event["machine"]
            and when
            and when.tzinfo
        ):
            files.setdefault(event["machine"].casefold(), []).append(
                ((when, time_precision(event["time"])), event["id"])
            )
    connections = []
    for event in events:
        if event["kind"] != "connection":
            continue
        when = event_time(event["time"])
        host_files = files.get(event["machine"].casefold(), ())
        related = []
        if when and when.tzinfo:
            extra = time_precision(event["time"])
            i = bisect_right(host_files, (when, extra), key=lambda item: item[0])
            for (stamp, fraction), event_id in islice(host_files, i, i + 20):
                if (stamp - when, fraction - extra) > (timedelta(minutes=minutes), 0):
                    break
                related.append(event_id)
        connections.append(
            {
                "event": event["id"],
                "source": event["source_ip"],
                "destination": event["destination_ip"],
                "direction": event["direction"],
                "followed_by": related,
            }
        )
    return connections


def event_summary(event):
    details = ""
    if event["kind"] == "connection":
        details = f"{event['source_ip']} → {event['destination_ip']} ({event['direction']})"
    elif event.get("file"):
        details = event["file"]
    return " · ".join(filter(None, (event["description"], details)))


def origin_text(origin):
    if not origin:
        return ""
    summary = " · ".join(
        str(value)
        for value in (
            origin.get("file"),
            origin.get("artifact"),
            origin.get("line"),
            origin.get("machine"),
            origin.get("column"),
        )
        if value is not None and value != ""
    )
    if not citation_resolved(origin):
        summary = " · ".join(filter(None, (summary, "Historical reference — unresolved")))
    return summary


def tables(data, events, evidence, *, display_timezone=None):
    """Use the follow-up model, including the analyst's custom journal columns."""
    from fireblade.web.tracking_sheet import custom_columns, value

    extra_columns = custom_columns(data)
    # Custom labels must not shadow a standard heading or one of its template
    # aliases, otherwise template matching can put the wrong values in a column.
    reserved = {
        _label_key(label)
        for heading in (
            "Date/Heure",
            "Niveau d’intérêt",
            "Niveau de confiance",
            "Description",
            "Source de l’information",
            "Machine impactée",
            "Commentaires",
        )
        for label in (heading, *_HEADING_ALIASES.get(heading, ()))
    }
    extra_headings = []
    for column in extra_columns:
        label, suffix = column["label"], 1
        while _label_key(label) in reserved:
            label = f"{column['label']} (custom{f' {suffix}' if suffix > 1 else ''})"
            suffix += 1
        reserved.add(_label_key(label))
        extra_headings.append(label)
    from fireblade.core.timestamps import case_time

    def when(value):
        return case_time(value, display_timezone) if value and display_timezone else value

    return [
        (
            "Actions",
            ("Date", "Priorité", "Etat de l'action", "Type d'action", "Intervenant", "Détails"),
            [
                (
                    when(a.get("date")),
                    a["priority"],
                    a["status"],
                    a["type"],
                    a.get("intervenant") or a["owner"],
                    " · ".join(filter(None, (a["title"], a.get("machine"), a.get("detail")))),
                )
                for a in data["actions"]
            ],
        ),
        (
            "Chronologie",
            (
                "Date/Heure",
                "Niveau d’intérêt",
                "Niveau de confiance",
                "Description",
                "Source de l’information",
                "Machine impactée",
                "Commentaires",
                *extra_headings,
            ),
            [
                (
                    when(e["time"]),
                    e["level"],
                    e["confidence"],
                    event_summary(e),
                    origin_text(e.get("origin")),
                    e["machine"],
                    " · ".join(filter(None, (e["verdict"], ", ".join(e["tags"]), e["comment"]))),
                    *(value(e, column["key"]) for column in extra_columns),
                )
                for e in events
            ],
        ),
        (
            "Eléments récoltés",
            ("Date", "Disque", "Nom", "Contenu", "Hash", "Type", "Commentaires"),
            [
                (
                    when(e.get("collected")),
                    e.get("disk"),
                    e["name"],
                    e.get("file"),
                    e.get("sha256"),
                    e.get("kind"),
                    " · ".join(
                        filter(
                            None,
                            (
                                e.get("created") and "Créé " + when(e["created"]),
                                e.get("modified") and "Modifié " + when(e["modified"]),
                            ),
                        )
                    ),
                )
                for e in evidence
            ],
        ),
        (
            "IoCs",
            ("Type", "Valeur", "Commentaire"),
            [
                (
                    i["kind"],
                    i["value"],
                    "\n".join(
                        filter(
                            None,
                            [
                                i.get("label"),
                                i.get("status"),
                                i.get("source"),
                                *(origin_text(o) for o in i.get("observations", [])),
                            ],
                        )
                    ),
                )
                for i in data["iocs"]
            ],
        ),
        (
            "Postes compromis",
            ("Date de compromission", "Nom d’hôte", "Adresse IP", "Preuve", "Acquisition ?"),
            [
                (None, e.get("hostname") or e["label"], e.get("ip"), e.get("notes"), None)
                for e in data["entities"]
                if e["kind"] == "machine"
                and "compromised" in {tag.casefold() for tag in e.get("tags", [])}
            ],
        ),
        (
            "Comptes compromis",
            ("Nom d’utilisateur", "Droits", "SID", "Date/Heure de compromission", "Source"),
            [
                (e["label"], None, None, None, e.get("notes"))
                for e in data["entities"]
                if e["kind"] == "account"
                and "compromised" in {tag.casefold() for tag in e.get("tags", [])}
            ],
        ),
    ]


_SHEET_ALIASES = {
    "Actions": ("Action log", "Action tracker", "Response actions", "Suivi des actions"),
    "Chronologie": ("Timeline", "Chronology", "Event log", "Journal des événements"),
    "Eléments récoltés": ("Collected evidence", "Evidence inventory", "Evidence", "Collectes"),
    "IoCs": ("Indicators", "Indicators of compromise", "IoC", "Indicateurs de compromission"),
    "Postes compromis": ("Compromised hosts", "Compromised machines", "Hôtes compromis"),
    "Comptes compromis": ("Compromised accounts", "Compromised users"),
}
# Keep these titles only after the sheet's headings establish its purpose.
_SHEET_DISPLAY_ALIASES = {"IoCs": ("Evidence review",)}
_HEADING_ALIASES = {
    "Date": ("Collection date", "Date de collecte", "Action date"),
    "Priorité": ("Priority",),
    "Etat de l'action": ("État", "Statut", "Status", "Action status"),
    "Type d'action": ("Type", "Action type", "Category", "Catégorie"),
    "Intervenant": ("Owner", "Assignee", "Responsable", "Assigned to"),
    "Détails": ("Details", "Description", "Action details", "Action"),
    "Date/Heure": ("Time", "Date time", "Timestamp", "Date et heure", "Event time"),
    "Niveau d’intérêt": (
        "Niveau \nd'intérêt",
        "Level",
        "Severity",
        "Interest level",
        "Niveau",
        "Gravité",
    ),
    "Niveau de confiance": ("Niveau de \nconfiance", "Confidence", "Confidence level", "Confiance"),
    "Description": ("Event", "Observation", "Event description"),
    "Source de l’information": (
        "Source de l'information",
        "Source",
        "Information source",
        "Evidence source",
    ),
    "Machine impactée": ("Host", "Hostname", "Machine", "Affected host", "Affected machine"),
    "Commentaires": ("Commentaire", "Comment", "Comments", "Notes"),
    "Disque": ("Disk", "Drive", "Source disk"),
    "Nom": ("Name", "Élément", "Artifact", "Artifact name"),
    "Contenu": ("Content", "File", "Path", "Chemin", "Fichier"),
    "Hash": ("SHA-256", "Checksum", "Empreinte"),
    "Type": ("Kind", "Indicator type", "Evidence type", "Artifact type"),
    "Valeur": ("Value", "Indicator", "Indicator value", "Indicateur"),
    "Commentaire": ("Commentaires", "Comment", "Comments", "Notes"),
    "Date de compromission": ("Compromise date", "Date compromised", "Date"),
    "Nom d’hôte": ("Nom d'hôte", "Hostname", "Host", "Machine", "Nom de machine"),
    "Adresse IP": ("IP", "IP address"),
    "Preuve": ("Evidence", "Proof", "Notes"),
    "Acquisition ?": ("Collected", "Acquired", "Collecte"),
    "Nom d’utilisateur": (
        "Nom d'utilisateur",
        "Username",
        "User",
        "Account",
        "Compte",
        "Utilisateur",
    ),
    "Droits": ("Rights", "Privileges", "Permissions"),
    "SID": ("Security identifier",),
    "Date/Heure de compromission": ("Compromise time", "Compromise date", "Date compromised"),
    "Source": ("Evidence source", "Notes"),
}
_LAYOUT_ROWS = 128
_LAYOUT_COLUMNS = 128
_STYLED_ROWS = 256
_BUILTIN_NUMBER_FORMATS = frozenset(BUILTIN_FORMATS.values())
_STANDARD_FONT_NAMES = frozenset(
    {"Aptos", "Arial", "Calibri", "Cambria", "Courier New", "Tahoma", "Times New Roman", "Verdana"}
)


def _label_key(text):
    return "".join(
        character for character in normalize("NFKD", text.casefold()) if character.isalnum()
    )


def _known_label(value, labels):
    if value in labels:
        return value
    key = _label_key(value)
    return next((label for label in labels if _label_key(label) == key), None)


@dataclass
class _TrackingLayout:
    sheet: Worksheet
    header: int
    columns: dict[int, int]
    titles: tuple[str, ...]
    table: Table | None


def _check_sheet_size(template):
    # A compact worksheet can describe large ranges of merged cells. Check their
    # area before openpyxl materializes the cells for layout inspection.
    with ZipFile(BytesIO(template)) as archive:
        cell_count = 0
        for entry in archive.infolist():
            if not entry.filename.startswith("xl/worksheets/") or not entry.filename.endswith(
                ".xml"
            ):
                continue
            with archive.open(entry) as sheet:
                for _, element in iterparse(sheet):
                    tag = element.tag.rsplit("}", 1)[-1]
                    if tag == "c":
                        cell_count += 1
                    elif tag == "mergeCell":
                        left, top, right, bottom = range_boundaries(element.attrib["ref"])
                        cell_count += (right - left + 1) * (bottom - top + 1)
                    if cell_count > 200_000:
                        raise ValueError("Tracking template layout is too large.")
                    element.clear()


def _template_layouts(sections, template, warnings):
    from fireblade.web.export_templates import MAX_BYTES, validate

    if not template:
        return {}
    if len(template) > MAX_BYTES:
        warnings.append(
            "The selected template exceeds the inspection limit; the default layout was used."
        )
        return {}
    try:
        validate(template, "xl/workbook.xml")
        _check_sheet_size(template)
        book = load_workbook(BytesIO(template), keep_links=False)
    except (
        AttributeError,
        BadZipFile,
        EOFError,
        IndexError,
        InvalidFileException,
        KeyError,
        OSError,
        ParseError,
        RuntimeError,
        SyntaxError,
        TypeError,
        ValueError,
    ) as exc:
        warnings.append(
            f"The selected template could not be inspected ({type(exc).__name__}: {str(exc)[:200]}). The default layout was used."
        )
        return {}

    titles = {name: (name, *_SHEET_ALIASES.get(name, ())) for name, _, _ in sections}
    title_keys = {name: {_label_key(label) for label in labels} for name, labels in titles.items()}
    fields = {
        name: {
            _label_key(label): index
            for index, heading in enumerate(headings)
            for label in (heading, *_HEADING_ALIASES.get(heading, ()))
        }
        for name, headings, _ in sections
    }
    candidates = []
    for sheet in book.worksheets:
        if sheet.sheet_state != "visible" or len(sheet.title) > 31:
            continue
        sheet_title = _label_key(sheet.title)
        named_section = next(
            (name for name, keys in title_keys.items() if sheet_title in keys), None
        )
        row_labels = {}
        # Inspect actual cells so wide empty or purely formatted ranges do not expand.
        for (row, column), cell in sheet._cells.items():
            if (
                row <= _LAYOUT_ROWS
                and column <= _LAYOUT_COLUMNS
                and cell.data_type == "s"
                and cell.value
                and len(cell.value) < 256
            ):
                row_labels.setdefault(row, []).append((column, _label_key(cell.value)))
        tables = [
            (range_boundaries(table.ref), table)
            for table in sheet.tables.values()
            if table.headerRowCount == 1
        ]
        for name, headings, _ in sections:
            if named_section and named_section != name:
                continue
            minimum = 2 if named_section else max(3, (len(headings) + 1) // 2)
            for row, labels in row_labels.items():
                columns = {}
                for column, key in sorted(labels):
                    if key in fields[name]:
                        columns.setdefault(fields[name][key], column)
                if len(columns) < minimum:
                    continue
                first, last = min(columns.values()), max(columns.values())
                table = next(
                    (
                        table
                        for (left, top, right, _), table in tables
                        if top == row and left <= first <= last <= right <= _LAYOUT_COLUMNS
                    ),
                    None,
                )
                score = (
                    bool(named_section),
                    len(columns) / len(headings),
                    len(columns),
                    bool(table),
                    -row,
                )
                candidates.append(
                    (score, name, _TrackingLayout(sheet, row, columns, titles[name], table))
                )

    layouts, used = {}, set()
    for _, name, layout in sorted(candidates, key=lambda candidate: candidate[0], reverse=True):
        if name not in layouts and layout.sheet.title not in used:
            layouts[name] = layout
            used.add(layout.sheet.title)
    return {
        name: layouts[name]
        for sheet in book.worksheets
        for name in layouts
        if layouts[name].sheet is sheet
    }


def _copy_cell_style(source, target, styles):
    if source is None or not source.has_style:
        return
    if source.style_id not in styles:
        font = copy(source.font)
        if font.name not in _STANDARD_FONT_NAMES:
            font.name = None
        target.font = font
        target.fill = copy(source.fill)
        target.border = copy(source.border)
        target.alignment = copy(source.alignment)
        if source.number_format in _BUILTIN_NUMBER_FORMATS:
            target.number_format = source.number_format
        styles[source.style_id] = target._style
    else:
        target._style = styles[source.style_id]


_EXCEL_CELL_UNITS = 32767


def _cell_parts(value):
    """Full, ordered text chunks fitting Excel's UTF-16 character budget."""
    start = units = 0
    for index, character in enumerate(value):
        size = 2 if ord(character) > 0xFFFF else 1
        if units + size > _EXCEL_CELL_UNITS:
            yield value[start:index]
            start, units = index, 0
        units += size
    yield value[start:]


def _set_text(cell, value, *, overflow=None, annex="Long values"):
    if (
        isinstance(value, str)
        and len(value) > _EXCEL_CELL_UNITS // 2
        and len(value.encode("utf-16-le")) // 2 > _EXCEL_CELL_UNITS
    ):
        if overflow is None:
            raise ValueError("A spreadsheet value exceeds Excel's cell size.")
        parts = list(_cell_parts(value))
        overflow.extend(
            (cell.parent.title, cell.coordinate, index, len(parts), part)
            for index, part in enumerate(parts, 1)
        )
        value = (
            value[:512] + f"\n[Full value in {annex} — {len(parts)} parts; "
            f"{cell.parent.title}!{cell.coordinate}]"
        )
    cell.value = value
    if isinstance(value, str):
        # Evidence starting with '=' must remain literal in Office.
        cell.data_type = "s"


def _write_tracking_sheet(
    sheet, headings, rows, layout, styles, table_id, *, overflow=None, annex="Long values"
):
    header = layout.header if layout else 1
    columns = dict(layout.columns) if layout else {}
    last_column = max(columns.values(), default=0)
    if layout and layout.table:
        _, _, last_column, template_bottom = range_boundaries(layout.table.ref)
    else:
        template_bottom = header + 1
    for index in range(len(headings)):
        if index not in columns:
            last_column += 1
            columns[index] = last_column

    first_column = min(columns.values())
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = sheet.ORIENTATION_LANDSCAPE
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_title_rows = f"{header}:{header}"
    freeze_at = f"{get_column_letter(first_column)}{header + 1}"

    if layout:
        _copy_tracking_layout(sheet, layout, styles, last_column)
        source_freeze = layout.sheet.freeze_panes
        if source_freeze and re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", source_freeze):
            row, column = coordinate_to_tuple(source_freeze)
            if row <= header + 1 and column <= last_column:
                freeze_at = source_freeze
    sheet.freeze_panes = freeze_at
    for index, heading in enumerate(headings):
        column = columns[index]
        cell = sheet.cell(header, column)
        if layout and index in layout.columns:
            source = layout.sheet.cell(header, column)
            labels = (heading, *_HEADING_ALIASES.get(heading, ()))
            _set_text(cell, _known_label(source.value, labels) or heading)
            _copy_cell_style(source, cell, styles)
        else:
            _set_text(cell, heading)
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="31364C")
            sheet.column_dimensions[cell.column_letter].width = 25 if column <= 3 else 32
    for row, values in enumerate(rows, header + 1):
        for index, value in enumerate(values):
            column = columns[index]
            cell = sheet.cell(row, column)
            _set_text(cell, value, overflow=overflow, annex=annex)
            if layout and not cell.has_style:
                _copy_cell_style(layout.sheet._cells.get((header + 1, column)), cell, styles)
            if not cell.has_style:
                cell.alignment = Alignment(wrap_text=True, vertical="top")

    first, last = get_column_letter(first_column), get_column_letter(last_column)
    bottom = header + len(rows)
    if layout and layout.table and len(headings) == last_column - first_column + 1:
        bottom = max(bottom, min(template_bottom, header + _STYLED_ROWS), header + 1)
        table = Table(displayName=f"CaseTracking{table_id}", ref=f"{first}{header}:{last}{bottom}")
        style = layout.table.tableStyleInfo
        if (
            style
            and style.name
            and re.fullmatch(r"TableStyle(?:Light|Medium|Dark)[0-9]{1,2}", style.name)
        ):
            table.tableStyleInfo = copy(style)
        sheet.add_table(table)
    else:
        sheet.auto_filter.ref = f"{first}{header}:{last}{bottom}"


def _copy_tracking_layout(sheet, layout, styles, last_column):
    source = layout.sheet
    for label, dimension in source.column_dimensions.items():
        if column_index_from_string(label) <= _LAYOUT_COLUMNS:
            target = sheet.column_dimensions[label]
            target.width = dimension.width
            target.min, target.max = (
                dimension.min,
                min(dimension.max or _LAYOUT_COLUMNS, _LAYOUT_COLUMNS),
            )
    for index, dimension in source.row_dimensions.items():
        if index <= layout.header + _STYLED_ROWS:
            sheet.row_dimensions[index].height = dimension.height
    sheet.sheet_view.showGridLines = source.sheet_view.showGridLines
    sheet.sheet_view.zoomScale = source.sheet_view.zoomScale
    sheet.page_margins = copy(source.page_margins)
    if source.page_setup.orientation:
        sheet.page_setup.orientation = source.page_setup.orientation
    if source.page_setup.paperSize:
        sheet.page_setup.paperSize = source.page_setup.paperSize
    for (row, column), cell in source._cells.items():
        if row > layout.header + _STYLED_ROWS or column > last_column or row == layout.header:
            continue
        if cell.has_style or (row < layout.header and cell.data_type == "s" and cell.value):
            target = sheet.cell(row, column)
            _copy_cell_style(cell, target, styles)
            if row < layout.header and cell.data_type == "s" and cell.value:
                _set_text(target, _known_label(cell.value, layout.titles))
    for merged in source.merged_cells.ranges:
        if merged.max_row < layout.header and merged.max_col <= _LAYOUT_COLUMNS:
            sheet.merge_cells(str(merged))


def workbook(sections, template: bytes | None = None):
    """Export current case values, taking only recognized layout from a supplied model."""
    sections = {name: (headings, rows) for name, headings, rows in sections}
    warnings = []
    layouts = _template_layouts(
        [(name, *section) for name, section in sections.items()], template, warnings
    )
    book = Workbook()
    book.remove(book.active)
    styles = {}
    output = []
    for name in dict.fromkeys((*layouts, *sections)):
        layout = layouts.get(name)
        title = name
        if layout:
            labels = (*layout.titles, *_SHEET_DISPLAY_ALIASES.get(name, ()))
            title = _known_label(layout.sheet.title, labels) or name
        output.append((name, title, layout))
    annex, suffix = "Long values", 2
    titles = {title.casefold() for _, title, _ in output}
    while annex.casefold() in titles:
        annex = f"Long values ({suffix})"
        suffix += 1
    overflow = []
    for index, (name, title, layout) in enumerate(output, 1):
        sheet = book.create_sheet(title)
        _write_tracking_sheet(
            sheet, *sections[name], layout, styles, index, overflow=overflow, annex=annex
        )
    if overflow:
        if len(overflow) >= 1_048_576:
            raise ValueError("The long-value annex exceeds Excel's row limit.")
        sheet = book.create_sheet(annex)
        _write_tracking_sheet(
            sheet,
            ("Worksheet", "Cell", "Part", "Parts", "Text"),
            overflow,
            None,
            styles,
            len(output) + 1,
        )
        sheet.column_dimensions["E"].width = 100
    if warnings:
        sheet = book.create_sheet("Export notes")
        _write_tracking_sheet(
            sheet,
            ("Warnings",),
            [(warning,) for warning in warnings],
            None,
            styles,
            len(book.worksheets),
        )
        sheet.column_dimensions["A"].width = 100
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def inventory(folder):
    """Gather copied disk files and original case import archives."""
    import json

    from fireblade.web.case_information import portable_roots

    reports = {}
    for root in portable_roots(folder):
        for pattern in (
            "collections/import-*/collection.json",
            "Disks/*/collection/disk-source.json",
        ):
            for path in root.glob(pattern):
                if path.resolve() == path and path.is_file():
                    # Repeated handoffs may retain a legacy copy of the same
                    # collection. Prefer the shallowest registered spelling.
                    reports.setdefault(path.relative_to(root), path)
    for path in sorted(reports.values()):
        data = json.loads(path.read_text(encoding="utf-8"))
        if path.name == "disk-source.json":
            for item in data.get("artifacts", []):
                yield dict(
                    item,
                    name=Path(item["relative"]).name,
                    disk=data.get("source"),
                    file=item["relative"],
                    kind="disk artifact",
                )
            continue
        for item in data.get("files", []):
            source = item.get("path") or ""
            if not source:
                continue
            filename = Path(source).name
            archive = item.get("container")
            yield dict(
                item,
                name=Path(archive).name if archive else filename,
                file=source,
                kind=item.get("kind") or item.get("status"),
            )


def rewrite_configured():
    from fireblade.web import offline

    return not offline.enabled() and bool(
        environ.get("FIREBLADE_REWRITE_URL") and environ.get("FIREBLADE_REWRITE_MODEL")
    )


_REWRITE_LITERALS = re.compile(
    r"(?<![\w.])(?:[0-9]{1,3}(?:\.[0-9]{1,3}){3}|"
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?|"
    r"[a-z][a-z0-9]*-[0-9][a-z0-9-]*|[0-9a-f]{32,128}|utc)(?![\w])",
    re.IGNORECASE,
)


def rewrite(description):
    """Send only the selected draft to the analyst's configured inference service."""
    import httpx

    if not rewrite_configured():
        raise ValueError("Configure a local inference service to enable rewriting.")
    text = ws._text(description, "Description", 4000)
    literals = _REWRITE_LITERALS.findall(text)
    instruction = (
        "Rewrite the draft in the same language as one concise forensic observation. "
        "Keep every identifier, date, hour and value verbatim. Preserve uncertainty, "
        "direction and relationships. Remove informal phrasing and repetition. "
        "Never add a fact. Output only the rewritten sentence."
    )
    if literals:
        instruction += (
            " The following values must all be present verbatim: "
            + ", ".join(dict.fromkeys(literals))
            + "."
        )
    try:
        response = httpx.post(
            environ["FIREBLADE_REWRITE_URL"],
            json={
                "model": environ["FIREBLADE_REWRITE_MODEL"],
                "messages": [
                    {
                        "role": "system",
                        "content": instruction,
                    },
                    {"role": "user", "content": text},
                ],
                "max_tokens": 600,
                "temperature": 0.35,
            },
            timeout=25.0,
            follow_redirects=False,
            trust_env=False,
        )
        response.raise_for_status()
        result = response.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ValueError("The configured inference service did not return a rewrite.") from exc
    suggestion = ws._text(result, "Rewritten description", 4000)
    if {value.casefold() for value in literals} != {
        value.casefold() for value in _REWRITE_LITERALS.findall(suggestion)
    }:
        raise ValueError(
            "The suggestion changed protected identifiers or times. The draft was kept."
        )
    if suggestion == text:
        raise ValueError("The model returned the original draft without a rewrite.")
    return suggestion
