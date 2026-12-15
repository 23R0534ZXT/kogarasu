"""Correlate saved observations with structured fields in their original records."""

import json
from collections import defaultdict
from contextlib import closing, nullcontext
from dataclasses import dataclass
from hashlib import sha256
from ipaddress import ip_address
from pathlib import Path
from uuid import UUID

from duckdb import Error as DuckDBError

from fireblade.core.case_package import MAX_MANIFEST
from fireblade.core.engine import Case
from fireblade.core.ioc_hunt import indicator
from fireblade.core.timeline import clock_choice_sql, clock_time_sql, utc_label
from fireblade.web import grid_review, row_tags, timeline_views, tracking
from fireblade.web.service import ServiceError

MAX_OBSERVATIONS = 240
MAX_EDGES = 720
MAX_RECORDS = 8
NANOSECONDS_PER_MINUTE = 60 * 10**9

ACCOUNTS = (
    "account",
    "accountname",
    "user",
    "username",
    "subjectusername",
    "targetusername",
    "sourceusername",
    "destinationusername",
)
PROCESS_FIELDS = ("processguid", "processuuid")
COLLECTION_HOST = row_tags.normalized("Hôte")
DECLARED_HOST = row_tags.normalized("Hôte déclaré")
REMOTE_FIELDS = ("remoteip", "remoteaddress", "remoteipaddress")
SOURCE_FIELDS = ("sourceip", "srcip", "sourceaddress", "srcaddr")
DESTINATION_FIELDS = ("destinationip", "destip", "dstip", "destinationaddress", "dstaddr")
DIRECTION_FIELDS = ("direction", "connectiondirection")
HASH_TYPES = ("md5", "sha1", "sha256", "sha512")
HASH_FIELDS = {name: name for name in HASH_TYPES}
HASH_FIELDS.update({"hash": "hash", "filehash": "hash"})
IOC_FIELDS = {name: "domain" for name in ("domain", "dnsquery", "queryname", "remotedomain")}
IOC_FIELDS.update({name: "url" for name in ("url", "requesturl", "remoteurl", "targeturl")})
STRUCTURED_FIELDS = {
    *row_tags.MACHINE,
    COLLECTION_HOST,
    DECLARED_HOST,
    *ACCOUNTS,
    *PROCESS_FIELDS,
    *SOURCE_FIELDS,
    *DESTINATION_FIELDS,
    *REMOTE_FIELDS,
    *DIRECTION_FIELDS,
    *HASH_FIELDS,
    *IOC_FIELDS,
    "hashes",
}
UNKNOWN = {
    "",
    "-",
    "--",
    "?",
    "*",
    "unknown",
    "n/a",
    "na",
    "none",
    "null",
    "undefined",
    "unspecified",
}

EXPLANATIONS = {
    "recorded_host": "The original record names this host.",
    "host_account": "The original record names this host and account together. Unqualified account names are scoped to their recorded host.",
    "host_source_ip": "The original record names this host and explicitly lists this source IP. The source field alone gives no direction relative to the host.",
    "host_destination_ip": "The original record names this host and explicitly lists this destination IP. The destination field alone gives no direction relative to the host.",
    "host_remote_ip": "The original record explicitly lists this remote IP with the host. Traffic direction is unspecified.",
    "host_inbound_ip": "The original record states inbound direction and names this address as the source or remote peer.",
    "host_outbound_ip": "The original record states outbound direction and names this address as the destination or remote peer.",
    "host_hash": "The original record names this host and contains this exact fingerprint in a hash field.",
    "host_indicator": "The original record names this host and contains this domain or URL in a structured field.",
    "same_process_id": "Both original records name the same host and exact process UUID. This identifies a shared process reference.",
    "same_host_sequence": "These adjacent observations have anchored timestamps using their selected source clocks, name the same host and fall within the selected time window. The link only represents time order.",
}


@dataclass
class Reading:
    path: str
    analysis: int | None
    row: int
    values: dict
    time: int | None


