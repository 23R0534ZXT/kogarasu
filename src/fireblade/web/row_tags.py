"""Quick-tag observations and field-level evidence, keyed by original source rows."""

import re
from collections import defaultdict
from contextlib import closing, nullcontext
from pathlib import Path
from uuid import UUID

from fireblade.core import case_workspace as ws
from fireblade.core.engine import Case
from fireblade.core.timeline import (
    clock_choice_sql,
    clock_zone_column,
    split_date_time,
    time_candidates,
    utc_label,
)
from fireblade.web import grid_review, tracking


def normalized(name):
    return re.sub(r"[^a-z0-9]", "", name.casefold())


MACHINE = ("machine", "computer", "computername", "hostname", "host", "devicename")
DESCRIPTION = ("message", "description", "eventdescription", "summary", "commandline")


def source_clock_candidates(headers, preferred, setting=None):
    """The saved source clock choice, shared by evidence and graph readers."""
    setting = setting or {}
    column = setting.get("column", "auto")
    if column == "auto":
        return time_candidates(headers, preferred)
    if column == "split":
        pair = split_date_time(headers)
        return [pair] if pair else []
    return [headers.index(column)] if column != "none" and column in headers else []


def observation_clock(case, row, info, setting=None):
    """Read the selected source clock exactly as the timeline reads it."""
    setting = setting or {}
    headers = case.headers
    preferred = getattr(case, "review_timestamps", []) or (
        [headers.index(info["event_clock"])] if info.get("event_clock") in headers else []
    )
    candidates = source_clock_candidates(headers, preferred, setting)
    if not candidates:
        return None, [], ""
    source_zone = setting.get("timezone", "UTC")
    choice, labels = clock_choice_sql(
        case, candidates, source_zone, setting.get("date_order", "auto")
    )
    (clock,) = case.db.execute(
        f"SELECT {choice} FROM events WHERE __row_id = ?",
        [row],
    ).fetchone()
    ns = clock["ns"]
    if ns is None or clock["status"] in ("repeated", "date_only"):
        return None, [], ""
    spec = candidates[labels.index(clock["field"])]
    columns = [headers[i] for i in spec] if isinstance(spec, tuple) else [headers[spec]]
    zone = clock_zone_column(headers)
    if zone is not None and clock["field"].endswith(" + " + headers[zone]):
        columns.append(headers[zone])
    stamp = utc_label(ns).removesuffix(" UTC").replace(" ", "T")
    return tracking.observation_time(stamp + "Z"), columns, source_zone if clock["assumed"] else ""


def local_fields(origin, values, info):
    names = {
        normalized(key): key
        for key, value in values.items()
        if value is not None and str(value).strip()
    }
    fields, sources = {}, {}

    def add(key, columns, value=None):
        if not columns:
            return
        fields[key] = str(values[columns[0]]).strip() if value is None else value
        sources[key] = {k: origin[k] for k in ("record", "line", "file")}
        sources[key].update(columns=columns, value=fields[key], record_resolution="bound")

    def first(aliases):
        return next(([names[key]] for key in aliases if key in names), [])

    # CatScale separates the collector's host from the event's declared host.
    # Attribute the observation to the declared host when it is recorded.
    machine = first(("htedclar", "hte", *MACHINE))
    if machine:
        add("machine", machine, str(values[machine[0]]).strip()[:200])
    text = [origin["column"]] if origin.get("value") else first(DESCRIPTION)
    if text:
        add("description", text, str(values[text[0]])[:4000])
    stamp, cols, assumed_zone = info["observation_clock"]
    if stamp:
        definition = next(
            (d for d in info["derived"] if d["name"] == cols[0] and d["operation"] == "timestamp"),
            None,
        )
        if definition:
            inputs = list(definition["columns"])
            if definition.get("timezone_column"):
                inputs.append(definition["timezone_column"])
            cols = list(dict.fromkeys([*cols, *inputs]))
        add("time", cols, stamp)
        sources["time"]["inputs"] = {name: str(values.get(name) or "")[:4000] for name in cols}
        if assumed_zone:
            sources["time"]["assumed_timezone"] = assumed_zone
        if definition:
            sources["time"]["conversion"] = {
                "column": definition["name"],
                "format": definition.get("format", "iso"),
                "timezone": definition.get("timezone_column") or definition.get("timezone", "UTC"),
            }
            sources["time"]["inputs"] = {
                name: str(values.get(name) or "")[:4000] for name in inputs
            }
    suggested, columns = tracking.suggest_fields(values, with_sources=True)
    for key, value in suggested.items():
        add(key, columns[key], value)
    return fields, sources


