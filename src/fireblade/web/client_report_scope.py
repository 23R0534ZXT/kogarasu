"""Select client-facing evidence and account for material left in the technical case."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from fireblade.core.i18n_documents import CLIENT_REPORT_RATIONALE
from fireblade.core.paths import evidence_name
from fireblade.web import tracking

OBSERVATION_LIMIT = 50
ACTION_LIMIT = 30
INDICATOR_LIMIT = 25
HYPOTHESIS_LIMIT = 12
ARCHIVE_LIMIT = 20

_DETECTOR_SCHEMAS = (
    {"timestamp", "ruletitle", "level"},
    {"timestamp", "chainsaw rule", "level"},
    {"timestamp", "detections", "path", "event id", "record id", "computer"},
)
_DETECTOR_COLUMNS = set.union(*_DETECTOR_SCHEMAS)


def detector_records(folder, analyses):
    """Recognize standalone detector grids from bounded session metadata, including closed grids."""
    records = set()
    for analysis in analyses:
        info = analysis.get("source_info") or {}
        headers = info.get("headers")
        if not isinstance(headers, list):
            continue
        columns = {
            name
            for header in headers
            if isinstance(header, str)
            and len(header) <= 32
            and (name := header.strip().casefold()) in _DETECTOR_COLUMNS
        }
        if any(shape <= columns for shape in _DETECTOR_SCHEMAS):
            path = Path(str(analysis.get("path") or analysis["recorded_path"]).replace("\\", "/"))
            if path.is_relative_to(folder):
                records.add(path.relative_to(folder).as_posix())
            elif not path.is_absolute():
                records.add(path.as_posix())
            else:
                records.add(path.name)
    return records


@dataclass
class _Candidate:
    priority: tuple
    order: tuple
    key: tuple[str, int]
    source: str
    text: str
    event: dict


def _detector_source(origin):
    """Match the recorded producer or artifact filename, independently of the analyst's prose."""
    names = (origin.get("artifact"), origin.get("file"))
    for value in names:
        name = evidence_name(value).casefold()
        if name.endswith((".evtx", ".evt")):
            continue
        stem = name.replace("_", " ").replace("-", " ").split(".", 1)[0]
        if {"hayabusa", "chainsaw"}.intersection(stem.split()):
            return True
    return False


def _chronology(events, counts, detector_sources):
    candidates = []
    levels = {label: rank for rank, label in enumerate(tracking.LEVELS)}
    confidences = {label: rank for rank, label in enumerate(tracking.CONFIDENCE)}
    for event in events:
        verdict = event.get("verdict")
        if verdict != "confirmed":
            counts[
                "false_positive_excluded" if verdict == "false_positive" else "open_excluded"
            ] += 1
            continue
        origin = event.get("origin") or {}
        line = origin.get("line")
        record = origin.get("record")
        name = evidence_name(origin.get("file"))
        if (
            not isinstance(record, str)
            or not record.strip()
            or type(line) is not int
            or not 1 <= line < 2**63
            or not name
            or origin.get("unavailable")
            or origin.get("record_resolution") not in (None, "", "bound")
        ):
            counts["unsourced_excluded"] += 1
            continue
        if record.replace("\\", "/") in detector_sources or _detector_source(origin):
            counts["detector_only_excluded"] += 1
            continue
        text = (event.get("description") or "").strip()
        if (
            event.get("kind") == "connection"
            and event.get("source_ip")
            and event.get("destination_ip")
        ):
            addresses = f"{event['source_ip']} → {event['destination_ip']}"
            text = " · ".join(filter(None, (text, addresses)))
        if not text:
            counts["unsourced_excluded"] += 1
            continue
        when = event.get("time") or ""
        stamp = tracking.event_time(when)
        if stamp is not None and stamp.tzinfo is None:
            stamp = None
        order = (
            stamp is None,
            stamp or datetime.max.replace(tzinfo=UTC),
            tracking.time_precision(when),
            event.get("id", ""),
        )
        priority = (
            -levels.get(event.get("level", "medium"), 0),
            -confidences.get(event.get("confidence", "medium"), 0),
        )
        candidates.append(_Candidate(priority, order, (record, line), name, text, event))

    unique, aliases = {}, {}
    for row in sorted(candidates, key=lambda item: (item.priority, item.order)):
        if row.key in unique:
            counts["duplicate_excluded"] += 1
            if row.text == unique[row.key].text:
                aliases[row.key].append(row.event["id"])
            continue
        unique[row.key] = row
        aliases[row.key] = [row.event["id"]]
    selected = list(unique.values())[:OBSERVATION_LIMIT]
    counts["observations_omitted"] = len(unique) - len(selected)
    observations, references, sources = [], {}, {}
    for index, row in enumerate(sorted(selected, key=lambda item: item.order), start=1):
        record, line = row.key
        for event_id in aliases[row.key]:
            references[event_id] = index
        number = sources.setdefault(record, len(sources) + 1)
        observations.append(
            dict(
                number=index,
                time=row.event.get("time"),
                machine=row.event.get("machine", ""),
                text=row.text,
                source=row.source,
                source_number=number,
                line=line,
            )
        )
    return observations, references