def _read_rows(case, positions, preferred, setting=None):
    """Project only structured fields and the timeline's explicitly anchored clock."""
    derived = {field["name"] for field in case.derived}
    columns = [
        (name, position)
        for position, name in enumerate(case.headers)
        if name not in derived and row_tags.normalized(name) in STRUCTURED_FIELDS
    ]
    fields = [f"left(CAST({case.column(position)} AS VARCHAR), 4097)" for _, position in columns]
    setting = setting or {}
    candidates = row_tags.source_clock_candidates(case.headers, preferred, setting)
    clock, _ = clock_choice_sql(case, candidates)
    stamp, assumed = clock_time_sql(setting.get("timezone", "UTC"))
    exact = f"CASE WHEN NOT ({assumed}) AND (__clock.epoch IS NOT NULL OR length(trim(__clock.raw)) > 10) THEN {stamp} END"
    query = (
        f"SELECT {', '.join(['__row_id', exact, *fields])} "
        f"FROM (SELECT *, {clock} AS __clock FROM events "
        "WHERE __row_id IN (SELECT unnest(?::BIGINT[]))) ORDER BY __row_id"
    )
    with case.lock, case.operation():
        rows = case.db.execute(query, [list(positions)]).fetchall()
    for row, time, *cells in rows:
        yield row, time, {name: value for (name, _), value in zip(columns, cells, strict=True)}


def _original_documents(library, folder, session, aliases):
    """Registered original schemas and view clocks, including merged families."""
    documents = {}
    roots = (folder, *library.import_storage.attached(folder).values())
    for collection in session["collections"]:
        receipt = Path(collection["path"]) / "collection.json"
        try:
            if receipt.resolve() != receipt or not any(
                receipt.is_relative_to(root) for root in roots
            ):
                continue
            with receipt.open("rb") as stream:
                content = stream.read(MAX_MANIFEST + 1)
            if len(content) > MAX_MANIFEST:
                continue
            report = json.loads(content)
            for document in report.get("raw_documents") or report.get("documents") or []:
                name = document["path"]
                path = Path(aliases.get(name, name).replace("\\", "/"))
                path = path if path.is_absolute() else folder / path
                if any(path.is_relative_to(root) for root in roots):
                    documents[path] = document
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    return documents


def _read_sources(library, identifier, folder, keys):
    if not keys:
        return {}
    lines = defaultdict(set)
    for record, line in keys:
        lines[record].add(line)
    names = {Path(record).name for record in lines}
    aliases = grid_review.portable_aliases(folder)
    session = library.library.read(identifier)
    clocks = timeline_views.saved_clocks(folder)
    originals = None
    readings, ambiguous = {}, set()
    for closed in (False, True):
        for entry in library._analyses(session, closed=closed):
            info = entry["source_info"]
            if not entry["found"] or not (
                info.get("row_sources")
                or info.get("storage_format")
                or Path(entry["path"]).name in names
                or Path(entry["recorded_path"].replace("\\", "/")).name in names
            ):
                continue
            try:
                context = (
                    closing(Case(entry["path"], settings=library._settings(), shared_read=True))
                    if closed
                    else nullcontext(library._case_for(identifier, entry["index"], entry))
                )
                with context as case:
                    if not case.matches_source_info(info):
                        continue
                    preferred = entry["view"].get("timestamp_columns") or (
                        [3] if case.sparse else []
                    )
                    source_ranges = grid_review.source_ranges(case)
                    first = 1
                    for source in source_ranges:
                        if source["first_row"] != first or source["rows"] < 0:
                            raise ValueError("Invalid source range")
                        first += source["rows"]
                    if first - 1 != info["rows"]:
                        continue
                    for source in source_ranges:
                        record = grid_review.record_path(
                            library, folder, case, source["path"], aliases
                        )
                        wanted = sorted(
                            line for line in lines.get(record, ()) if 1 <= line <= source["rows"]
                        )
                        if not wanted:
                            continue
                        setting = clocks.get(
                            record, clocks.get(timeline_views.clock_path(folder, case.path), {})
                        )
                        row_offset = source["first_row"] - 1
                        raw = folder / record
                        # Ordinary layouts and closed grids read their own source.
                        # A merged grid may have renamed columns. Read its registered
                        # original schema so saved column names (and split clocks)
                        # are resolved exactly as they were before regrouping.
                        if raw == case.path:
                            rows = _read_rows(case, wanted, preferred, setting)
                        else:
                            if originals is None:
                                originals = _original_documents(library, folder, session, aliases)
                            original = originals.get(raw)
                            if original is None or not raw.is_file() or raw.resolve() != raw:
                                # Legacy grids without a registered original schema
                                # cannot establish which clock their row used.
                                rows = (
                                    (row - row_offset, time, values)
                                    for row, time, values in _read_rows(
                                        case,
                                        [row_offset + line for line in wanted],
                                        preferred,
                                        {"column": "none"},
                                    )
                                )
                            else:
                                with closing(
                                    Case(raw, settings=library._settings(), shared_read=True)
                                ) as member:
                                    if (
                                        not member.matches_source_info(original["source"])
                                        or member.info["rows"] != source["rows"]
                                        or source.get("source_sha256")
                                        and member.info.get("sha256") != source["source_sha256"]
                                    ):
                                        continue
                                    rows = list(
                                        _read_rows(
                                            member,
                                            wanted,
                                            (original.get("view") or {}).get("timestamp_columns")
                                            or [],
                                            setting,
                                        )
                                    )
                        for line, time, values in rows:
                            key = (record, line)
                            reading = Reading(
                                source["path"],
                                None if closed else entry["index"],
                                row_offset + line,
                                values,
                                time,
                            )
                            previous = readings.setdefault(key, reading)
                            if (previous.path, previous.values) != (reading.path, reading.values):
                                ambiguous.add(key)
            except (DuckDBError, ServiceError, OSError, ValueError, KeyError):
                # If an analysis cannot be read, it cannot support a relationship.
                continue
    return {key: reading for key, reading in readings.items() if key not in ambiguous}


