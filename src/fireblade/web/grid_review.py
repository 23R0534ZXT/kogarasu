"""Evidence provenance and row review metadata shared by the Host grids."""

import json
import re
from bisect import bisect_right
from collections import OrderedDict, defaultdict
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import duckdb

from fireblade.core import case_workspace as ws
from fireblade.core.models import View
from fireblade.core.sessions import MAX_SESSION_BYTES

MAX_MANIFEST = MAX_SESSION_BYTES


def scoped_result(case, query, args, load):
    """Keep a tiny per-handle cache of exact counts / empty columns for grid windows.

    Raw events are immutable inside the Host. Derived expressions may involve
    functions whose values change, so never memoize a query on a derived view.
    Bookmarks and tag group tables have their own revisions.
    """
    if case.derived or len(query) > 32768:
        return load()
    try:
        arguments = json.dumps(args, ensure_ascii=True, sort_keys=True)
    except (TypeError, ValueError):
        return load()
    if len(arguments) > 32768:
        return load()
    key = (
        query,
        arguments,
        case._bookmark_revision,
        getattr(case, "_tag_group_revision", None),
    )
    if not hasattr(case, "_review_scope_cache"):
        case._review_scope_cache = OrderedDict()
    cache = case._review_scope_cache
    if key in cache:
        cache.move_to_end(key)
        return cache[key]
    result = load()
    cache[key] = result
    if len(cache) > 12:
        cache.popitem(last=False)
    return result


def leaf_page(case, view, depth, offset, limit, total, projection=None):
    """Read an evidence window without sorting millions of natural-order row IDs.

    The importer assigns contiguous row IDs starting at one, and every merged
    layout follows the same invariant. Fall back to the ordinary pager if the
    returned IDs or exact count do not agree with that recorded layout. Narrow
    projections need not fetch/expand every logical column of a very wide table.
    """
    from fireblade.core.sparse_union import expand_record, fields_from_record, record_columns

    limit = min(limit, case.settings.page_size)
    where, args = case.where(view, depth)
    order = case.order(view)
    plain = not where and order == " ORDER BY __row_id" and total == case.info.get("rows")

    def ordinary():
        rows = case.page(view, path=depth, offset=offset, limit=limit)
        return rows if projection is None else [tuple(row[i] for i in projection) for row in rows]

    # The core keeps a reusable order for deep sorted/filtered pages. Preserve
    # that behavior rather than re-sorting the same large scope horizontally.
    if not plain and (projection is None or offset >= case.settings.max_loaded_rows):
        return ordinary()
    physical = (case.sparse and not case.info.get("columnar_fields")) or projection is None
    if not physical and len(projection) > 512:
        return ordinary()
    columns = (
        record_columns(case)
        if physical
        else ",".join("__row_id" if i == 0 else case.column(i - 1) for i in projection)
    )
    try:
        with case.operation():
            if plain:
                stop = min(total, offset + limit)
                if offset >= stop:
                    return []
                rows = case.db.execute(
                    f"SELECT {columns} FROM events WHERE __row_id>? AND __row_id<=? ORDER BY __row_id",
                    [offset, stop],
                ).fetchall()
                if len(rows) != stop - offset or any(
                    row[0] != offset + i for i, row in enumerate(rows, 1)
                ):
                    return ordinary()
            else:
                rows = case.db.execute(
                    f"SELECT {columns} FROM events{where}{order} LIMIT ? OFFSET ?",
                    args + [limit, offset],
                ).fetchall()
    except duckdb.OutOfMemoryException:
        return ordinary()
    if case.sparse and physical:
        if projection is None:
            return [expand_record(case, row) for row in rows]
        projected = []
        for row in rows:
            fields = dict(fields_from_record(case, row))
            projected.append(tuple(row[0] if i == 0 else fields.get(i - 1) for i in projection))
        return projected
    return rows


LNK_CLOCKS = {
    "sourcecreated": "Creation time of the shortcut file read by the parser.",
    "sourcemodified": "Last modification of the shortcut file read by the parser.",
    "sourceaccessed": "Last access recorded for the shortcut file read by the parser.",
    "targetcreated": "Target creation time recorded inside the shortcut.",
    "targetmodified": "Target modification time recorded inside the shortcut.",
    "targetaccessed": "Target access time recorded inside the shortcut.",
    "trackercreatedon": "Tracker identifier timestamp from the shortcut's tracking block.",
}
RECMD_BATCH_OUTPUT = re.compile(r"(?:\d{14}_)?RECmd_Batch_(.+)_Output\.csv", re.I)


