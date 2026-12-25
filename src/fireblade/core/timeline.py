"""Disk-backed cross-artifact chronology with exact UTC nanosecond keys."""

import csv
import os
import re
import tempfile
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

from fireblade.core.collection_organization import _insert_stream, _source_ranges
from fireblade.core.errors import OperationCancelled
from fireblade.core.models import View, analysis_label
from fireblade.core.paths import evidence_name
from fireblade.core.sparse_union import FORMAT as SPARSE_UNION
from fireblade.core.timestamps import (
    calendar_clock_sql,
    calendar_text_sql,
    case_time,
    case_zone,
    source_timezone,
    sql_let,
    timestamp_key,
)
from fireblade.core.workspace_reader import WorkspaceReader

KINDS = {
    "text": "Tout le texte",
    "user": "Utilisateur",
    "ip": "Adresse IP",
    "path": "Chemin",
    "hash": "Empreinte",
}


def field_kind(header):
    value = re.sub(r"[^a-z0-9]", "", header.casefold())
    if any(
        token in value
        for token in ("username", "accountname", "userid", "subjectuser", "targetuser")
    ) or value in ("user", "utilisateur", "account"):
        return "user"
    if any(
        token in value
        for token in ("ipaddress", "sourceip", "destinationip", "remoteip", "localip")
    ) or value in (
        "ip",
        "srcip",
        "dstip",
        "sourceaddress",
        "destinationaddress",
        "remoteaddress",
        "localaddress",
        "adressedistante",
        "adresselocale",
        "adressesource",
        "adressedestination",
    ):
        return "ip"
    if any(
        token in value
        for token in ("filepath", "fullpath", "targetpath", "imagepath", "executablepath")
    ) or value in ("path", "chemin", "image", "filename"):
        return "path"
    if any(token in value for token in ("sha256", "sha1", "md5", "sha512")) or value in (
        "hash",
        "hashes",
        "empreinte",
    ):
        return "hash"
    return None


DATE_TIME = "date+time"
UTC_NAMES = ("timestamputc", "timecreatedutc", "datetimeutc", "horodatageutc", "dateheureutc")
COMBINED_NAMES = (
    "timestamp",
    "timecreated",
    "datetime",
    "eventtime",
    "lastwritetimestamp",
    "lastwritetime",
    "creationtime",
    "createdon",
    "lastrun",
)
SPLIT_NAMES = (("date", "time"), ("logdate", "logtime"), ("jour", "heure"))
SINGLE_NAMES = ("date", "time", "horodatage", "dateheure")
CATSCALE_FILE_CLOCKS = (
    "Dernière modification",
    "Dernier accès",
    "Changement métadonnées",
    "Création",
)
TIMELINE_GROUPS = {
    "analysis": "cast(source AS VARCHAR)",
    "day": (
        "CAST(DATE '1970-01-01' + CAST(time_ns // 86400000000000 "
        "- CASE WHEN time_ns % 86400000000000 < 0 THEN 1 ELSE 0 END AS INTEGER) AS VARCHAR)"
    ),
    "date_status": "CASE WHEN time_ns IS NULL THEN 'Undated' ELSE 'Dated' END",
    "bookmark": "CASE WHEN bookmarked THEN 'Bookmarked' ELSE 'Unmarked' END",
}
TIMELINE_COLUMN_TEXT = {
    "date": (
        "CASE WHEN time_ns IS NULL THEN '(undated)' ELSE "
        "strftime(make_timestamp(CAST((time_ns - ((time_ns % 1000000000 + 1000000000) % 1000000000)) "
        "// 1000 AS BIGINT)), '%Y-%m-%d %H:%M:%S') || "
        "CASE WHEN time_ns % 1000000000 = 0 THEN '' ELSE '.' || "
        "lpad(CAST((time_ns % 1000000000 + 1000000000) % 1000000000 AS VARCHAR),9,'0') END || 'Z' END"
    ),
    "row": "CAST(row_id AS VARCHAR)",
    "summary": "summary",
    "note": "note",
}
TIMELINE_COLUMN_SORT = {
    "date": "time_ns",
    "analysis": "list_extract(?::INTEGER[], source + 1)",
    "row": "row_id",
    "summary": "lower(summary)",
    "note": "lower(note)",
}


def timeline_column_options(column_filters, sort):
    """Normalize the five visible timeline columns before any index work."""
    if column_filters is None:
        column_filters = {}
    if not isinstance(column_filters, dict) or any(
        key not in TIMELINE_COLUMN_SORT or not isinstance(text, str)
        for key, text in column_filters.items()
    ):
        raise ValueError("Invalid timeline column filters.")
    if not isinstance(sort, str) or sort not in TIMELINE_COLUMN_SORT:
        raise ValueError("Invalid timeline sort column.")
    return {key: value.strip() for key, value in column_filters.items() if value.strip()}


def normalized_headers(headers):
    return [re.sub(r"[^a-z0-9]", "", name.casefold()) for name in headers]


def split_date_time(headers):
    """The (date, time) columns of a source that stores them separately.

    IIS and W3C exports write `date` and `time` in two columns; indexing the
    date alone silently sets every event to midnight.
    """
    return next(iter(_split_clocks(normalized_headers(headers))), None)


def _split_clocks(names):
    return [
        (names.index(date), names.index(clock))
        for date, clock in SPLIT_NAMES
        if date in names and clock in names
    ]


