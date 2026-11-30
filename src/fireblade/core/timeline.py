"""Disk-backed cross-artifact chronology with exact UTC nanosecond keys."""

import csv
import os
import re
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

from fireblade.core.csv_chunks import csv_chunks
from fireblade.core.errors import OperationCancelled
from fireblade.core.models import View, analysis_label
from fireblade.core.paths import evidence_name
from fireblade.core.timestamps import timestamp_key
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
TIMELINE_GROUPS = {
    "analysis": "cast(source AS VARCHAR)",
    "day": (
        "CAST(DATE '1970-01-01' + CAST(time_ns // 86400000000000 "
        "- CASE WHEN time_ns % 86400000000000 < 0 THEN 1 ELSE 0 END AS INTEGER) AS VARCHAR)"
    ),
    "date_status": "CASE WHEN time_ns IS NULL THEN 'Undated' ELSE 'Dated' END",
    "bookmark": "CASE WHEN bookmarked THEN 'Bookmarked' ELSE 'Unmarked' END",
}


def normalized_headers(headers):
    return [re.sub(r"[^a-z0-9]", "", name.casefold()) for name in headers]


def split_date_time(headers):
    """The (date, time) columns of a source that stores them separately.

    IIS and W3C exports write `date` and `time` in two columns; indexing the
    date alone silently sets every event to midnight.
    """
    normalized = normalized_headers(headers)
    for date_name, time_name in SPLIT_NAMES:
        if date_name in normalized and time_name in normalized:
            return (normalized.index(date_name), normalized.index(time_name))
    return None


