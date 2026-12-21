"""Prove a Hayabusa detection against one original parsed EVTX record."""

import csv
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from unicodedata import normalize

from fireblade.core.alert_context import parts
from fireblade.core.case_package import portable_row_relocations
from fireblade.core.findings import instant, level_of
from fireblade.core.sessions import MAX_SESSION_BYTES
from fireblade.web import grid_review

FIELDS = (
    ("record", "Record ID", ("EventRecordId", "RecordID", "RecordNumber")),
    ("channel", "Channel", ("Channel",)),
    ("host", "Computer", ("Computer", "ComputerName", "Host", "Hostname")),
    ("time", "Timestamp", ("TimeCreated", "Timestamp", "DateTime")),
    ("event", "Event ID", ("EventID", "EventIdentifier")),
)
CHANNELS = {
    "application": "app",
    "security": "sec",
    "system": "sys",
    "microsoft-windows-sysmon/operational": "sysmon",
    "microsoft-windows-powershell/operational": "pwsh",
    "windows powershell": "pwshclassic",
    "microsoft-windows-taskscheduler/operational": "tasksch",
}
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAX_RECORD_CANDIDATES = 128
DETECTOR_FIELDS = {"fireblade_evtx_source", "fireblade_alertrule", "fireblade_alertrecordid"}


def value_of(record, names):
    lookup = {name.casefold(): (name, value) for name, value in record.items()}
    for name in names:
        key, value = lookup.get(name.casefold(), ("", None))
        if value is not None and str(value).strip() not in ("", "-"):
            return key, str(value).strip()
    return "", ""


def get(record, *names):
    return value_of(record, names)[1]


def path_key(folder, aliases, value):
    name = str(value).replace("\\", "/")
    member = aliases.get(value) or aliases.get(name)
    if member:
        target = (folder / member).resolve()
        if target.is_relative_to(folder):
            name = str(target).replace("\\", "/")
    if not re.match(r"^(?:[a-zA-Z]:/|//)", name):
        name = str((folder / name).resolve()).replace("\\", "/")
    return name.casefold() if re.match(r"^(?:[a-zA-Z]:/|//)", name) else name


def carried_aliases(folder):
    aliases = grid_review.portable_aliases(folder)
    previous = folder / "case-extra"
    if not aliases or not (previous / "package-provenance.json").is_file():
        return aliases
    current = portable_row_relocations(folder)
    while current and (previous / "package-provenance.json").is_file():
        for original, member in grid_review.portable_aliases(previous).items():
            if member in current:
                aliases.setdefault(original, current[member])
        current = {
            old: current[member]
            for old, member in portable_row_relocations(previous).items()
            if member in current
        }
        previous /= "case-extra"
    return aliases


def catalogue_ranges(data, wanted, folder, aliases):
    """Associate active generated databases with the collection that owns their originals."""
    owners = {}
    for collection in data.get("collections", []):
        receipt = (folder / collection["path"] / "collection.json").resolve()
        if not receipt.is_relative_to(folder) or not receipt.is_file():
            continue
        with receipt.open("rb") as stream:
            contents = stream.read(MAX_SESSION_BYTES + 1)
        if len(contents) > MAX_SESSION_BYTES:
            continue
        report = json.loads(contents)
        names = {**report.get("portable_relocation", {}), **aliases}
        originals = {
            path_key(folder, names, item["path"]): item["source"]
            for item in report.get("raw_documents", report.get("documents", []))
            if item.get("source", {}).get("path")
            and path_key(folder, names, item["source"]["path"]) == wanted
        }
        if not originals:
            continue
        for item in report.get("documents", []):
            owners[path_key(folder, names, item["path"])] = (originals, names)
    return owners


class _SourceUnavailable(Exception):
    """A registered candidate cannot currently be used to certify the alert."""


def _candidate_case(library, identifier, entry):
    from fireblade.web.service import ServiceError

    try:
        return library._case_for(identifier, entry["index"], entry)
    except ServiceError as exc:
        raise _SourceUnavailable from exc