# Only fields declaring an epoch and a unit qualify for integer conversion.
EPOCH_SCALES = {
    "unixtimestamp": 10**9,
    "unixseconds": 10**9,
    "epochseconds": 10**9,
    "unixtimestampms": 10**6,
    "unixmilliseconds": 10**6,
    "epochmilliseconds": 10**6,
    "unixtimestampus": 1000,
    "unixmicroseconds": 1000,
    "epochmicroseconds": 1000,
    "unixtimestampns": 1,
    "unixnanoseconds": 1,
    "epochnanoseconds": 1,
    "filetime": 100,
    "windowsfiletime": 100,
    "webkitmicroseconds": 1000,
    "webkittimestamp": 1000,
    "chromiummicroseconds": 1000,
    "netticks": 100,
    "dotnetticks": 100,
}
EPOCH_ORIGINS = {
    "filetime": 116444736000000000,
    "windowsfiletime": 116444736000000000,
    "webkitmicroseconds": 11644473600000000,
    "webkittimestamp": 11644473600000000,
    "chromiummicroseconds": 11644473600000000,
    "netticks": 621355968000000000,
    "dotnetticks": 621355968000000000,
}
ARTIFACT_CLOCK = re.compile(
    r"(?:timestamp|datetime|horodatage|dateheure|creationtime|starttime|endtime|"
    r"terminationtime|modificationtime|modifiedtime|createdtime|access(?:ed)?time|"
    r"writetime|eventtime|detectiontime|recordedtime|observedtime|boottime|bootuptime|logontime|"
    r"(?:creation|start|end|modified|event)date|date(?:de)?creation|heure(?:de)?creation|"
    r"(?:created|modified|deleted|"
    r"accessed|started|ended|detected|observed|collected)at)(?:utc|local|gmt)?$"
)
HEADER_CLOCK_ZONE = re.compile(
    r"\s*\(((?:UTC|GMT)(?: *[+-][0-9:]+)?|[A-Za-z][\w+-]*(?:/[\w+-]+)+)\)\s*$", re.I
)


def _clock_header(header):
    annotation = HEADER_CLOCK_ZONE.search(header)
    if annotation:
        try:
            return header[: annotation.start()], source_timezone(annotation[1])
        except ValueError:
            pass
    name = normalized_headers([header])[0]
    return header, "UTC" if name.endswith(("utc", "gmt")) else None


def time_candidates(headers, preferred=()):
    """Ordered, evidence-named clocks. A split clock is a single candidate."""
    from fireblade.core.profile_catalog import CATALOG

    described = [_clock_header(header) for header in headers]
    names = normalized_headers(name for name, _ in described)
    by_name = {}
    for i, name in enumerate(names):
        by_name.setdefault(name, i)
    pairs = _split_clocks(names)
    paired = {index: pair for pair in pairs for index in pair}
    candidates = [paired.get(i, i) for i in preferred if type(i) is int and 0 <= i < len(names)]
    declared = {name for profile in CATALOG for name in normalized_headers(profile["timestamp"])}
    declared.update(EPOCH_SCALES)
    declared.update(
        ("lastvisittime", "visittime", "lastvisited", "lastmodifieddate", "mtime", "ctime", "atime")
    )
    candidates.extend(by_name[name] for name in UTC_NAMES if name in by_name)
    candidates.extend(
        i
        for i, (header, zone) in enumerate(described)
        if zone and header != headers[i] and i not in paired
    )
    candidates.extend(
        i
        for i, name in enumerate(names)
        if name.endswith("utc")
        and (name in declared or name[:-3] in declared or name[:-3] in COMBINED_NAMES)
    )
    candidates.extend(by_name[name] for name in COMBINED_NAMES if name in by_name)
    if {"path", "sha256", "modifiedutc", "archivemodifiedlocal"} <= by_name.keys():
        # A binary inventory row describes the file itself. Prefer its recorded UTC
        # modification time; fall back to the ZIP wall clock in the source timezone.
        candidates.extend((by_name["modifiedutc"], by_name["archivemodifiedlocal"]))
    candidates.extend(pairs)
    candidates.extend(
        by_name[name] for name in SINGLE_NAMES if name in by_name and by_name[name] not in paired
    )
    if {"sourcecreated", "sourcemodified", "targetcreated"} <= by_name.keys():
        candidates.append(by_name["sourcemodified"])
    # CatScale stat exports keep their French schema in saved analyses. Use
    # the file's modification clock before the other recorded stat clocks.
    candidates.extend(
        by_name[name] for name in normalized_headers(CATSCALE_FILE_CLOCKS) if name in by_name
    )
    candidates.extend(i for i, name in enumerate(names) if name in declared and i not in paired)
    candidates.extend(
        i for i, name in enumerate(names) if i not in paired and ARTIFACT_CLOCK.search(name)
    )
    candidates.extend(i for i, name in enumerate(names) if name.endswith("utc"))
    return list(dict.fromkeys(candidates))


def selected_time_candidates(case, document, columns):
    """Use an explicit clock choice, or evidence-named fallbacks for each row."""
    if document.path in columns:
        spec = columns[document.path]
        if spec == DATE_TIME:
            spec = split_date_time(case.headers)
        parts = spec if isinstance(spec, tuple) else (spec,)
        return (
            [spec]
            if len(parts) in (1, 2)
            and all(type(i) is int and 0 <= i < len(case.headers) for i in parts)
            else []
        )
    return discover_time_columns(case, document.view.timestamp_columns)