def _value(value, limit=200):
    value = str(value or "").strip()
    if (
        value.strip("<>()").casefold() not in UNKNOWN
        and len(value) <= limit
        and all(ord(character) >= 32 for character in value)
    ):
        return value
    return ""


def _host(values):
    declared = [raw for column, raw in values if column == DECLARED_HOST and raw.strip()]
    if declared:
        names = {name.casefold(): name for raw in declared if (name := _value(raw))}
        return next(iter(names.values())) if len(names) == 1 else ""
    names = {}
    for column, raw in values:
        if column in (*row_tags.MACHINE, COLLECTION_HOST) and (name := _value(raw)):
            names.setdefault(name.casefold(), name)
    return next(iter(names.values())) if len(names) == 1 else ""


def _canonical(value, kind):
    if value:
        try:
            return indicator(value, kind).value
        except ValueError:
            pass
    return ""


def _addresses(values, aliases):
    addresses = set()
    for field, raw in values:
        if field in aliases:
            try:
                addresses.add(str(ip_address(raw.strip())))
            except ValueError:
                continue
    return addresses


def _endpoints(values):
    directions = {
        direction
        for field, raw in values
        if field in DIRECTION_FIELDS
        and (direction := tracking.suggest_fields({field: raw}).get("direction"))
    }
    source = _addresses(values, SOURCE_FIELDS)
    destination = _addresses(values, DESTINATION_FIELDS)
    remote = _addresses(values, REMOTE_FIELDS)
    direction = next(iter(directions)) if len(directions) == 1 else ""
    peer_role = {"inbound": "source", "outbound": "destination"}.get(direction)
    peers = remote | (source if direction == "inbound" else destination)
    for role, addresses in (("source", source), ("destination", destination), ("remote", remote)):
        relation = (
            direction if direction and role in (peer_role, "remote") and len(peers) == 1 else role
        )
        for address in sorted(addresses):
            yield f"host_{relation}_ip", address


def _hashes(field, raw):
    if field in HASH_FIELDS:
        if digest := _canonical(raw, HASH_FIELDS[field]):
            yield digest
    elif field == "hashes":
        for chunk in raw.split(","):
            kind, _, value = chunk.partition("=")
            kind = kind.strip().casefold()
            if kind in HASH_TYPES:
                if digest := _canonical(value, kind):
                    yield digest


def _signals(values, machine):
    for field, raw in values:
        if field in ACCOUNTS and (account := _value(raw)):
            scope = "" if "\\" in account or "@" in account else machine.casefold()
            yield "host_account", "account", f"{scope}\0{account.casefold()}", account
        for digest in _hashes(field, raw):
            yield "host_hash", "hash", digest, digest
        if (kind := IOC_FIELDS.get(field)) and (value := _canonical(raw, kind)):
            yield "host_indicator", kind, value, value
    for relation, address in _endpoints(values):
        yield relation, "ip", address, address


def _process(values):
    matches = set()
    for field, raw in values:
        if field in PROCESS_FIELDS:
            try:
                process = UUID(raw.strip())
            except ValueError:
                continue
            if process.int:
                matches.add(str(process))
    return next(iter(matches)) if len(matches) == 1 else ""