def source_ranges(library, identifier, wanted, folder, aliases):
    """Only ranges whose catalogue entry records this exact evidence file."""
    data = library.library.read(identifier)
    owners = None
    for entry in library._analyses(data):
        if not entry["found"]:
            continue
        info = entry["source_info"]
        source = info.get("path")
        analysis = Path(entry["path"]).resolve()
        if source and path_key(folder, aliases, source) == wanted:
            yield entry, {"path": str(analysis), "first_row": 1, "rows": info["rows"]}, info
        if not (info.get("row_sources") or info.get("storage_format")):
            continue
        if owners is None:
            owners = catalogue_ranges(data, wanted, folder, aliases)
        owner = owners.get(str(analysis)) or owners.get(
            path_key(folder, aliases, entry["recorded_path"])
        )
        if owner is None:
            continue
        originals, names = owner
        case = _candidate_case(library, identifier, entry)
        try:
            references = grid_review.source_ranges(case)
        except (OSError, ValueError, KeyError) as exc:
            raise _SourceUnavailable from exc
        for ref in references:
            raw_path = path_key(folder, names, ref["path"])
            original = originals.get(raw_path)
            if original is not None:
                yield entry, {**ref, "path": raw_path}, original


def original_headers(info):
    headers = {name.casefold() for name in info.get("headers", [])}
    if headers & DETECTOR_FIELDS or {"evtxfile", "ruletitle"} <= headers:
        return set()
    # Native parser provenance takes precedence over any similarly named source columns.
    if str(info.get("path", "")).casefold().endswith(".evtx") and info.get("parser") not in (
        None,
        "EvtxECmd",
    ):
        return set()
    return headers


def channel_aliases(library):
    aliases = dict(CHANNELS)
    if library.tools_root:
        config = (
            Path(library.tools_root) / "Hayabusa" / "rules" / "config" / "channel_abbreviations.txt"
        )
        try:
            with config.open(encoding="utf-8-sig", newline="") as stream:
                fields = csv.DictReader(stream)
                aliases.update(
                    (row["Channel"].strip().casefold(), row["Abbreviation"].strip().casefold())
                    for row in fields
                )
        except (OSError, ValueError, KeyError):
            pass
    return aliases


def timestamp(value):
    # A parser's wall-clock reading is not an established UTC instant unless
    # the original field records a zone. Do not certify naive equality.
    if not re.search(
        r"\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?\s*(?:Z|UTC|[+-]\d{2}:?\d{2})$",
        value.strip(),
        flags=re.IGNORECASE,
    ):
        return None
    stamp = instant(re.sub(r"\s+UTC$", "+00:00", value, flags=re.IGNORECASE))
    if stamp is None:
        return None
    match = re.search(r"\d{2}:\d{2}:\d{2}[.,](\d+)", value)
    fractional = (match.group(1) if match else "")[:9]
    elapsed = stamp.replace(microsecond=0) - EPOCH
    seconds = elapsed.days * 86400 + elapsed.seconds
    return seconds * 10**9 + int(fractional.ljust(9, "0")), len(fractional)


def comparable(key, left, right, aliases):
    """True for an agreement, False for a conflict, None for missing comparable data."""
    if not left or not right:
        return None
    if key in ("record", "event"):
        if not all(re.fullmatch(r"[0-9]{1,20}", item) for item in (left, right)):
            return None
        return int(left) == int(right)
    if key == "time":
        times = timestamp(left), timestamp(right)
        if None in times:
            return None
        (a, pa), (b, pb) = times
        unit = 10 ** (9 - min(pa, pb))
        return a // unit == b // unit
    left, right = (normalize("NFC", item).casefold() for item in (left, right))
    return left == right or (key == "channel" and aliases.get(right) == left)


def comparison(alert, source, aliases):
    result = []
    for key, label, names in FIELDS:
        alert_column, left = value_of(
            alert, ("RecordID", "EventRecordId") if key == "record" else names
        )
        source_column, right = value_of(source, names)
        agreement = comparable(key, left, right, aliases)
        if agreement is False:
            return None
        result.append(
            dict(
                key=key,
                label=label,
                alert=left,
                source=right,
                alert_column=alert_column,
                source_column=source_column,
                verified=agreement is True,
            )
        )
    return result