def _recmd_fields(columns):
    if {"category", "description", "hivepath", "keypath"} <= columns.keys():
        fields = {
            "category": "category",
            "rule": "description",
            "hive": "hivepath",
            "key": "keypath",
            "value": "valuename",
        }
    elif {"batchkeypath", "batchvaluename"} <= columns.keys():
        fields = {"hive": "hivepath", "key": "batchkeypath", "value": "batchvaluename"}
    else:
        return {}
    return {role: columns[name] for role, name in fields.items() if name in columns}


def recmd_columns(headers):
    """The raw column indexes in a RECmd batch or plugin export."""
    columns = {}
    for index, name in enumerate(headers):
        columns.setdefault(re.sub(r"[^a-z0-9]", "", name.casefold()), index)
    return _recmd_fields(columns)


def recmd_batch_name(*paths):
    for path in paths:
        name = str(path or "").replace("\\", "/").rsplit("/", 1)[-1]
        if match := RECMD_BATCH_OUTPUT.fullmatch(name):
            return match[1] + ".reb"
    return None


def date_help(headers):
    normalized = [re.sub(r"[^a-z0-9]", "", name.casefold()) for name in headers]
    if not {"sourcecreated", "targetcreated"}.issubset(normalized):
        return {}
    return {name: LNK_CLOCKS[key] for name, key in zip(headers, normalized) if key in LNK_CLOCKS}


def organized(case):
    return (
        case.sparse
        or case.info.get("parser") == "organized"
        or "/results/organisation-" in str(case.info.get("path", "")).replace("\\", "/")
    )


def provenance(case, values):
    info = case.info
    lookup = dict(zip(case.headers, values))
    is_organized = organized(case)
    row_file = values[1] if is_organized and len(values) > 1 else None
    reader = (values[2] if is_organized and len(values) > 2 else None) or info.get("parser")
    by_name = {re.sub(r"[^a-z0-9]", "", key.casefold()): value for key, value in lookup.items()}
    evidence_file = next(
        (
            by_name[key]
            for key in ("hivepath", "sourcefile", "sourcefilename", "firebladeevtxsource")
            if by_name.get(key)
        ),
        None,
    )
    source = row_file or info.get("path") or ""
    batch = recmd_batch_name(info.get("working_path"), source)
    fields = _recmd_fields(by_name)
    recmd_row = (
        reader == "RECmd"
        or bool(batch)
        or (
            bool(fields)
            and reader in (None, "native")
            and (not is_organized or bool(fields.get("hive") and fields.get("key")))
        )
    )
    recmd = {
        field: fields[field]
        for field in ("category", "rule", "hive")
        if recmd_row and fields.get(field)
    }
    return {
        "file": source,
        "recorded_file": evidence_file
        if evidence_file not in (source, recmd.get("hive"))
        else None,
        "reader": "RECmd" if recmd_row else reader,
        "batch": batch or ("Kroll_Batch.reb" if reader == "RECmd" else None),
        "recmd": recmd,
        "working_file": info.get("working_path") if not is_organized else None,
    }


@lru_cache(maxsize=2)
def _verified_sparse_ranges(manifest, signature, expected_sha, expected_rows, budget):
    from fireblade.core.sparse_union import FORMAT

    try:
        with manifest.open("rb") as stream:
            content = stream.read(budget + 1)
    except OSError as exc:
        raise ValueError("The combined record references are unavailable.") from exc
    if len(content) > budget:
        raise ValueError("The combined record references exceed their memory budget.")
    if sha256(content).hexdigest() != expected_sha:
        raise ValueError("The combined record references have changed since import.")
    payload = json.loads(content)
    if (
        not isinstance(payload, dict)
        or payload.get("format") != FORMAT
        or payload.get("rows") != expected_rows
        or not isinstance(payload.get("sources"), list)
    ):
        raise ValueError("Invalid combined record references.")
    references = payload["sources"]
    first = 1
    starts = []
    for reference in references:
        if (
            not isinstance(reference, dict)
            or not isinstance(reference.get("path"), str)
            or not reference["path"]
            or type(reference.get("first_row")) is not int
            or reference["first_row"] != first
            or type(reference.get("rows")) is not int
            or reference["rows"] < 0
        ):
            raise ValueError("Invalid combined record references.")
        starts.append(first)
        first += reference["rows"]
    if first - 1 != expected_rows:
        raise ValueError("Combined record references do not cover the recorded rows.")
    # Do not cache a file that was replaced during the bounded read.
    if _file_signature(manifest) != signature:
        raise ValueError("The combined record references have changed since import.")
    return references, starts