def discover_time_columns(case, preferred=()):
    """Use named clocks first, then validate timestamp-like values in a bounded sample."""
    if not preferred and case.info.get("storage_format") == SPARSE_UNION:
        preferred = [3]
    candidates = time_candidates(case.headers, preferred)
    # Sparse grids can have hundreds of thousands of virtual fields. Their
    # common clock and original column names still supply the known candidates.
    if case.sparse or not case.info.get("rows"):
        return candidates
    named = {i for spec in candidates for i in (spec if isinstance(spec, tuple) else (spec,))}
    rows = int(case.info["rows"])
    starts = (1, max(1, rows // 2 - 7), max(1, rows - 15))
    sample = sorted({row for start in starts for row in range(start, min(rows + 1, start + 16))})
    # CatScale's collection receipt is metadata, including when it contains a
    # full calendar value. Ordinary CSVs may legitimately call an event clock
    # Collecte, so limit this exclusion to the reader or its saved row schema.
    names = normalized_headers(case.headers)
    catscale = case.info.get("parser") == "CatScale" or {
        "type",
        "lecture",
        "famille",
        "source",
        "ligne",
    } <= set(names)
    remaining = [
        i
        for i, name in enumerate(names)
        if i not in named and not (catscale and name == "collecte")
    ]
    for offset in range(0, len(remaining), 64):
        case.check_cancelled()
        indexes = remaining[offset : offset + 64]
        projections = ",".join(f"left({case.column(i)}, 121)" for i in indexes)
        observed = case.db.execute(
            f"SELECT {projections} FROM events WHERE __row_id IN (SELECT unnest(?::BIGINT[]))",
            [sample],
        ).fetchall()
        potential = [
            (index, value)
            for record in observed
            for index, value in zip(indexes, record)
            if value and len(value) <= 120 and re.search(r"\d{1,2}:\d{2}", value)
        ]
        if not potential:
            continue
        positions, values = zip(*potential)
        recognized = case.db.execute(
            f"SELECT DISTINCT pos FROM (SELECT unnest(?::INTEGER[]) pos, unnest(?::VARCHAR[]) raw) "
            f"WHERE isfinite(try_cast({calendar_text_sql('raw')} AS TIMESTAMPTZ)) ORDER BY pos",
            [list(positions), list(values)],
        ).fetchall()
        candidates.extend(index for (index,) in recognized)
    return candidates


def guess_time_columns(headers, preferred=()):
    """The first clock, for callers that can only present one per analysis."""
    return next(iter(time_candidates(headers, preferred)), None)


def clock_zone_column(headers):
    names = normalized_headers(headers)
    return next(
        (
            names.index(name)
            for name in ("timezone", "utcoffset", "timezoneoffset")
            if name in names
        ),
        None,
    )


def clock_choice_sql(case, candidates, zone="UTC", date_order="auto"):
    """Select an interpretable clock and its exact field together for each record."""
    readings, labels = [], []
    common = (
        case.column(3)
        if getattr(case, "info", {}).get("storage_format") == SPARSE_UNION and candidates[:1] == [3]
        else None
    )
    headers, declarations = zip(*map(_clock_header, case.headers)) if case.headers else ((), ())
    names = normalized_headers(headers)
    zone_index = clock_zone_column(case.headers)
    for spec in candidates:
        if isinstance(spec, tuple):
            date, clock = (case.column(i) for i in spec)
            raw = f"trim({date}) || ' ' || nullif(trim({clock}), '')"
            label = " + ".join(case.headers[i] for i in spec)
            name = ""
            declared_zone = declarations[spec[1]] or declarations[spec[0]]
        else:
            raw = case.column(spec)
            label = case.headers[spec]
            name = names[spec]
            declared_zone = declarations[spec]
        if zone_index is not None and name not in EPOCH_SCALES and declared_zone is None:
            zone_value = f"trim({case.column(zone_index)})"
            # An offset recorded in the date cell takes precedence over a
            # separate zone field. Numeric offsets and zone names share parsing.
            suffix = (
                r"(?i)(?:Z|[+-]\d{1,2}(?::?\d{2}){0,2}| (?:UTC|GMT|CET|CEST)| [\w+-]+/[\w/+-]+)\)?$"
            )
            needs_zone = rf"regexp_matches(fb_input, '\d{{1,2}}:\d{{2}}') AND NOT regexp_matches(trim(fb_input), '{suffix}')"
            raw = sql_let(
                raw,
                "fb_input",
                f"CASE WHEN {needs_zone} THEN fb_input || "
                f"CASE WHEN regexp_matches({zone_value}, '^[+-]|^[Zz]$') THEN {zone_value} "
                f"ELSE coalesce(' ' || nullif({zone_value}, ''), '') END ELSE fb_input END",
            )
            label += " + " + case.headers[zone_index]
        literal = label.replace("'", "''")
        epoch = "NULL::HUGEINT"
        if name in EPOCH_SCALES:
            value = f"trim({raw})"
            origin = EPOCH_ORIGINS.get(name)
            places = len(str(EPOCH_SCALES[name])) - 1
            shape = r"[+-]?[0-9]{1,21}"
            if places and origin is None:
                shape += rf"(\.[0-9]{{1,{places}}})?"
                # Assemble the signed nanosecond integer directly, including
                # negative fractions between -1 and zero.
                epoch = (
                    f"try_cast(split_part({value}, '.', 1) || "
                    f"rpad(split_part({value}, '.', 2), {places}, '0') AS HUGEINT)"
                )
            else:
                epoch = f"try_cast({value} AS DECIMAL(21,0))::HUGEINT"
            if origin is not None:
                epoch = f"(({epoch} - {origin}::HUGEINT) * {EPOCH_SCALES[name]})"
            epoch = (
                f"CASE WHEN regexp_full_match({value}, '{shape}') "
                + (f"AND try_cast({value} AS HUGEINT) > 0 " if origin is not None else "")
                + f"AND {epoch} BETWEEN -62135596800000000000::HUGEINT AND 253402300799999999999::HUGEINT THEN {epoch} END"
            )
        common_match = f"({common} = fb_raw)" if common and spec != 3 else "false"
        calendar = calendar_clock_sql("fb_raw", zone, declared_zone, date_order)
        reading = (
            f"struct_pack(raw := fb_raw, field := '{literal}', epoch := fb_epoch, match_common := {common_match}, "
            "ns := coalesce(fb_epoch, fb_clock.ns), status := CASE WHEN fb_epoch IS NULL THEN fb_clock.status ELSE 'epoch' END, "
            "zone := CASE WHEN fb_epoch IS NULL THEN fb_clock.zone ELSE 'UTC' END, "
            "assumed := fb_epoch IS NULL AND fb_clock.assumed, "
            "offset_seconds := CASE WHEN fb_epoch IS NULL THEN fb_clock.offset_seconds ELSE 0 END)"
        )
        readings.append(
            sql_let(
                raw,
                "fb_raw",
                sql_let(
                    epoch,
                    "fb_epoch",
                    sql_let(f"CASE WHEN fb_epoch IS NULL THEN {calendar} END", "fb_clock", reading),
                ),
            )
        )
        labels.append(label)
    empty = (
        "struct_pack(raw := NULL::VARCHAR, field := NULL::VARCHAR, epoch := NULL::HUGEINT, match_common := false, "
        "ns := NULL::HUGEINT, status := 'missing', zone := NULL::VARCHAR, assumed := false, "
        "offset_seconds := NULL::INTEGER)"
    )
    if not readings:
        return empty, labels
    if len(readings) == 1:
        return readings[0], labels
    # A combined grid's common field summarizes the supplying column. Preserve
    # that original field's UTC or epoch semantics when both contain the same value.
    usable = (
        ["clock.ns IS NOT NULL AND clock.status <> 'date_only' AND clock.match_common"]
        if common
        else []
    )
    usable.extend(
        (
            "clock.ns IS NOT NULL AND clock.status <> 'date_only'",
            "clock.ns IS NOT NULL",
            "nullif(trim(clock.raw), '') IS NOT NULL",
        )
    )
    choice = ", ".join(
        f"list_extract(list_filter(fb_readings, lambda clock: {condition}),1)"
        for condition in usable
    )
    return sql_let(
        f"[{', '.join(readings)}]", "fb_readings", f"coalesce({choice}, {empty})"
    ), labels


def guess_time_column(headers, preferred=()):
    """Single-column guess, for callers that present one column per analysis."""
    guess = guess_time_columns(headers, preferred)
    return guess[0] if type(guess) is tuple else guess


def saved_columns(state):
    """Validated per-analysis date columns from a saved timeline state.

    Settings written before 0.2.3 may hold an index guessed from the source
    headers, which could point at the wrong column: those are dropped once and
    rebuilt from the analysis schema.
    """
    columns = state.get("columns", {})
    if (
        not isinstance(columns, dict)
        or len(columns) > 1000
        or any(
            not isinstance(key, str)
            or (
                value is not None
                and value != DATE_TIME
                and (type(value) is not int or not 0 <= value < 10000)
            )
            for key, value in columns.items()
        )
    ):
        raise ValueError("Colonnes temporelles invalides")
    return {} if state.get("version") != 2 else columns


def utc_label(ns):
    if ns is None:
        return "Sans date"
    seconds, fraction = divmod(int(ns), 1_000_000_000)
    try:
        date = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)
        return (
            f"{date.year:04}-{date.month:02}-{date.day:02} {date.hour:02}:{date.minute:02}:{date.second:02}"
            + (f".{fraction:09d}" if fraction else "")
            + " UTC"
        )
    except (OverflowError, ValueError):
        return str(ns) + " ns UTC"


class TimelineStore:
    PAGE_SIZE = 250

    def __init__(self, directory=None, memory_mb=256, *, existing=None):
        self.memory_mb = max(64, int(memory_mb))
        self.temporary = None
        if existing is None:
            self.temporary = tempfile.TemporaryDirectory(
                prefix="fireblade-timeline-", dir=directory
            )
            self.root = Path(self.temporary.name)
            self.path = self.root / "timeline.duckdb"
        else:
            self.path = Path(existing)
            self.root = self.path.parent
        self.db = self._connect()
        self.lock = threading.RLock()
        self.reader = None
        self.sources = []
        self.display_labels = None
        self.zone = "UTC"
        self.group_values = dict(TIMELINE_GROUPS)
        self.column_text = dict(TIMELINE_COLUMN_TEXT)
        self.closed = False
        if existing is None:
            self.db.execute(
                "CREATE TABLE events(source INTEGER, row_id BIGINT, time_ns HUGEINT, source_time VARCHAR, "
                "summary VARCHAR, note VARCHAR, bookmarked BOOLEAN, naive BOOLEAN, text VARCHAR, "
                "users VARCHAR, ips VARCHAR, paths VARCHAR, hashes VARCHAR, clock_field VARCHAR, "
                "clock_status VARCHAR, clock_zone VARCHAR, clock_offset INTEGER)"
            )

    def _connect(self):
        db = duckdb.connect(str(self.path))
        db.execute(f"SET memory_limit='{self.memory_mb}MB'")
        db.execute("SET threads=1")
        db.execute("SET preserve_insertion_order=false")
        db.execute("SET enable_progress_bar=false")
        # Interpret naive source dates the same way as Case on every machine.
        db.execute("SET TimeZone='UTC'")
        return db

    def publish(self, target):
        """Publish a completed index from a temporary directory on the same filesystem."""
        with self.lock:
            self.db.close()
            self.closed = True
            self.path.chmod(0o600)
            self.path.replace(target)
            self.temporary.cleanup()
            self.temporary = None
            self.path = Path(target)
            self.root = self.path.parent
            self.db = self._connect()
            self.closed = False

    def close(self):
        with self.lock:
            if not self.closed:
                self.db.close()
                self.closed = True
            if self.temporary is not None:
                self.temporary.cleanup()
                self.temporary = None

    def interrupt(self):
        if self.reader:
            self.reader.interrupt()
        if not self.closed:
            self.db.interrupt()

    def build(
        self,
        reader: WorkspaceReader,
        columns,
        respect_filters=False,
        progress=lambda _: None,
        timezones=None,
        date_orders=None,
    ):
        self.reader = reader
        with self.lock:
            try:
                self.db.execute("BEGIN")
                self.db.execute("DELETE FROM events")
                sources = []
                for number, document in enumerate(reader.documents):
                    reader.check()
                    progress(
                        f"Chronologie · lecture de l’analyse {number + 1}/{len(reader.documents)} : {analysis_label(document.source_info)}"
                    )
                    source = dict(
                        id=number,
                        path=document.path,
                        name=evidence_name(document.source_info["path"]),
                        original=document.source_info["path"],
                        sha256=document.source_info.get("sha256", ""),
                        rows=0,
                        dated=0,
                        undated=0,
                        naive=0,
                        timezone=(timezones or {}).get(document.path, "UTC"),
                        date_order=(date_orders or {}).get(document.path, "auto"),
                        error="",
                        column=None,
                    )
                    stage = "reading"
                    written = 0
                    try:
                        with reader.open(document) as case:
                            # A chosen column (None included) wins. Otherwise the
                            # date column is resolved against this analysis's own
                            # headers, which is the only list the view indices
                            # refer to: a snapshot does not carry derived columns.
                            candidates = selected_time_candidates(case, document, columns)
                            selection, labels = clock_choice_sql(
                                case, candidates, source["timezone"], source["date_order"]
                            )
                            first = candidates[0] if candidates else None
                            source["column"] = first[0] if isinstance(first, tuple) else first
                            source["combined"] = isinstance(first, tuple)
                            source["column_name"] = labels[0] if labels else ""
                            source["clock_fields"] = labels
                            time = "__clock.raw"
                            key = "__clock.ns"
                            fields = {
                                kind: [
                                    case.column(i)
                                    for i, header in enumerate(case.headers)
                                    if field_kind(header) == kind
                                ]
                                for kind in ("user", "ip", "path", "hash")
                            }
                            arrays = [
                                f"to_json(list_value({','.join(fields[kind])}))"
                                if fields[kind]
                                else "'[]'"
                                for kind in ("user", "ip", "path", "hash")
                            ]
                            all_columns = [case.column(i) for i in range(len(case.headers))]
                            text = "concat_ws(chr(31)," + ",".join(all_columns) + ")"
                            if case.sparse:
                                from fireblade.core.sparse_union import values_sql

                                arrays = [
                                    f"to_json({values_sql(case, [i for i, header in enumerate(case.headers) if field_kind(header) == kind])})"
                                    for kind in ("user", "ip", "path", "hash")
                                ]
                                text = f"array_to_string({values_sql(case)}, chr(31))"
                            summary_columns = [
                                case.column(i)
                                for i, h in enumerate(case.headers)
                                # where the evidence file sits, and Fireblade's own bookkeeping
                                # columns, say nothing about the event: they only crowd it out
                                if h.casefold() not in ("sourcefile", "source file", "evtxfile")
                                and not h.casefold().startswith("fireblade_")
                                and (
                                    field_kind(h)
                                    or any(
                                        s in h.casefold()
                                        for s in (
                                            "description",
                                            "commandline",
                                            "eventid",
                                            "rule",
                                            "artifact",
                                            "payload",
                                            "provider",
                                        )
                                    )
                                )
                            ][:8]
                            if not summary_columns:
                                summary_columns = all_columns[:5]
                            summary = (
                                "left(concat_ws(' · ',"
                                + ",".join("left(" + c + ",200)" for c in summary_columns)
                                + "),1000)"
                            )
                            naive = f"({key}) IS NOT NULL AND __clock.assumed"
                            where, args = case.where(document.view if respect_filters else View())
                            bookmark = f"b.row_id=events.__row_id AND b.column_id={case.ROW_NOTE}"
                            query = (
                                f"SELECT {number} AS source, __row_id AS row_id, ({key}) AS time_ns, {time} AS source_time, "
                                f"{summary} AS summary, (SELECT note FROM bookmarks b WHERE {bookmark}) AS note, "
                                f"EXISTS(SELECT 1 FROM bookmarks b WHERE {bookmark}) AS bookmarked, "
                                f"{naive} AS naive, {text} AS text, "
                                + ",".join(
                                    f"{value} AS {name}"
                                    for value, name in zip(
                                        arrays, ("users", "ips", "paths", "hashes")
                                    )
                                )
                                + ", __clock.field AS clock_field, __clock.status AS clock_status, "
                                f"__clock.zone AS clock_zone, __clock.offset_seconds AS clock_offset "
                                f"FROM (SELECT *, {selection} AS __clock FROM events"
                            )
                            from fireblade.core.coverage import analysis_fingerprint

                            source["analysis_fingerprint"] = analysis_fingerprint(
                                case, reader.check
                            )
                            # Fully evaluate each source range before its result enters
                            # the timeline transaction. A bad source may be skipped;
                            # a destination failure must roll back the whole rebuild.
                            batch = "timeline_batch_" + uuid.uuid4().hex
                            for first, last in _source_ranges(case):
                                stage = "reading"
                                reader.check()
                                selection_where = where
                                if first != 1 or last != case.info["rows"]:
                                    selection_where += (" AND " if where else " WHERE ") + (
                                        f"__row_id BETWEEN {first} AND {last}"
                                    )
                                case.db.execute(
                                    f"CREATE TEMP TABLE {batch} AS {query}{selection_where}) events",
                                    args,
                                )
                                try:
                                    reader.check()
                                    stage = "indexing"
                                    written += _insert_stream(
                                        self.db, case.db.sql(f"SELECT * FROM temp.main.{batch}")
                                    )
                                    progress(
                                        f"Chronologie · analyse {number + 1}/{len(reader.documents)} · {written:,} événements indexés"
                                    )
                                finally:
                                    case.db.execute(f"DROP TABLE temp.main.{batch}")
                        self.measure_source(source)
                    except OperationCancelled:
                        raise
                    except Exception as exc:
                        # DuckDB errors in our transaction abort it; source errors do not.
                        if stage == "indexing":
                            raise
                        if written:
                            self.db.execute("DELETE FROM events WHERE source=?", [number])
                        source["error"] = str(exc)
                    sources.append(source)
                reader.check()
                self.db.execute("COMMIT")
                self.sources = sources
                self.display_labels = None
                return sources
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            finally:
                self.reader = None

    def measure_source(self, source):
        """Refresh counts and an actual example after a source's row selection changes."""
        stats = self.db.execute(
            "SELECT count(*),count(time_ns),count(*) FILTER(WHERE naive),count(*) FILTER(WHERE time_ns IS NULL AND (source_time IS NULL OR trim(source_time)='')),count(*) FILTER(WHERE time_ns IS NULL AND source_time IS NOT NULL AND trim(source_time)<>''), "
            "arg_min(struct_pack(raw := source_time, ns := time_ns::VARCHAR, assumed := naive, field := clock_field, "
            "status := clock_status, zone := clock_zone, offset_seconds := clock_offset), "
            "struct_pack(explicit := NOT naive, row_id := row_id)) FILTER (WHERE time_ns IS NOT NULL) FROM events WHERE source=?",
            [source["id"]],
        ).fetchone()
        source.update(
            rows=stats[0],
            dated=stats[1],
            undated=stats[0] - stats[1],
            naive=stats[2],
            empty_dates=stats[3],
            invalid_dates=stats[4],
            example=stats[5],
            clock_counts=dict(
                self.db.execute(
                    "SELECT clock_status,count(*) FROM events WHERE source=? GROUP BY clock_status",
                    [source["id"]],
                ).fetchall()
            ),
        )
        if stats[4]:
            source["invalid_examples"] = [
                dict(row_id=r[0], value=r[1], field=r[2], status=r[3])
                for r in self.db.execute(
                    "SELECT row_id,left(source_time,200),clock_field,clock_status FROM events WHERE source=? AND time_ns IS NULL AND source_time IS NOT NULL AND trim(source_time)<>'' ORDER BY row_id LIMIT 5",
                    [source["id"]],
                ).fetchall()
            ]

    def set_display_timezone(self, zone):
        """Group and search the dates actually displayed; event order stays in UTC."""
        case_zone(zone)
        self.db.execute("SET TimeZone=?", [zone])
        self.zone = zone
        fraction = "((time_ns % 1000000000 + 1000000000) % 1000000000)"
        instant = f"make_timestamptz(CAST((time_ns - {fraction}) // 1000 AS BIGINT))"
        if zone == "UTC":
            offset = "'Z'"
        else:
            suffix = f"strftime({instant}, '%z')"
            offset = f"({suffix} || CASE WHEN length({suffix}) = 3 THEN ':00' ELSE '' END)"
        self.group_values["day"] = f"strftime({instant}, '%Y-%m-%d')"
        self.column_text["date"] = (
            f"CASE WHEN time_ns IS NULL THEN '(undated)' ELSE strftime({instant}, '%Y-%m-%d %H:%M:%S') || "
            f"CASE WHEN {fraction} = 0 THEN '' ELSE '.' || rtrim(lpad(CAST({fraction} AS VARCHAR),9,'0'),'0') END || {offset} END"
        )

    def where(
        self,
        *,
        start=None,
        end=None,
        sources=None,
        text="",
        kind="text",
        exact=False,
        bookmarks=False,
        include_undated=False,
        grouping=(),
        column_filters=None,
    ):
        clauses, args = [], []
        if sources is not None:
            clauses.append("source IN (SELECT unnest(?::INTEGER[]))")
            args.append(list(sources))
        dates = []
        if start is not None:
            dates.append("time_ns>=cast(? AS HUGEINT)")
            args.append(str(int(start)))
        if end is not None:
            dates.append("time_ns<=cast(? AS HUGEINT)")
            args.append(str(int(end)))
        if dates:
            clauses.append(
                "(" + " AND ".join(dates) + (" OR time_ns IS NULL" if include_undated else "") + ")"
            )
        if bookmarks:
            clauses.append("bookmarked")
        for field, value in grouping:
            clauses.append(f"{self.group_values[field]} IS NOT DISTINCT FROM ?")
            args.append(value)
        if kind not in KINDS:
            raise ValueError("Type de corrélation invalide")
        if text:
            if kind == "text":
                clauses.append(
                    "lower(coalesce(text,'')) = lower(?)"
                    if exact
                    else "contains(lower(coalesce(text,'')),lower(?))"
                )
            else:
                column = {"user": "users", "ip": "ips", "path": "paths", "hash": "hashes"}[kind]
                value = "json_extract_string(j.value,'$')"
                comparison = (
                    f"lower(trim({value}))=lower(trim(?))"
                    if exact
                    else f"contains(lower({value}),lower(?))"
                )
                clauses.append(f"EXISTS(SELECT 1 FROM json_each({column}) j WHERE {comparison})")
            args.append(text)
        for field, query in timeline_column_options(column_filters, "date").items():
            if field == "analysis":
                query = query.casefold()
                clauses.append("source IN (SELECT unnest(?::INTEGER[]))")
                args.append(
                    [index for index, label in enumerate(self._analysis_labels()) if query in label]
                )
            else:
                value = self.column_text[field]
                clauses.append(f"contains(lower(coalesce({value},'')),lower(?))")
                args.append(query)
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), args

    def _analysis_labels(self):
        labels = (
            self.display_labels
            if self.display_labels is not None
            else [source["name"] for source in self.sources]
        )
        return [label.casefold() for label in labels]

    def _order(self, sort, descending):
        timeline_column_options(None, sort)
        direction = "DESC" if descending else "ASC"
        args = []
        if sort == "analysis":
            labels = self._analysis_labels()
            positions = {label: rank for rank, label in enumerate(sorted(set(labels)))}
            args.append([positions[label] for label in labels])
        return f" ORDER BY {TIMELINE_COLUMN_SORT[sort]} {direction} NULLS LAST,source,row_id", args

    def extent(self, **filters):
        where, args = self.where(**filters)
        with self.lock:
            return self.db.execute(
                "SELECT min(time_ns),max(time_ns),count(*),count(time_ns) FROM events" + where, args
            ).fetchone()

    def update_bookmarks(self, analysis_path, notes):
        """Refresh indexed row bookmarks after the source analysis commits its changes."""
        sources = [source["id"] for source in self.sources if source["path"] == analysis_path]
        if not sources or not notes:
            return
        with self.lock:
            self.db.execute(
                "UPDATE events SET note=changed.note, bookmarked=changed.note IS NOT NULL "
                "FROM (SELECT unnest(?::BIGINT[]) AS row_id, unnest(?::VARCHAR[]) AS note) changed "
                "WHERE events.row_id=changed.row_id AND source IN (SELECT unnest(?::INTEGER[]))",
                [list(notes), list(notes.values()), sources],
            )

    def page(self, offset=0, *, sort="date", descending=False, clock_details=False, **filters):
        where, args = self.where(**filters)
        order, order_args = self._order(sort, descending)
        offset = max(0, int(offset))
        with self.lock:
            count = self.db.execute("SELECT count(*) FROM events" + where, args).fetchone()[0]
            columns = "SELECT source,row_id,time_ns,source_time,summary,note,bookmarked,naive,clock_field "
            columns += (
                ",clock_status,clock_zone,clock_offset " if clock_details else ""
            ) + "FROM events"
            window = where + order + " LIMIT ? OFFSET ?"
            params = [*args, *order_args, self.PAGE_SIZE, offset]
            if offset >= self.PAGE_SIZE:
                # Sorting all preceding wide summaries and notes can exhaust a
                # small memory budget. Fetch the payload for just this page.
                window = f" WHERE rowid IN (SELECT rowid FROM events{window})" + order
                params.extend(order_args)
            rows = self.db.execute(columns + window, params).fetchall()
            return dict(count=count, rows=rows)

    def grouped(self, field, offset=0, **filters):
        value = self.group_values[field]
        where, args = self.where(**filters)
        with self.lock:
            rows = self.db.execute(
                f"SELECT {value} AS value, count(*) AS total, count(*) OVER () FROM events{where} "
                "GROUP BY 1 ORDER BY total DESC, value LIMIT ? OFFSET ?",
                [*args, self.PAGE_SIZE, max(0, int(offset))],
            ).fetchall()
        return {
            "count": rows[0][2] if rows else 0,
            "groups": [[value, count] for value, count, _ in rows],
            "rows": [],
        }

    def histogram(self, start, end, bins=120, **filters):
        if int(end) < int(start):
            raise ValueError("Période de chronologie invalide")
        span = int(end) - int(start) + 1
        bins = max(1, min(512, int(bins), span))
        width = (span + bins - 1) // bins
        bins = (span + width - 1) // width
        where, args = self.where(start=start, end=end, **filters)
        where += " AND time_ns IS NOT NULL"
        with self.lock:
            rows = self.db.execute(
                "SELECT source,((time_ns-cast(? AS HUGEINT))//cast(? AS HUGEINT))::INTEGER AS bucket,count(*),count(*) FILTER(WHERE bookmarked) FROM events"
                + where
                + " GROUP BY source,bucket ORDER BY source,bucket",
                [str(int(start)), str(width)] + args,
            ).fetchall()
        return dict(start=int(start), end=int(end), width=width, bins=bins, rows=rows)

    def parse_time(self, value):
        with self.lock:
            result = self.db.execute(
                "SELECT " + timestamp_key("cast(? AS VARCHAR)"), [value, value]
            ).fetchone()[0]
        if result is None:
            raise ValueError("Date ISO invalide ; indiquez le fuseau (ex. 2026-01-01T12:00:00Z)")
        return int(result)

    def export_csv(
        self, target, *, receipt=False, header_labels=None, sort="date", descending=False, **filters
    ):
        from fireblade.core.case_package import check_cancelled
        from fireblade.core.paths import protected_destination

        target = Path(target).resolve()
        if protected_destination(
            target, [s[key] for s in self.sources for key in ("path", "original")]
        ):
            raise ValueError("L’export ne peut pas remplacer une analyse ou sa source")
        where, args = self.where(**filters)
        order, order_args = self._order(sort, descending)
        temporary = None
        try:
            with (
                self.lock,
                tempfile.NamedTemporaryFile(
                    "w",
                    encoding="utf-8-sig",
                    newline="",
                    dir=target.parent,
                    suffix=".partial",
                    delete=False,
                ) as stream,
            ):
                temporary = Path(stream.name)
                from fireblade.core.coverage import RowDigest, verify_export

                content = RowDigest()
                writer = csv.writer(stream)
                headers = [
                    "Date_UTC",
                    "Analyse",
                    "Source",
                    "Ligne_source",
                    "Date_source",
                    "Résumé_d’événement",
                    "Note",
                    "Signet",
                    "Fuseau_UTC_supposé",
                    "SHA256_source_à_l_import",
                ]
                custom_zones = any(
                    source.get("timezone", "UTC") != "UTC" for source in self.sources
                )
                if custom_zones:
                    headers.append("Fuseau_source_supposé")
                headers.append("Champ_de_date")
                headers.extend(("Clock_status", "Clock_zone", "UTC_offset_seconds"))
                if self.zone != "UTC":
                    headers.append(f"Case_time ({self.zone})")
                if header_labels:
                    headers = [header_labels.get(name, name) for name in headers]
                writer.writerow(headers)
                expected = self.db.execute("SELECT count(*) FROM events" + where, args).fetchone()[
                    0
                ]
                cursor = self.db.execute(
                    "SELECT source,row_id,time_ns,source_time,summary,note,bookmarked,naive,clock_field,clock_status,clock_zone,clock_offset FROM events"
                    + where
                    + order,
                    [*args, *order_args],
                )
                count = 0
                while rows := cursor.fetchmany(2048):
                    check_cancelled()
                    for row in rows:
                        source = self.sources[row[0]]
                        values = [
                            utc_label(row[2]),
                            source["path"],
                            source["original"],
                            row[1],
                            row[3],
                            row[4],
                            row[5],
                            row[6],
                            row[7] and source.get("timezone", "UTC") == "UTC",
                            source["sha256"],
                        ]
                        if custom_zones:
                            values.append(source.get("timezone", "UTC") if row[7] else "")
                        values.append(row[8])
                        values.extend(row[9:12])
                        if self.zone != "UTC":
                            values.append(
                                case_time(values[0], self.zone) if row[2] is not None else ""
                            )
                        content.update(values)
                        writer.writerow(values)
                    count += len(rows)
            if count != expected:
                raise ValueError(f"Export incomplet : {count} / {expected} lignes")
            verified = verify_export(
                temporary, expected, headers, content.hexdigest(), checker=check_cancelled
            )
            sha = verified["sha256"]
            check_cancelled()
            os.replace(temporary, target)
            if receipt:
                return dict(
                    path=str(target),
                    expected=expected,
                    written=count,
                    sha256=sha,
                    verified_rows=verified["verified_rows"],
                    content_sha256=verified["content_sha256"],
                    filters=filters,
                    partial=any(s["error"] for s in self.sources),
                    undated=sum(s["undated"] for s in self.sources),
                    sources=self.sources,
                )
            return count
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