def guess_time_columns(headers, preferred=()):
    """Date column to index: an int, a (date, time) pair, or None.

    Order: an explicit analyst choice, then an explicit UTC column, then a
    combined date column, then the date+time pair, then a lone date-ish column.
    """
    for index in preferred:
        if type(index) is int and 0 <= index < len(headers):
            return index
    normalized = normalized_headers(headers)
    # An explicit UTC suffix is authoritative: a normalized column
    # (Horodatage UTC, TimestampUtc) must win over the raw column it was
    # derived from (Horodatage, Timestamp), even when both are present.
    for name in UTC_NAMES:
        if name in normalized:
            return normalized.index(name)
    for name in COMBINED_NAMES:
        if name in normalized:
            return normalized.index(name)
    pair = split_date_time(headers)
    if pair is not None:
        return pair
    for name in SINGLE_NAMES:
        if name in normalized:
            return normalized.index(name)
    if {"sourcecreated", "sourcemodified", "targetcreated"}.issubset(normalized):
        return normalized.index("sourcemodified")
    return next((i for i, name in enumerate(normalized) if name.endswith("utc")), None)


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

    def __init__(self, directory=None, memory_mb=256):
        self.temporary = tempfile.TemporaryDirectory(prefix="fireblade-timeline-", dir=directory)
        self.root = Path(self.temporary.name)
        self.db = duckdb.connect(str(self.root / "timeline.duckdb"))
        self.db.execute(f"SET memory_limit='{max(64, int(memory_mb))}MB'")
        self.db.execute("SET threads=1")
        self.db.execute("SET preserve_insertion_order=false")
        self.db.execute("SET enable_progress_bar=false")
        # Naive source dates are read as UTC, exactly like Case does when it
        # imports and filters. DuckDB would otherwise use the analyst's
        # timezone, so the same case would produce a different chronology on
        # another machine.
        self.db.execute("SET TimeZone='UTC'")
        self.lock = threading.RLock()
        self.reader = None
        self.sources = []
        self.closed = False
        self.memory_mb = max(64, int(memory_mb))
        self.db.execute(
            "CREATE TABLE events(source INTEGER, row_id BIGINT, time_ns HUGEINT, source_time VARCHAR, "
            "summary VARCHAR, note VARCHAR, bookmarked BOOLEAN, naive BOOLEAN, text VARCHAR, "
            "users VARCHAR, ips VARCHAR, paths VARCHAR, hashes VARCHAR)"
        )

    def close(self):
        with self.lock:
            if not self.closed:
                self.db.close()
                self.closed = True
                self.temporary.cleanup()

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
                        error="",
                        column=None,
                    )
                    stage = "reading"
                    try:
                        with reader.open(document) as case:
                            # A chosen column (None included) wins. Otherwise the
                            # date column is resolved against this analysis's own
                            # headers, which is the only list the view indices
                            # refer to: a snapshot does not carry derived columns.
                            spec = (
                                columns[document.path]
                                if document.path in columns
                                else guess_time_columns(
                                    case.headers,
                                    document.view.timestamp_columns or ([3] if case.sparse else []),
                                )
                            )
                            if spec == DATE_TIME:
                                spec = split_date_time(case.headers)
                            pair = spec if type(spec) is tuple else None
                            if pair and not all(
                                type(part) is int and 0 <= part < len(case.headers) for part in pair
                            ):
                                pair = None
                            index = pair[0] if pair else (spec if type(spec) is int else None)
                            source["column"] = index
                            source["combined"] = bool(pair)
                            if pair:
                                source["column_name"] = (
                                    case.headers[pair[0]] + " + " + case.headers[pair[1]]
                                )
                                time = f"concat_ws(' ', {case.column(pair[0])}, {case.column(pair[1])})"
                            else:
                                source["column_name"] = (
                                    case.headers[index]
                                    if type(index) is int and 0 <= index < len(case.headers)
                                    else ""
                                )
                                time = (
                                    case.column(index)
                                    if type(index) is int and 0 <= index < len(case.headers)
                                    else "NULL::VARCHAR"
                                )
                            # An explicit offset or zone in the evidence takes precedence.
                            clock = r"[ T][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?"
                            suffix = r"(?:[Zz]|\s*[+-][0-9]{2}(?::?[0-9]{2})?|\s+[A-Za-z][A-Za-z0-9_+/-]*)\s*$"
                            no_zone = f"NOT regexp_matches(coalesce({time},''), '{clock}{suffix}')"
                            zone = source["timezone"].replace("'", "''")
                            instant = (
                                f"CASE WHEN {no_zone} THEN timezone('{zone}', try_cast({time} AS TIMESTAMP)) "
                                f"ELSE try_cast({time} AS TIMESTAMPTZ) END"
                                if zone != "UTC"
                                else None
                            )
                            key = timestamp_key(time, instant)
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
                            naive = f"({key}) IS NOT NULL AND {no_zone}"
                            where, args = case.where(document.view if respect_filters else View())
                            query = (
                                f"SELECT {number} AS source, __row_id AS row_id, ({key}) AS time_ns, {time} AS source_time, "
                                f"{summary} AS summary, (SELECT note FROM bookmarks b WHERE b.row_id=events.__row_id AND b.column_id=-1) AS note, "
                                "EXISTS(SELECT 1 FROM bookmarks b WHERE b.row_id=events.__row_id) AS bookmarked, "
                                f"{naive} AS naive, {text} AS text, "
                                + ",".join(
                                    f"{value} AS {name}"
                                    for value, name in zip(
                                        arrays, ("users", "ips", "paths", "hashes")
                                    )
                                )
                                + " FROM events"
                                + where
                            )
                            from fireblade.core.coverage import analysis_fingerprint

                            source["analysis_fingerprint"] = analysis_fingerprint(
                                case, reader.check
                            )
                            # The analysis connection can write only inside its
                            # own spill space; do not grant access to the host's
                            # timeline directory just to transfer query results.
                            spill = Path(str(case.path) + ".tmp")
                            spill.mkdir(exist_ok=True)
                            transfer = tempfile.TemporaryDirectory(dir=spill, prefix=".timeline-")
                            bridge = Path(transfer.name) / "bridge.csv"
                            try:
                                location = str(bridge).replace("'", "''")
                                case.db.execute(
                                    f"COPY ({query}) TO '{location}' (FORMAT CSV, HEADER)", args
                                )
                                reader.check()
                                stage = "indexing"
                                headers = [
                                    "source",
                                    "row_id",
                                    "time_ns",
                                    "source_time",
                                    "summary",
                                    "note",
                                    "bookmarked",
                                    "naive",
                                    "text",
                                    "users",
                                    "ips",
                                    "paths",
                                    "hashes",
                                ]
                                chunks = csv_chunks(
                                    bridge,
                                    headers,
                                    ",",
                                    self.root,
                                    min(16 * 1024**2, self.memory_mb * 1024**2 // 16),
                                    reader.check,
                                )
                                written = 0
                                try:
                                    for chunk, records in chunks:
                                        reader.check()
                                        buffer = max(16384, chunk.stat().st_size + 1)
                                        self.db.execute(
                                            "INSERT INTO events SELECT source::INTEGER,row_id::BIGINT,time_ns::HUGEINT,source_time,summary,note,"
                                            "bookmarked::BOOLEAN,naive::BOOLEAN,text,users,ips,paths,hashes "
                                            "FROM read_csv(?,header=true,all_varchar=true,parallel=false,delim=',',"
                                            f"max_line_size={buffer},buffer_size={buffer})",
                                            [str(chunk)],
                                        )
                                        written += records
                                        progress(
                                            f"Chronologie · analyse {number + 1}/{len(reader.documents)} · {written:,} événements indexés"
                                        )
                                finally:
                                    chunks.close()
                            finally:
                                bridge.unlink(missing_ok=True)
                                transfer.cleanup()
                        stats = self.db.execute(
                            "SELECT count(*),count(time_ns),count(*) FILTER(WHERE naive),count(*) FILTER(WHERE time_ns IS NULL AND (source_time IS NULL OR trim(source_time)='')),count(*) FILTER(WHERE time_ns IS NULL AND source_time IS NOT NULL AND trim(source_time)<>'') FROM events WHERE source=?",
                            [number],
                        ).fetchone()
                        source.update(
                            rows=stats[0],
                            dated=stats[1],
                            undated=stats[0] - stats[1],
                            naive=stats[2],
                            empty_dates=stats[3],
                            invalid_dates=stats[4],
                        )
                        if stats[4]:
                            source["invalid_examples"] = [
                                dict(row_id=r[0], value=r[1])
                                for r in self.db.execute(
                                    "SELECT row_id,left(source_time,200) FROM events WHERE source=? AND time_ns IS NULL AND source_time IS NOT NULL AND trim(source_time)<>'' ORDER BY row_id LIMIT 5",
                                    [number],
                                ).fetchall()
                            ]
                    except OperationCancelled:
                        raise
                    except Exception as exc:
                        # DuckDB errors in our transaction abort it; source errors do not.
                        if stage == "indexing":
                            raise
                        source["error"] = str(exc)
                    sources.append(source)
                reader.check()
                self.db.execute("COMMIT")
                self.sources = sources
                return sources
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            finally:
                self.reader = None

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
            clauses.append(f"{TIMELINE_GROUPS[field]} IS NOT DISTINCT FROM ?")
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
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), args

    def extent(self, **filters):
        where, args = self.where(**filters)
        with self.lock:
            return self.db.execute(
                "SELECT min(time_ns),max(time_ns),count(*),count(time_ns) FROM events" + where, args
            ).fetchone()

    def page(self, offset=0, **filters):
        where, args = self.where(**filters)
        with self.lock:
            count = self.db.execute("SELECT count(*) FROM events" + where, args).fetchone()[0]
            rows = self.db.execute(
                "SELECT source,row_id,time_ns,source_time,summary,note,bookmarked,naive FROM events"
                + where
                + " ORDER BY time_ns ASC NULLS LAST,source,row_id LIMIT ? OFFSET ?",
                args + [self.PAGE_SIZE, max(0, int(offset))],
            ).fetchall()
            return dict(count=count, rows=rows)

    def grouped(self, field, offset=0, **filters):
        value = TIMELINE_GROUPS[field]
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
        bins = max(1, min(512, int(bins), int(end) - int(start) + 1))
        width = max(1, (int(end) - int(start) + 1 + bins - 1) // bins)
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

    def export_csv(self, target, *, receipt=False, header_labels=None, **filters):
        from fireblade.core.case_package import check_cancelled
        from fireblade.core.paths import protected_destination

        target = Path(target).resolve()
        if protected_destination(
            target, [s[key] for s in self.sources for key in ("path", "original")]
        ):
            raise ValueError("L’export ne peut pas remplacer une analyse ou sa source")
        where, args = self.where(**filters)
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
                if header_labels:
                    headers = [header_labels.get(name, name) for name in headers]
                writer.writerow(headers)
                expected = self.db.execute("SELECT count(*) FROM events" + where, args).fetchone()[
                    0
                ]
                cursor = self.db.execute(
                    "SELECT source,row_id,time_ns,source_time,summary,note,bookmarked,naive FROM events"
                    + where
                    + " ORDER BY time_ns ASC NULLS LAST,source,row_id",
                    args,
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