def evidence_fields(library, identifier, origin, values, info):
    """Match exact event UUIDs, or a process/device UUID for the machine alone.

    A conflicting value or an over-broad key leaves the field unresolved.
    """
    from fireblade.web.investigation import source_record

    fields, sources = local_fields(origin, values, info)
    machine = fields.get("machine", "").casefold()
    keys = {}
    for header, raw in values.items():
        name = normalized(header)
        if name not in ("eventinstanceid", "eventuuid", "processguid", "deviceid") or not raw:
            continue
        if name in ("processguid", "deviceid") and fields.get("machine"):
            continue
        try:
            guid = UUID(str(raw).strip())
        except ValueError:
            continue
        if guid.int:
            keys[name] = (str(guid), header)
    if not keys:
        return fields, sources
    candidates = defaultdict(dict)
    machines = set()
    for entry, case in indexed_cases(library, identifier):
        if case is None:
            return fields, sources
        for column, header in enumerate(case.headers):
            key = normalized(header)
            if key not in keys:
                continue
            column_sql = case.column(column)
            with case.lock, case.operation():
                rows = case.db.execute(
                    f"SELECT __row_id FROM events WHERE lower(trim(trim(CAST({column_sql} "
                    "AS VARCHAR)), '{}')) = ? ORDER BY __row_id LIMIT 65",
                    [keys[key][0]],
                ).fetchall()
            if len(rows) > 64:
                # The skipped matches could contradict any cross-artifact suggestion.
                return fields, sources
            for (row,) in rows:
                other, cells, meta = source_record(
                    library, identifier, entry["index"], row, case=case
                )
                if (other["record"], other["line"]) == (origin["record"], origin["line"]):
                    continue
                found, refs = local_fields(other, cells, meta)
                other_machine = found.get("machine", "").casefold()
                if machine and other_machine and machine != other_machine:
                    continue
                if other_machine:
                    machines.add(other_machine)
                for name, value in found.items():
                    if name in fields or (key in ("processguid", "deviceid") and name != "machine"):
                        continue
                    refs[name]["match"] = f"Same {keys[key][1]} ({keys[key][0]})"
                    candidates[name].setdefault(value, refs[name])
    # An unknown local host is not consent to assemble complementary fields
    # from conflicting machines. Leave the local observation alone.
    if not machine and len(machines) > 1:
        return fields, sources
    for name, matches in candidates.items():
        if len(matches) == 1:
            fields[name], sources[name] = next(iter(matches.items()))
    if fields.get("kind") == "connection" and not all(
        fields.get(k) for k in ("source_ip", "destination_ip")
    ):
        fields.pop("kind")
        sources.pop("kind")
    return fields, sources


def indexed_cases(library, identifier, record=None, *, analysis_path=None):
    """Include closed grids without changing the saved analysis layout."""
    data = library.library.read(identifier)
    for closed in (False, True):
        if closed and analysis_path is not None:
            continue
        for entry in library._analyses(data, closed=closed):
            if analysis_path is not None and entry["recorded_path"] != analysis_path:
                continue
            info = entry["source_info"]
            if record and not (
                info.get("row_sources")
                or info.get("storage_format")
                or Path(record).name
                in {Path(entry["path"]).name, Path(entry["recorded_path"].replace("\\", "/")).name}
            ):
                continue
            if not entry["found"]:
                yield entry, None
                continue
            handle = (
                closing(Case(entry["path"], settings=library._settings(), shared_read=True))
                if closed
                else nullcontext(library._case_for(identifier, entry["index"], entry))
            )
            with handle as case:
                library._verify_source_fingerprint(case, info)
                case.review_timestamps = (entry.get("view") or {}).get("timestamp_columns") or []
                case.review_recorded_path = entry["recorded_path"]
                case.review_closed_index = entry["index"] if closed else None
                yield dict(entry, closed=closed), case