def _observation(event, reading):
    origin = event["origin"]
    record = {"description": event["description"][:400], "file": origin.get("file", "")}
    if reading is None:
        return record, "", []
    values = [
        (row_tags.normalized(key), value)
        for key, value in reading.values.items()
        if value and len(value) <= 4096
    ]
    host = _host(values)
    record["fields"] = {
        name: value[:300]
        for name, value in reading.values.items()
        if value and row_tags.normalized(name) in STRUCTURED_FIELDS
    }
    record.update(
        analysis=reading.analysis, row=reading.row, record=origin["record"], line=origin["line"]
    )
    if host:
        record["machine"] = host
    if reading.time is not None:
        record["time"] = utc_label(reading.time).removesuffix(" UTC").replace(" ", "T") + "Z"
    return record, host, values


def _identifier(*parts):
    return sha256("\0".join(parts).encode()).hexdigest()[:24]


class Graph:
    def __init__(self):
        self.nodes = {}
        self.edges = {}
        self.omitted = 0

    def node(self, kind, key, label):
        identifier = f"{kind}:{_identifier(key)}"
        return self.nodes.setdefault(
            identifier, dict(id=identifier, label=label, kind=kind, records={})
        )

    def edge(self, source, target, relation, records, *, confidence="observed"):
        key = (source["id"], target["id"], relation)
        if key not in self.edges and len(self.edges) >= MAX_EDGES:
            self.omitted += 1
            return
        edge = self.edges.setdefault(
            key,
            dict(
                id=_identifier(*key),
                source=key[0],
                target=key[1],
                relation=relation,
                confidence=confidence,
                explanation=EXPLANATIONS[relation],
                records={},
            ),
        )
        for record in records:
            identity = (record["record"], record["line"])
            edge["records"].setdefault(identity, record)
            for node in (source, target):
                if node["kind"] != "observation":
                    node["records"].setdefault(identity, record)

    def result(self, observations, minutes, unresolved):
        def finish(item):
            records = item["records"]
            return dict(item, count=len(records), records=list(records.values())[:MAX_RECORDS])

        nodes = [finish(node) for node in self.nodes.values() if node["records"]]
        edges = [finish(edge) for edge in self.edges.values()]
        return dict(
            nodes=nodes,
            edges=edges,
            minutes=minutes,
            summary=dict(
                observations=observations,
                nodes=len(nodes),
                edges=len(edges),
                omitted=self.omitted,
                unresolved=unresolved,
            ),
        )


def correlate(library, identifier, minutes, include_false_positives):
    folder = library.library.folder(identifier)
    data = row_tags.load_tracking(library, identifier)
    tracking.restore_observation_rows(folder, data)
    selected = tracking.selected_events(data, include_fp=include_false_positives)
    events = selected[:MAX_OBSERVATIONS]
    sources = _read_sources(
        library,
        identifier,
        folder,
        {
            key
            for event in events
            if (key := tracking.observation_record(event)) and key[0] and key[1] > 0
        },
    )

    graph = Graph()
    graph.omitted = len(selected) - len(events)
    unresolved = 0
    by_host, by_process = defaultdict(list), defaultdict(list)
    signals = []
    for event in events:
        key = tracking.observation_record(event)
        reading = sources.get(key)
        unresolved += reading is None
        record, machine, values = _observation(event, reading)
        node = graph.node("observation", event["id"], record["description"] or "Saved observation")
        node["records"][key if reading else event["id"]] = record
        if not machine:
            continue
        host_key = machine.casefold()
        host = graph.node("host", host_key, machine)
        graph.edge(node, host, "recorded_host", [record])
        if process := _process(values):
            by_process[(host_key, process)].append((node, record))
        if reading.time is not None:
            by_host[host_key].append((reading.time, node, record))
        signals.append((host, machine, record, values))

    for group in by_process.values():
        for (previous, first), (current, second) in zip(group, group[1:]):
            if (first["record"], first["line"]) != (second["record"], second["line"]):
                graph.edge(previous, current, "same_process_id", [first, second])

    for host, machine, record, values in signals:
        for relation, kind, key, label in _signals(values, machine):
            graph.edge(host, graph.node(kind, key, label), relation, [record])

    for events_on_host in by_host.values():
        events_on_host.sort(key=lambda event: (event[0], event[1]["id"]))
        for (start, previous, first), (end, current, second) in zip(
            events_on_host, events_on_host[1:]
        ):
            if 0 < end - start <= minutes * NANOSECONDS_PER_MINUTE:
                graph.edge(
                    previous, current, "same_host_sequence", [first, second], confidence="candidate"
                )

    return graph.result(len(selected), minutes, unresolved)