def lookup(library, identifier, index, row_id):
    case = library._case_for(identifier, index)
    alert = library._row_values(case, row_id)
    raw = get(alert, "Fireblade_EVTX_Source")
    if not raw or get(alert, "Fireblade_AlertRule", "Fireblade_AlertRecordID"):
        raise ValueError("This row is not a Hayabusa alert with an original EVTX reference.")
    paths = json.loads(raw) if raw.startswith("[") else [raw]
    if (
        not isinstance(paths, list)
        or not paths
        or any(not isinstance(value, str) or not value.strip() for value in paths)
    ):
        raise ValueError("The EVTX file reference of this alert is invalid.")
    folder = library.library.folder(identifier).resolve()
    aliases = carried_aliases(folder)
    wanted = {path_key(folder, aliases, value) for value in paths}
    record = get(alert, "RecordID", "EventRecordId")
    levels = get(alert, "Level")
    channel_map = channel_aliases(library)
    result = {
        "alert": {
            "analysis": index,
            "row_id": row_id,
            "rule": get(alert, "RuleTitle", "Title", "Rule") or "Hayabusa alert",
            "level": level_of(levels) if levels else "",
            "rule_id": get(alert, "RuleID"),
            "details": get(alert, "Details", "DetailsShort"),
            "source_file": paths[0] if len(wanted) == 1 else "",
        },
        "source": None,
        "fields": comparison(alert, {}, channel_map),
    }
    if len(wanted) != 1 or any(len(parts(get(alert, *names))) > 1 for _, _, names in FIELDS):
        return {
            **result,
            "message": "This detection combines multiple events. Use the context to review its references.",
        }
    if not re.fullmatch(r"[0-9]{1,20}", record):
        return {**result, "message": "The alert has no single usable EVTX record ID."}

    matches = {}
    try:
        for entry, limits, original in source_ranges(
            library, identifier, wanted.pop(), folder, aliases
        ):
            analysis = entry["index"]
            candidate = _candidate_case(library, identifier, entry)
            columns = {name.casefold(): position for position, name in enumerate(candidate.headers)}
            available = original_headers(original)
            record_column = next(
                (
                    columns[name]
                    for name in ("eventrecordid", "recordid", "recordnumber")
                    if name in available and name in columns
                ),
                None,
            )
            if record_column is None:
                continue
            if not candidate.matches_source_info(entry["source_info"]):
                return {
                    **result,
                    "message": "The parsed source analysis has changed and could not be verified.",
                }
            expression = f"trim(CAST({candidate.column(record_column)} AS VARCHAR))"
            first, end = limits["first_row"], limits["first_row"] + limits["rows"]
            with candidate.lock, candidate.operation():
                rows = candidate.db.execute(
                    f"SELECT __row_id FROM events WHERE __row_id>=? AND __row_id<? "
                    f"AND regexp_full_match({expression}, '[0-9]{{1,20}}') "
                    f"AND try_cast({expression} AS HUGEINT)=? ORDER BY __row_id LIMIT ?",
                    [first, end, int(record), MAX_RECORD_CANDIDATES + 1],
                ).fetchall()
            if len(rows) > MAX_RECORD_CANDIDATES:
                return {
                    **result,
                    "message": "Too many rows in this source share the alert’s record ID to identify one.",
                }
            for (row,) in rows:
                if analysis == index and row == row_id:
                    continue
                values = library._row_values(candidate, row)
                original_values = {
                    key: value for key, value in values.items() if key.casefold() in available
                }
                fields = comparison(alert, original_values, channel_map)
                if fields is None:
                    continue
                identity = (path_key(folder, aliases, limits["path"]), row - first + 1)
                matches.setdefault(identity, (analysis, row, fields, original_values))
                if len(matches) > 1:
                    return {
                        **result,
                        "message": "Several original rows match this alert. A single exact source cannot be verified.",
                    }
    except _SourceUnavailable:
        return {
            **result,
            "message": "The parsed source analysis has changed or is unavailable and could not be verified.",
        }

    if not matches:
        return {
            **result,
            "message": "No current analysis contains a verified record for this EVTX file and alert.",
        }
    analysis, row, fields, values = next(iter(matches.values()))
    from fireblade.web.service import ServiceError

    try:
        source = library.timeline_source_row(identifier, analysis, row)
    except ServiceError:
        return {
            **result,
            "message": "The parsed source analysis has changed or is unavailable and could not be verified.",
        }
    source.update(
        file=paths[0],
        record_id=record,
        description=get(values, "MapDescription", "Description", "Provider"),
    )
    return {**result, "source": source, "fields": fields, "message": "Exact source verified."}