def _hypotheses(data, references):
    result = []
    for entry in data:
        verdict = entry.get("verdict")
        required = {"supported": "supports", "refuted": "contradicts"}.get(verdict)
        links = entry.get("links") or []
        if not required or not links or not all(link.get("event") in references for link in links):
            continue
        citations = list(
            dict.fromkeys((link["stance"], references[link["event"]]) for link in links)
        )
        if any(stance == required for stance, _ in citations):
            result.append(dict(question=entry["question"], verdict=verdict, citations=citations))
    return result


def _actions(data):
    completed, next_steps = [], []
    for entry in data:
        kind, state, owner = entry.get("type"), entry.get("status"), entry.get("owner")
        if (
            kind != "remediation"
            and owner != "client"
            and not (kind == "legal" and state == "done")
        ):
            continue
        if state == "done":
            target = completed
        elif state in {"todo", "in_progress", "waiting_client", "waiting_us", "blocked"}:
            target = next_steps
        else:
            continue
        target.append(
            {key: entry.get(key, "") for key in ("title", "owner", "status", "closed", "due")}
        )
    return completed, next_steps


def select(
    workspace,
    events,
    evidence,
    *,
    documents=(),
    findings=None,
    archives=(),
    detector_sources=(),
    language="en",
):
    """Build the report projection and text-free generation counts without modifying case records."""
    if language not in {"en", "fr"}:
        raise ValueError("Choose English or French for the report.")
    counts = Counter(
        dict.fromkeys(
            (
                "open_excluded",
                "false_positive_excluded",
                "unsourced_excluded",
                "duplicate_excluded",
                "detector_only_excluded",
                "observations_omitted",
            ),
            0,
        )
    )
    observations, references = _chronology(events, counts, detector_sources)
    theories = workspace.get("hypotheses", [])
    hypotheses = _hypotheses(theories, references)
    actions = workspace.get("actions", [])
    completed, next_steps = _actions(actions)
    iocs = workspace.get("iocs", [])
    indicators = [
        {key: entry.get(key, "") for key in ("kind", "value", "label")}
        for entry in iocs
        if entry.get("status") == "confirmed"
    ]
    archive_rows = []
    for item in archives:
        if len(archive_rows) == ARCHIVE_LIMIT:
            break
        archive_rows.append(
            dict(
                name=evidence_name(item.get("name")),
                size=item.get("size"),
                sha256=item.get("sha256") or "",
                description=item.get("description") or "",
            )
        )
    omitted = dict(
        archives=len(archives) - len(archive_rows),
        indicators=max(0, len(indicators) - INDICATOR_LIMIT),
        hypotheses=max(0, len(hypotheses) - HYPOTHESIS_LIMIT),
        completed=max(0, len(completed) - ACTION_LIMIT),
        next_steps=max(0, len(next_steps) - ACTION_LIMIT),
    )
    indicators = indicators[:INDICATOR_LIMIT]
    hypotheses = hypotheses[:HYPOTHESIS_LIMIT]
    completed, next_steps = completed[:ACTION_LIMIT], next_steps[:ACTION_LIMIT]
    scope = dict(
        counts,
        confirmed=len(observations),
        actions_included=len(completed) + len(next_steps),
        actions_excluded=len(actions) - len(completed) - len(next_steps),
        recommendations=len(next_steps),
        indicators_included=len(indicators),
        indicators_excluded=len(iocs) - len(indicators),
        hypotheses_included=len(hypotheses),
        hypotheses_excluded=len(theories) - len(hypotheses),
        inventory_count=sum(1 for _ in evidence),
        analyses=len(documents),
        archives=len(archives),
        detector_summary_included=findings is not None,
        detector_groups=None,
        detector_hits=None,
        rationale={k: pair[language == "fr"] for k, pair in CLIENT_REPORT_RATIONALE.items()},
    )
    if findings is not None:
        scope["detector_groups"] = len(findings)
        scope["detector_hits"] = sum(group.count for group in findings)
    return dict(
        observations=observations,
        hypotheses=hypotheses,
        completed=completed,
        next_steps=next_steps,
        indicators=indicators,
        archives=archive_rows,
        scope=scope,
        omitted=omitted,
    )