def _file_signature(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _range_index(case):
    info = case.info
    if case.sparse:
        manifest = Path(str(info.get("path", "")).replace("\\", "/"))
        if not manifest.is_file():
            manifest = case.path.parent.parent / "results" / manifest.parent.name / manifest.name
        try:
            signature = _file_signature(manifest)
        except OSError as exc:
            raise ValueError("The combined record references are unavailable.") from exc
        return _verified_sparse_ranges(
            manifest, signature, info.get("sha256"), info.get("rows"), MAX_MANIFEST
        )
    references = info.get("row_sources")
    if not references:
        return [{"path": str(case.path), "first_row": 1, "rows": info.get("rows", 0)}], [1]
    cached = getattr(case, "_review_range_index", None)
    if cached is not None and cached[0] is references:
        return cached
    cached = references, [item["first_row"] for item in references]
    case._review_range_index = cached
    return cached


def source_ranges(case):
    """The verified ranges of original records that make up an analysis."""
    return _range_index(case)[0]


def record_path(library, folder, case, recorded, aliases=None):
    path = Path(recorded.replace("\\", "/"))
    if not path.is_relative_to(folder):
        member = (aliases or {}).get(recorded) or (aliases or {}).get(path.as_posix())
        moved = (folder / member).resolve() if member else None
        if moved and moved.is_relative_to(folder) and moved.is_file():
            path = moved
        elif not path.is_absolute() and (folder / path).is_file():
            path = (folder / path).resolve()
        elif path.is_absolute() and path.is_file():
            path = path.resolve()
        else:
            repaired = library._resolve_analysis(case.path.parent, str(path))
            if repaired and Path(repaired).is_relative_to(folder):
                path = Path(repaired)
    # A Desktop case may register files outside its own folder. Their basename
    # is not an identity: unrelated evidence files often share the same name.
    return path.relative_to(folder).as_posix() if path.is_relative_to(folder) else path.as_posix()


def portable_aliases(folder):
    manifest = folder / "package-provenance.json"
    if not manifest.is_file():
        return {}
    return json.loads(manifest.read_text(encoding="utf-8")).get("relocation", {})


def record_keys(library, folder, case, row_ids):
    """Map grid positions to original analysis paths and row numbers."""
    references, starts = _range_index(case)
    paths = {}
    aliases = portable_aliases(folder)
    result = {}
    for row in row_ids:
        position = bisect_right(starts, row) - 1
        if position < 0 or row >= starts[position] + references[position]["rows"]:
            continue
        recorded = references[position]["path"]
        if recorded not in paths:
            paths[recorded] = record_path(library, folder, case, recorded, aliases)
        result[row] = paths[recorded], row - starts[position] + 1
    return result


def locate_event(case, view, path, column, value, *, expanded=False):
    """Resolve an exact identifier and its position in the grid's current ordering."""
    from fireblade.core.outline import build_outline
    from fireblade.core.summaries import group_expression

    if (
        (column is not None and not 0 <= column < len(case.headers))
        or not value
        or len(value) > 1024
    ):
        raise ValueError("Choose an identifier column and enter its exact value.")
    where, args = case.where(view, () if expanded else path)
    grouping = [group_expression(case, view, field) for field in view.groups]
    columns = ", ".join(["__row_id", *grouping])
    predicate = "__row_id = ?" if column is None else f"CAST({case.column(column)} AS VARCHAR) = ?"
    with case.operation():
        matches = case.db.execute(
            f"SELECT {columns} FROM events{where}"
            + (" AND " if where else " WHERE ")
            + predicate
            + " LIMIT 2",
            [*args, value],
        ).fetchall()
        if not matches:
            raise ValueError("No matching event in the current view.")
        if len(matches) > 1:
            raise ValueError(
                "Several events match. Narrow the filters or choose a unique identifier."
            )
        row, *branch = matches[0]
        if expanded:
            build_outline(case, view)
            position = case.db.execute(
                'SELECT position FROM "__fireblade_outline" WHERE row_id = ?', [row]
            ).fetchone()[0]
            return position, row, ()
        where, args = case.where(view, branch)
        position = case.db.execute(
            f"SELECT position FROM (SELECT __row_id, row_number() OVER ({case.order(view)}) "
            f"AS position FROM events{where}) WHERE __row_id = ?",
            [*args, row],
        ).fetchone()[0]
    return position, row, tuple(branch)


def row_bookmarks_relation(case, closed):
    """Closed grids are read without migrating old row-only bookmark tables."""
    if closed:
        columns = {
            row[0]
            for row in case.db.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name='bookmarks'"
            ).fetchall()
        }
        if not columns:
            return "(SELECT NULL::BIGINT AS row_id, NULL::VARCHAR AS note WHERE FALSE)"
        if "column_id" not in columns:
            return "bookmarks"
    return f"(SELECT row_id,note FROM bookmarks WHERE column_id={case.ROW_NOTE})"