def read_reference(library, identifier, record, line, read):
    from fireblade.web.service import ServiceError

    if not record or len(record) > 4096 or not 1 <= line < 2**63:
        raise ValueError("Invalid evidence link.")
    folder = library.library.folder(identifier)
    aliases = grid_review.portable_aliases(folder)
    proof = original = None
    for entry, case in indexed_cases(library, identifier, record):
        if case is None:
            continue
        for item in grid_review.source_ranges(case):
            if (
                not 1 <= line <= item["rows"]
                or grid_review.record_path(library, folder, case, item["path"], aliases) != record
            ):
                continue
            if original is not None and original != item["path"]:
                raise ServiceError("Several original files match this evidence link.")
            if proof is None:
                index = None if entry["closed"] else entry["index"]
                proof = read(index, item["first_row"] + line - 1, case, entry["label"])
                original = item["path"]
    if proof is None:
        raise ServiceError("The cited source row is unavailable in this case.")
    return proof


def field_proof(library, identifier, record, line):
    def read(index, row, case, label):
        return library._source_row_payload(identifier, index, row, case, label)

    return read_reference(library, identifier, record, line, read)


def lookup(data, record, line):
    return next(
        (
            e
            for e in data.get("evidence_events", [])
            if tracking.observation_record(e) == (record, line)
        ),
        None,
    )


def update_mark(data, origin, fields, sources, current, code, label, context=None):
    record, line = origin["record"], str(origin["line"])
    bucket = data.setdefault("row_marks", {})
    events = data.setdefault("evidence_events", [])
    event = lookup(data, record, int(line))
    if event and current.get("owns_tag"):
        event["tags"] = [t for t in event["tags"] if t.casefold() != current["code"].casefold()]
    if code:
        if event is None:
            event = dict(id=ws.identifier(), added=ws.stamp(), tags=[], quick_only=True)
            events.append(event)
        if context and (context.get("summary") or context.get("limited")):
            event["context"] = context
        if "quick_only" in event:
            overrides = set(event.get("manual_fields", ()))
            automatic = tracking.event_fields(dict(fields, tags=event["tags"]))
            automatic.update(
                level={"H": "high", "L": "low"}.get(code, "medium"),
                verdict="false_positive" if code == "FP" else "open",
            )
            event.update({key: value for key, value in automatic.items() if key not in overrides})
            event["field_sources"] = {
                key: ref for key, ref in sources.items() if key not in overrides
            }
            origin["machine"] = event["machine"]
            event["origin"] = origin
        owns = code.casefold() not in {t.casefold() for t in event["tags"]}
        if owns:
            event["tags"] = ws._tags([*event["tags"], code])
        bucket.setdefault(record, {})[line] = dict(
            code=code,
            label=label or code,
            file=origin["file"],
            machine=event["machine"],
            event=event["id"],
            owns_tag=owns,
        )
    else:
        if event and "quick_only" in event:
            for name, value in (("level", "medium"), ("verdict", "open")):
                if name not in event.get("manual_fields", ()):
                    event[name] = value
        if (
            event
            and event.get("quick_only")
            and not event["tags"]
            and not any(
                link["event"] == event["id"]
                for hypothesis in data.get("hypotheses", [])
                for link in hypothesis["links"]
            )
            and not any(action.get("observation") == event["id"] for action in data["actions"])
        ):
            events.remove(event)
        discard_mark(bucket, record, line)


