"""Read small pages of case-owned source records for the investigation checklist."""

import base64
import hashlib
import hmac
import json
import secrets
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

import duckdb
from fastapi import HTTPException, Query

from fireblade.core.analysis_storage import connect_analysis
from fireblade.core.investigation_areas import (
    AREAS,
    FIELDS,
    PARSERS,
    WINDOWS_EVENTS,
    classify,
    normalized,
)
from fireblade.core.sessions import MAX_SESSION_BYTES
from fireblade.core.sparse_union import column_sql, sparse

PAGE_ROWS = 65_536
BATCH_ROWS = 32
PAGE_SOURCES = 8
PAGE_MATCHES = 30
MAX_CELL = 1024
MAX_CLASSIFICATION_CELL = 65536
# Same leading/trailing whitespace as Python's str.strip(), which prepares a
# row for classify(). SQL trim() by default only strips ASCII spaces.
STRIP_CHARS = (
    "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    + "".join(chr(i) for i in range(0x2000, 0x200B))
    + "\u2028\u2029\u202f\u205f\u3000"
)


def _json(path, digest=None, *, fingerprint=False):
    with path.open("rb") as stream:
        data = stream.read(MAX_SESSION_BYTES + 1)
    if len(data) > MAX_SESSION_BYTES or (digest and hashlib.sha256(data).hexdigest() != digest):
        raise ValueError("The source manifest cannot be verified.")
    payload = json.loads(data)
    return (payload, hashlib.sha256(data).hexdigest()) if fingerprint else payload


def _spelling(folder, value, aliases, external=()):
    if not isinstance(value, str) or not value or "\0" in value:
        return None
    path = Path(value.replace("\\", "/"))
    if not path.is_relative_to(folder) and value in aliases:
        path = Path(aliases[value])
    if not path.is_absolute():
        path = folder / path
    for root in (folder, *external):
        if path.is_relative_to(root) and ".." not in path.relative_to(root).parts:
            return path
    return None


def _local(folder, value, aliases=None, external=()):
    path = _spelling(folder, value, aliases or {}, external)
    if path is None or path.resolve() != path or not path.is_file():
        return None
    return path


def _case(library, identifier):
    folder = library.library.folder(identifier)
    if _local(folder, "case.json") is None:
        raise FileNotFoundError
    return folder, library.library.read(identifier)


@dataclass
class Source:
    document: dict
    index: int
    closed: bool
    raw: Path
    first: int
    count: int
    digest: str


def _record_name(folder, path, attached):
    if path.is_relative_to(folder):
        return path.relative_to(folder).as_posix()
    for label, root in attached.items():
        if path.is_relative_to(root):
            # A URI distinguishes external sources from case-relative file names.
            return f"destination://{label}/{path.relative_to(root).as_posix()}"
    raise ValueError("The source is outside the case's registered import storage.")


def _state(library, identifier):
    folder, case = _case(library, identifier)
    sources = {}
    notes = []
    if not case.get("session"):
        return folder, sources, {}, (), "empty", notes
    session = _local(folder, case["session"])
    if session is None:
        raise ValueError("The case session is unavailable.")
    layout, content_digest = _json(session, fingerprint=True)
    if layout.get("format") != "fireblade-session" or layout.get("version") != 1:
        raise ValueError("Invalid case session.")
    aliases_path = _local(folder, "package-provenance.json")
    aliases = _json(aliases_path).get("relocation", {}) if aliases_path else {}
    attached = library.import_storage.attached(folder)
    external = tuple(attached.values())
    sparse_bytes = 0
    for group in ("documents", "closed"):
        for index, doc in enumerate(layout.get(group, [])):
            try:
                info = doc["source"]
                grid = _spelling(folder, doc["path"], aliases, external)
                if grid is None:
                    raise ValueError
                refs = info.get("row_sources")
                if sparse(info):
                    named = Path(str(info["path"]).replace("\\", "/"))
                    manifest = _local(folder, info["path"], aliases, external) or _local(
                        folder,
                        str(grid.parent.parent / "results" / named.parent.name / named.name),
                        external=external,
                    )
                    if manifest is None:
                        raise ValueError
                    sparse_bytes += manifest.stat().st_size
                    if sparse_bytes > MAX_SESSION_BYTES:
                        raise HTTPException(
                            422,
                            "The combined source manifests exceed the supported case metadata size. Open a file or artifact-family layout to review these records.",
                        )
                    refs = _json(manifest, info["sha256"])["sources"]
                if refs is None:
                    refs = [{"path": doc["path"], "first_row": 1, "rows": info["rows"]}]
                first = 1
                registered = []
                for ref in refs:
                    raw = _spelling(folder, ref["path"], aliases, external)
                    count = ref["rows"]
                    if (
                        raw is None
                        or type(count) is not int
                        or count < 0
                        or ref["first_row"] != first
                        or count > 2**63 - 1 - first
                    ):
                        raise ValueError
                    registered.append(
                        Source(
                            doc,
                            index,
                            group == "closed",
                            raw,
                            first,
                            count,
                            ref.get("source_sha256", ""),
                        )
                    )
                    first += count
                if first - 1 != info["rows"]:
                    raise ValueError
                for link in registered:
                    sources.setdefault(_record_name(folder, link.raw, attached), link)
            except (OSError, ValueError, TypeError, KeyError):
                notes.append(
                    "A case grid has missing or unverified source references. Its items were omitted."
                )
    version = f"{session.name}:{content_digest}:{sorted(attached)}"
    return folder, sources, aliases, external, version, notes