def _read_grid_tags(folder):
    from fireblade.web.row_tags import row_labels
    from fireblade.web.tracking import restore_observation_rows

    data = ws.load(folder)
    restore_observation_rows(folder, data)
    return data.get("row_marks", {}), row_labels(data)


@lru_cache(maxsize=4)
def _cached_grid_tags(folder, signature):
    return _read_grid_tags(folder)


def grid_tags(folder):
    """Reuse validated row labels across pages and tag groups until the workspace changes."""
    path = ws.path_of(folder)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None, {}, {}
    if (folder / "package-provenance.json").is_file():
        # Legacy portable observations also depend on which original evidence files exist.
        return object(), *_read_grid_tags(folder)
    signature = (path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return signature, *_cached_grid_tags(folder, signature)


def marks(library, folder, case, row_ids):
    _, saved, labels = grid_tags(folder)
    if not labels or not row_ids:
        return {}, bool(labels)
    window = {
        row: saved.get(record, {}).get(str(line)) or {"code": "", "label": tags}
        for row, (record, line) in record_keys(library, folder, case, row_ids).items()
        if (tags := labels.get(record, {}).get(str(line)))
    }
    return window, True


def save_mark(library, identifier, index, folder, case, row, code, label, expected):
    result = save_marks(
        library,
        identifier,
        index,
        folder,
        case,
        [{"row": row, "expected": expected}],
        code,
        label,
        require_match=False,
    )
    return result[row]


def save_marks(library, identifier, index, folder, case, rows, code, label, *, require_match=True):
    from fireblade.web import observation_context, row_tags, tracking
    from fireblade.web.investigation import source_record

    if not isinstance(rows, list) or not 1 <= len(rows) <= case.settings.page_size:
        raise ValueError(f"Select between 1 and {case.settings.page_size} evidence rows.")
    expected_by_row = {}
    for item in rows:
        row = item.get("row") if isinstance(item, dict) else None
        if type(row) is not int or not 1 <= row <= case.info.get("rows", 0):
            raise ValueError("Choose an evidence row.")
        if row in expected_by_row:
            raise ValueError("Select each evidence row once.")
        expected_by_row[row] = item.get("expected", "")
    code = ws._text(code, "Mark code", 8, allow_empty=True)
    label = ws._text(label, "Mark label", 80, allow_empty=True)
    keys = record_keys(library, folder, case, expected_by_row)
    if keys.keys() != expected_by_row.keys():
        raise ValueError("The original record could not be located.")
    edits, seeds = {}, []
    for row, key in keys.items():
        if key in edits:
            continue
        origin, values, info = source_record(library, identifier, index, row, case=case)
        fields, sources = (
            row_tags.evidence_fields(library, identifier, origin, values, info)
            if code
            else ({}, {})
        )
        origin["machine"] = fields.get("machine", "")
        edits[key] = origin, fields, sources
        if code:
            seeds.append((origin, values, info))
    contexts = observation_context.enrich(library, identifier, seeds)
    for (record, line), context in contexts.items():
        _, fields, sources = edits[(record, line)]
        observation_context.suggest_description(fields, sources, context)

    def change(data):
        bucket = data.get("row_marks", {})
        current = {
            (record, line): bucket.get(record, {}).get(str(line), {}) for record, line in edits
        }
        if any(current[key].get("code", "") != expected_by_row[row] for row, key in keys.items()):
            if require_match:
                raise ValueError(
                    "A selected quick tag changed. Review the refreshed rows and try again."
                )
            return  # The single-row endpoint returns the current mark on a stale edit.
        tracking.restore_observation_rows(folder, data)
        for key, (origin, fields, sources) in edits.items():
            if code or current[key]:
                row_tags.update_mark(
                    data, origin, fields, sources, current[key], code, label, contexts.get(key)
                )

    saved = ws.mutate(folder, change).get("row_marks", {})
    return {row: saved.get(record, {}).get(str(line), {}) for row, (record, line) in keys.items()}


def column_stats(case, column, where, args):
    value = f"CAST({case.column(column)} AS VARCHAR)"
    with case.lock, case.operation():
        rows, filled, distinct = case.db.execute(
            "SELECT count(*), count(value) FILTER (WHERE present), "
            "count(DISTINCT value) FILTER (WHERE present) FROM "
            "(SELECT value, trim(value, ' ' || chr(9) || chr(10) || chr(13)) <> '' AS present "
            f"FROM (SELECT {value} AS value FROM events{where}))",
            args,
        ).fetchone()
    return {"rows": rows, "filled": filled, "distinct": distinct}


def facets(case, column, view=None, path=(), text="", offset=0, *, all_values=False):
    if not 0 <= column < len(case.headers):
        raise ValueError("Choose a column in this analysis.")
    value = f"coalesce(CAST({case.column(column)} AS VARCHAR), '')"
    where, args = case.where(view or View(), path)
    if text:
        where += (" AND " if where else " WHERE ") + f"contains(lower({value}), lower(?))"
        args.append(text)
    query = f"SELECT {value} AS value, count(*) AS hits FROM events{where} GROUP BY 1 ORDER BY hits DESC, value"
    if all_values:
        with case.operation():
            return {"values": case.db.execute(query, args).fetchall(), "next": None}
    offset = max(0, int(offset))
    with case.operation():
        rows = case.db.execute(f"{query} LIMIT 101 OFFSET ?", [*args, offset]).fetchall()
    return {"values": rows[:100], "next": offset + 100 if len(rows) > 100 else None}


def graph_tags(graph, workspace):
    """Group saved observations and grid marks by their analyst-assigned labels."""
    groups = defaultdict(list)
    for event in workspace.get("evidence_events", []):
        for tag in event["tags"]:
            origin = event["origin"]
            mark = (
                workspace.get("row_marks", {})
                .get(origin["record"], {})
                .get(str(origin["line"]), {})
            )
            if mark.get("code", "").casefold() == tag.casefold():
                continue
            groups[tag].append(
                {
                    "description": event["description"],
                    "file": origin["file"],
                    "line": origin["line"],
                    "machine": event["machine"],
                    "event": event["id"],
                }
            )
    for record, entries in workspace.get("row_marks", {}).items():
        for row, mark in entries.items():
            label = mark["label"]
            tag = mark["code"] if label == mark["code"] else f"{mark['code']} · {label}"
            groups[tag].append(
                {
                    "record": record,
                    "event": mark.get("event"),
                    "file": mark["file"],
                    "line": int(row),
                    "machine": mark.get("machine", ""),
                }
            )
    hosts = {
        node["label"].casefold(): node["id"] for node in graph["nodes"] if node["kind"] == "host"
    }
    limit = 200
    for tag, items in sorted(
        groups.items(), key=lambda entry: (-len(entry[1]), entry[0].casefold())
    )[:limit]:
        identifier = "tag:" + sha256(tag.encode()).hexdigest()[:24]
        graph["nodes"].append(
            {
                "id": identifier,
                "kind": "tag",
                "label": tag,
                "tags": [tag],
                "auto": False,
                "records": len(items),
                "evidence": {
                    "what": f"{len(items)} record(s) with this saved tag or mark.",
                    "how": "Recorded by the analyst on evidence rows.",
                    "records": items[:50],
                    "records_total": len(items),
                },
            }
        )
        targets = {hosts.get(item.get("machine", "").casefold()) for item in items}
        for target in sorted(targets - {None}):
            graph["edges"].append(
                {
                    "id": f"{identifier}>{target}",
                    "source": identifier,
                    "target": target,
                    "label": "tagged on",
                    "evidence": {"what": tag, "how": "The saved observation names this machine."},
                }
            )
    return max(0, len(groups) - limit)