def discard_mark(bucket, record, line):
    if record in bucket:
        bucket[record].pop(str(line), None)
        if not bucket[record]:
            del bucket[record]


def edit_event(data, entry, fields):
    """Keep provenance only while the saved value matches its source."""
    if "quick_only" in entry:
        changed = {
            key for key, value in fields.items() if key != "tags" and value != entry.get(key)
        }
        if fields["kind"] == "connection" and changed.intersection(
            {"kind", "source_ip", "destination_ip"}
        ):
            changed.update(("kind", "source_ip", "destination_ip"))
        entry["manual_fields"] = sorted(changed.union(entry.get("manual_fields", ())))
        entry["quick_only"] = False
    if "field_sources" in entry:
        entry["field_sources"] = {
            name: ref
            for name, ref in entry["field_sources"].items()
            if fields.get(name) == ref.get("value")
        }
    origin = entry["origin"]
    bucket = data.get("row_marks", {})
    mark = bucket.get(origin["record"], {}).get(str(origin["line"]))
    if mark and mark["code"].casefold() not in {t.casefold() for t in fields["tags"]}:
        discard_mark(bucket, origin["record"], origin["line"])
    elif mark:
        mark["machine"] = fields["machine"]
    entry.update(fields)
    origin["machine"] = fields["machine"]


def load_tracking(library, identifier):
    """Upgrade historical marks once, including those whose source was closed."""
    from fireblade.web.investigation import source_record
    from fireblade.web.service import ServiceError

    folder = library.library.folder(identifier)
    data = ws.load(folder)
    legacy = [
        (record, int(row), mark)
        for record, entries in data.get("row_marks", {}).items()
        for row, mark in entries.items()
        if not mark.get("event")
    ]
    if not legacy:
        return data

    def read(index, row, case, label):
        return source_record(library, identifier, index, row, case=case)

    prepared = []
    for record, line, mark in legacy:
        try:
            origin, values, info = read_reference(library, identifier, record, line, read)
            fields, sources = evidence_fields(library, identifier, origin, values, info)
        except ServiceError:
            origin = dict(
                record=record,
                line=line,
                file=mark["file"],
                machine=mark.get("machine", ""),
                artifact="",
            )
            fields, sources = {"machine": origin["machine"]}, {}
        prepared.append((origin, fields, sources, mark))

    def upgrade(data):
        tracking.restore_observation_rows(folder, data)
        for origin, fields, sources, old in prepared:
            current = data.get("row_marks", {}).get(origin["record"], {}).get(str(origin["line"]))
            if current == old:
                update_mark(data, origin, fields, sources, old, old["code"], old["label"])

    return ws.mutate(folder, upgrade)


def row_labels(data):
    labels = defaultdict(dict)
    for event in data.get("evidence_events", []):
        key = tracking.observation_record(event)
        if key and event["tags"]:
            labels[key[0]][str(key[1])] = ", ".join(sorted(event["tags"], key=str.casefold))
    for record, entries in data.get("row_marks", {}).items():
        for line, mark in entries.items():
            labels[record].setdefault(line, mark["code"])
    return labels


def prepare_groups(library, case):
    folder = case.review_folder
    revision, _, labels = grid_review.grid_tags(folder)
    if getattr(case, "_tag_group_revision", object()) == revision:
        return
    aliases = grid_review.portable_aliases(folder)
    rows = []
    for source in grid_review.source_ranges(case):
        record = grid_review.record_path(library, folder, case, source["path"], aliases)
        rows.extend(
            (source["first_row"] + int(line) - 1, tag)
            for line, tag in labels.get(record, {}).items()
            if int(line) <= source["rows"]
        )
    with case.lock, case.operation():
        case.db.execute(
            "CREATE OR REPLACE TEMP TABLE __row_tags AS SELECT unnest(?::BIGINT[]) AS row_id, unnest(?::VARCHAR[]) AS tag",
            [[row for row, _ in rows], [tag for _, tag in rows]],
        )
        case._bookmark_revision += 1
        case._tag_group_revision = revision