def _signature(secret, *parts):
    message = json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode()
    return hmac.digest(secret, message, "sha256").hex()


def _stamp(path):
    if path.resolve() != path:
        raise ValueError("The registered source path changed.")
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _cursor(secret, identifier, area, version, position):
    body = ",".join(map(str, position))
    signature = _signature(secret, identifier, area, version, body)
    return base64.urlsafe_b64encode(f"{body}.{signature}".encode()).decode().rstrip("=")


def _position(secret, identifier, area, version, cursor):
    if not cursor:
        return 0, 0, 1
    try:
        decoded = base64.b64decode(
            cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
        ).decode("ascii")
        body, signature = decoded.split(".")
        parts = tuple(int(i) for i in body.split(","))
        if (
            len(parts) != 3
            or min(parts) < 0
            or parts[2] < 1
            or not hmac.compare_digest(
                signature, _signature(secret, identifier, area, version, body)
            )
        ):
            raise ValueError
        return parts
    except (ValueError, UnicodeError):
        raise HTTPException(
            409, "This evidence page is no longer current. Refresh the investigation area."
        ) from None


@contextmanager
def _source_db(library, identifier, path):
    # Inspect only physical source columns. Opening a Case would restore optional analyst plugins.
    before = _stamp(path)
    try:
        connection = connect_analysis(path, read_only=True)
    except duckdb.ConnectionException:
        # DuckDB requires the same access mode for concurrent connections to an open file.
        with library._lock:
            opened = next(
                (
                    case
                    for (owner, _), case in library._open.items()
                    if owner == identifier and case.path == path
                ),
                None,
            )
            if opened is None or opened.review_source_identity != before[:2]:
                raise
            connection = opened.db.cursor()
    with closing(connection) as db:
        db.execute("BEGIN TRANSACTION READ ONLY")
        metadata = dict(
            db.execute(
                "SELECT key,value FROM main.metadata WHERE key IN ('source','derived')"
            ).fetchall()
        )
        info = json.loads(metadata["source"])
        table = (
            "main.__fireblade_source_events"
            if json.loads(metadata.get("derived", "[]"))
            else "main.events"
        )
        yield db, info, table, before
        if _stamp(path) != before:
            raise ValueError("The source changed while it was being read.")


def _label(info):
    original = info.get("label") or info.get("path") or "Source record"
    return Path(str(original).replace("\\", "/")).name[:240]


def _rows(
    db,
    info,
    table,
    positions,
    start,
    stop,
    where="TRUE",
    params=(),
    limit=1,
    *,
    cell_limit=MAX_CELL,
):
    columns = [f"left({column_sql(info, i)}, {cell_limit})" for i in positions]
    return db.execute(
        f"SELECT {', '.join(['__row_id', *columns])} FROM {table} WHERE __row_id BETWEEN ? AND ? AND ({where}) ORDER BY __row_id LIMIT ?",
        [start, stop, *params, limit],
    ).fetchall()


def _fields(info):
    fields = {}
    for i, header in enumerate(info["headers"]):
        key = normalized(header)
        if key in FIELDS:
            fields.setdefault(key, i)
    return fields


def _predicate(area, info, fields):
    clauses = []
    args = []

    def col(*keys):
        # A present schema column can be blank for one source record. Match
        # the authoritative classifier's first nonempty value on each row.
        columns = [
            f"nullif(trim({column_sql(info, fields[key])}, '{STRIP_CHARS}'), '')"
            for key in keys
            if key in fields
        ]
        if len(columns) > 1:
            return "coalesce(" + ", ".join(columns) + ")"
        return columns[0] if columns else None

    tactics = col("mitretactics", "mitretacticsshort")
    if (
        tactics
        and {"ruletitle", "level"} <= fields.keys()
        and {"ruleid", "eventid", "recordid", "eventrecordid"} & fields.keys()
    ):
        # Keep the predicate a superset. Python classifies complete tactic
        # tokens instead of interpreting a clipped display field in SQL.
        clauses.append(f"{tactics} IS NOT NULL")
    eid = col("eventid")
    channel = col("channel")
    provider = col("provider", "providername")
    if eid and (channel or provider):
        ch = f"coalesce(lower(trim({channel})), '')" if channel else "''"
        prov = f"coalesce(lower(trim({provider})), '')" if provider else "''"
        for channels, providers, one_identifier, identifiers in WINDOWS_EVENTS:
            if area not in identifiers:
                continue
            if not one_identifier and not (channel and provider):
                continue
            identity = []
            if channel:
                identity.append(
                    f"({ch} IN (SELECT unnest(?::VARCHAR[])) AND {prov} IN (SELECT unnest(?::VARCHAR[])))"
                )
                args.extend(
                    (list(channels), [*providers, ""] if one_identifier else list(providers))
                )
            if provider and one_identifier:
                identity.append(f"({ch} = '' AND {prov} IN (SELECT unnest(?::VARCHAR[])))")
                args.append(list(providers))
            expressions = [
                "(" + " OR ".join(identity) + ")",
                f"trim({eid}) IN (SELECT unnest(?::VARCHAR[]))",
            ]
            args.append(list(identifiers[area]))
            if area in ("initial-access", "lateral-movement"):
                logon = col("logontype") or "''"
                expressions.append(f"trim({logon}) IN ('3','10')")
            if area == "persistence" and "microsoft-windows-sysmon" in providers:
                target = col("keypath", "targetobject") or "''"
                expressions.append(f"regexp_matches(lower(replace({target}, chr(47), chr(92))), ?)")
                args.append(r"\\currentversion\\run(?:once)?(?:\\|$)")
            clauses.append("(" + " AND ".join(expressions) + ")")
    parser = normalized(info.get("parser", ""))
    if parser in PARSERS.get(area, ()):
        if parser in ("linuxlogs", "catscale", "recmd"):
            column = col(
                *{
                    "linuxlogs": ("format",),
                    "catscale": ("type",),
                    "recmd": ("keypath", "targetobject"),
                }[parser]
            )
            if column:
                clauses.append(column + " IS NOT NULL")
        else:
            return "TRUE", []
    return " OR ".join(clauses), args


def _matches_info(info, expected):
    if info == expected:
        return True
    if info.get("format") in ("xlsx", "xlsm", "xls") and "label" not in info:
        return info == {k: v for k, v in expected.items() if k != "label"}
    return False


@contextmanager
def _verified(library, identifier, folder, source, aliases, external):
    grid = _local(folder, source.document["path"], aliases, external)
    if grid is None:
        raise ValueError("The registered grid is unavailable.")
    if grid != source.raw:
        with _source_db(library, identifier, grid) as (_, grid_info, _, _):
            if not _matches_info(grid_info, source.document["source"]):
                raise ValueError("The grid changed since it was registered.")
    with _source_db(library, identifier, source.raw) as opened:
        info = opened[1]
        if (
            info["rows"] != source.count
            or source.digest
            and info.get("sha256") != source.digest
            or (grid == source.raw and not _matches_info(info, source.document["source"]))
        ):
            raise ValueError("The original source changed since it was registered.")
        yield opened


def _scan(library, identifier, secret, area, cursor):
    if area is None:
        _case(library, identifier)
        if cursor:
            raise ValueError("Choose an area before requesting another page.")
        return {"areas": list(AREAS.values())}
    if area not in AREAS:
        raise HTTPException(404, "Unknown investigation area.")
    folder, registry, aliases, external, version, notes = _state(library, identifier)
    sources = list(registry.items())
    index, _, line = _position(secret, identifier, area, version, cursor)
    items = {"findings": [], "candidates": []}
    total = 0
    opened = 0
    budget = PAGE_ROWS
    while index < len(sources) and opened < PAGE_SOURCES and total < PAGE_MATCHES and budget > 0:
        record, source = sources[index]
        stop = source.count
        try:
            # Skip incompatible plain grids using only their already-registered physical schema.
            expected = source.document["source"]
            raw_grid = _spelling(folder, source.document["path"], aliases, external) == source.raw
            if raw_grid and not _predicate(area, expected, _fields(expected))[0]:
                index += 1
                line = 1
                continue
            opened += 1
            page = []
            with _verified(library, identifier, folder, source, aliases, external) as (
                db,
                info,
                table,
                stamp,
            ):
                fields = _fields(info)
                where, params = _predicate(area, info, fields)
                if where and line <= source.count:
                    stop = min(source.count, line + budget - 1)
                    rows = _rows(
                        db,
                        info,
                        table,
                        fields.values(),
                        line,
                        stop,
                        where,
                        params,
                        BATCH_ROWS,
                        cell_limit=MAX_CLASSIFICATION_CELL + 1,
                    )
                    if len(rows) == BATCH_ROWS:
                        stop = rows[-1][0]
                    for row in rows:
                        original = int(row[0])
                        if any(
                            isinstance(v, str) and len(v) > MAX_CLASSIFICATION_CELL for v in row[1:]
                        ):
                            notes.append(
                                "Some records exceeded the 65,536-character classification limit and were not classified. Inspect the original source rows."
                            )
                            continue
                        values = {
                            k: str(v).strip()
                            for k, v in zip(fields, row[1:], strict=True)
                            if v is not None
                        }
                        match = classify(area, values, str(info.get("parser") or ""))
                        if match:
                            kind, title, reason = match
                            if len(title) > MAX_CELL or len(reason) > MAX_CELL:
                                notes.append(
                                    "Some evidence previews were shortened. Open their source rows for complete values."
                                )
                            page.append(
                                (
                                    kind,
                                    dict(
                                        title=title[:MAX_CELL],
                                        reason=reason[:MAX_CELL],
                                        source=_label(info),
                                        record=record,
                                        line=original,
                                        analysis=None if source.closed else source.index,
                                        row_id=source.first + original - 1,
                                        proof=_signature(
                                            secret, identifier, record, original, stamp
                                        ),
                                    ),
                                )
                            )
                            if total + len(page) >= PAGE_MATCHES:
                                stop = original
                                break
                    budget -= stop - line + 1
            for kind, item in page:
                items[kind].append(item)
            total += len(page)
        except (OSError, ValueError, KeyError, TypeError, duckdb.Error):
            notes.append(
                "A registered source is missing, changed or unreadable. Its records were omitted."
            )
            stop = source.count
        line = stop + 1
        if line > source.count:
            index += 1
            line = 1
    more = (
        _cursor(secret, identifier, area, version, (index, 0, line))
        if index < len(sources)
        else None
    )
    if more:
        notes.append("More case records are available. Continue to review the next page.")
    elif not total:
        notes.append(
            "No matching records on this page. Only available sources with supported structured fields are included."
        )
    return dict(area=AREAS[area], **items, next_cursor=more, notes=list(dict.fromkeys(notes)))


def _proof(library, identifier, secret, body):
    record = body.get("record")
    line = body.get("line")
    token = body.get("proof")
    if (
        not isinstance(record, str)
        or len(record) > 8192
        or Path(record).is_absolute()
        or ".." in Path(record).parts
        or type(line) is not int
        or not 1 <= line < 2**63
        or not isinstance(token, str)
        or len(token) != 64
    ):
        raise ValueError("Choose a source row from the checklist.")
    folder, registry, aliases, external, _, _ = _state(library, identifier)
    source = registry.get(record)
    if not source or line > source.count:
        raise HTTPException(
            409, "This source is no longer registered in the case. Refresh the investigation area."
        )
    try:
        with _verified(library, identifier, folder, source, aliases, external) as (
            db,
            info,
            table,
            stamp,
        ):
            if not hmac.compare_digest(token, _signature(secret, identifier, record, line, stamp)):
                raise ValueError
            headers = info["headers"][:128]
            rows = _rows(db, info, table, range(len(headers)), line, line)
            if not rows:
                raise ValueError
            result = dict(
                analysis=None if source.closed else source.index,
                closed_index=source.index if source.closed else None,
                row_id=source.first + line - 1,
                label=_label(info),
                columns=headers,
                values=list(rows[0][1:]),
                recorded_path=source.document["path"],
                reference=dict(record=record, line=line),
                provenance={"file": _label(info), "reader": info.get("parser", "")},
                truncated=len(headers) < len(info["headers"])
                or any(isinstance(v, str) and len(v) >= MAX_CELL for v in rows[0][1:]),
            )
        return result
    except (OSError, ValueError, KeyError, TypeError, duckdb.Error):
        raise HTTPException(
            409, "This source record changed or is unavailable. Refresh the investigation area."
        ) from None


def register(app, library):
    secret = secrets.token_bytes(32)
    base = "/api/cases/{identifier}/checklist-evidence"

    def read(operation, *args):
        try:
            return operation(library, *args)
        except FileNotFoundError as exc:
            raise HTTPException(404, "Case or source not found.") from exc
        except (OSError, ValueError, KeyError, TypeError, duckdb.Error) as exc:
            raise HTTPException(
                400, "The case evidence request or source metadata is invalid."
            ) from exc

    @app.get(base)
    def evidence(
        identifier: str,
        area: str | None = Query(default=None, max_length=64),
        cursor: str | None = Query(default=None, max_length=256),
    ):
        return read(_scan, identifier, secret, area, cursor)

    @app.post(base + "/source")
    def source(identifier: str, payload: dict):
        return read(_proof, identifier, secret, payload)
