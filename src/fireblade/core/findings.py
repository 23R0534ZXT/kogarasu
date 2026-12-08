"""Group Hayabusa findings without losing one of them.

A collection of a real workstation produces tens of thousands of alerts at the
highest verbosity, and reading them one by one is not an investigation. This module
answers one question, with no model involved: *which alerts are the same thing
happening again*, and *which of those bundles sit inside the same incident window*.

Two levels, and the second is the one the interface shows:

- a **group** is one rule, on one host, over one channel, whose events are never more
  than ``GAP_SECONDS`` apart — a burst keeps its own start and end;
- an **incident** is a set of groups whose own span overlaps a rolling window, so a
  chain of alerts an analyst would read as one story stays together.

Everything here is a pure function of the alert rows: no clock, no randomness, no
network. The identifiers it hands out are stable for a given input, which is what
lets a finding point at the rows it was built from.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

# A burst ends when the same rule stays silent for this long on the same host.
GAP_SECONDS = 900
# Two groups belong to the same incident when their spans are this close together.
INCIDENT_WINDOW_SECONDS = 3600
# How many rows a group hands to the interface for its detail view.
MAX_SAMPLES = 200

LEVELS = ("critical", "high", "medium", "low", "informational")
# The canonical names are aliases of themselves on purpose: level_of() is applied to
# values that are already normalised, and a table missing 'critical' silently demoted
# every critical finding to informational.
_LEVEL_ALIASES = {
    "critical": "critical",
    "crit": "critical",
    "high": "high",
    "medium": "medium",
    "med": "medium",
    "low": "low",
    "informational": "informational",
    "info": "informational",
    "information": "informational",
}
_LEVEL_RANK = {name: rank for rank, name in enumerate(reversed(LEVELS))}

SEVERITY_SCORE = {"critical": 100, "high": 40, "medium": 10, "low": 3, "informational": 1}


def level_of(value):
    """Hayabusa writes ``high`` or ``med``; an unknown word is informational, never dropped."""
    return _LEVEL_ALIASES.get(str(value or "").strip().casefold(), "informational")


def rank(level):
    return _LEVEL_RANK.get(level, 0)


def instant(value):
    """The timestamp of an alert, as an aware UTC datetime, or None when unusable."""
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    # Hayabusa writes '+00:00' but also ' +00:00' with a leading space in some profiles.
    text = text.replace(" +", "+")
    for parser in (datetime.fromisoformat, _from_common_formats):
        try:
            stamp = parser(text)
        except (ValueError, TypeError, OverflowError):
            continue
        if stamp.tzinfo is None:
            return stamp.replace(tzinfo=UTC)
        return stamp.astimezone(UTC)
    return None


def _from_common_formats(text):
    for pattern in ("%Y-%m-%d %H:%M:%S%.f %z", "%Y-%m-%d %H:%M:%S %z", "%Y/%m/%d %H:%M:%S%.f %z"):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    raise ValueError(text)


def _first(row, *names):
    for name in names:
        raw = row.get(name)
        value = "" if raw is None else str(raw).strip()
        if value not in ("", "-"):
            return value
    return ""


@dataclass
class Group:
    """One rule on one host, one burst."""

    key: str
    title: str
    level: str
    host: str
    channel: str
    event_ids: tuple
    tactics: str
    techniques: str
    rule_id: str
    rule_file: str
    start: datetime | None
    end: datetime | None
    count: int
    samples: list = field(default_factory=list)  # row ids, at most MAX_SAMPLES
    details: str = ""
    incident: str = ""
    analysis: int | None = None
    source: str = ""
    _group_identity: tuple | None = field(default=None, repr=False, compare=False)

    @property
    def severity(self):
        return SEVERITY_SCORE.get(self.level, 1)

    @property
    def seconds(self):
        if self.start is None or self.end is None:
            return 0
        return max(0, int((self.end - self.start).total_seconds()))

    def span(self):
        """(start, end) with a usable fallback for an alert whose timestamp could not be read."""
        floor = datetime.max.replace(tzinfo=UTC)
        return (self.start or floor, self.end or floor)

    def as_dict(self):
        return dict(
            key=self.key,
            title=self.title,
            level=self.level,
            host=self.host,
            channel=self.channel,
            event_ids=list(self.event_ids),
            tactics=self.tactics,
            techniques=self.techniques,
            rule_id=self.rule_id,
            rule_file=self.rule_file,
            start=self.start.isoformat() if self.start else None,
            end=self.end.isoformat() if self.end else None,
            count=self.count,
            seconds=self.seconds,
            details=self.details,
            incident=self.incident,
            samples=list(self.samples),
        )


@dataclass
class Incident:
    """Groups an analyst would read as one story, ordered by the hour they started."""

    key: str
    start: datetime | None
    end: datetime | None
    groups: list = field(default_factory=list)

    @property
    def level(self):
        best = "informational"
        for group in self.groups:
            if rank(group.level) > rank(best):
                best = group.level
        return best

    @property
    def hits(self):
        return sum(group.count for group in self.groups)

    def as_dict(self):
        return dict(
            key=self.key,
            level=self.level,
            hits=self.hits,
            groups=len(self.groups),
            start=self.start.isoformat() if self.start else None,
            end=self.end.isoformat() if self.end else None,
        )


# A title alone is not a rule identity; distinct rules may share it.
_FIELDS = {
    "title": ("RuleTitle", "Title", "Rule"),
    "host": ("Computer", "Host", "Hostname"),
    "channel": ("Channel",),
    "lvl": ("Level",),
    "eid": ("EventID",),
    "tac": ("MitreTactics", "MitreTacticsShort"),
    "tech": ("MitreTags", "MitreTechniques"),
    "rule": ("RuleID", "RuleId"),
    "rfile": ("RuleFile",),
    "det": ("Details", "DetailsShort"),
    "stamp": ("Timestamp", "TimeCreated", "DateTime"),
}


def _digest(parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def scope_key(key, source_identity):
    """Namespace a finding by its owning analysis when merging different sources."""
    return "source-finding:" + _digest((source_identity, key)) if source_identity else key


def _identity(row):
    # Use the same lowercasing as DuckDB for case-insensitive grouping.
    return (
        row["title"].lower(),
        row["host"].lower(),
        row["channel"].lower(),
        level_of(row["lvl"]),
        "id:" + row["rule"].lower() if row["rule"] else "file:" + row["rfile"].lower(),
    )


def _key(identity, start, source_identity):
    key = "finding:" + _digest((*identity, start.isoformat() if start else None))
    return scope_key(key, source_identity)


def _tokens(values):
    return tuple(
        sorted(
            {
                token.strip()
                for value in values
                for token in (value or "").split("¦")
                if token.strip() not in ("", "-")
            }
        )
    )


def group_alerts(
    rows, gap_seconds=GAP_SECONDS, incident_window=INCIDENT_WINDOW_SECONDS, *, source_identity=""
):
    """Turn alert rows into (groups, incidents).

    ``rows`` is any iterable of mappings with Hayabusa's own column names; the row's
    position in that iterable is its identifier, which is what a sample refers to.
    Nothing is dropped: a row without a timestamp joins its rule's undated group.
    """
    buckets = {}
    for index, row in enumerate(rows):
        fields = {key: _first(row, *names) for key, names in _FIELDS.items()}
        stamp = instant(fields["stamp"])
        buckets.setdefault(_identity(fields), []).append((stamp, index, fields))

    groups = []
    for identity, bucket in buckets.items():
        dated = sorted((item for item in bucket if item[0] is not None), key=lambda item: item[:2])
        undated = [item for item in bucket if item[0] is None]
        runs = _bursts(dated, gap_seconds)
        if undated:
            runs.append(undated)
        for members in runs:
            start, end = members[0][0], members[-1][0]

            def representative(name, members=members):
                return next((row[name] for _, _, row in members if row[name]), "")

            groups.append(
                Group(
                    key=_key(identity, start, source_identity),
                    title=representative("title") or "(untitled rule)",
                    level=identity[3],
                    host=representative("host"),
                    channel=representative("channel"),
                    event_ids=_tokens(row["eid"] for _, _, row in members),
                    tactics=" ¦ ".join(_tokens(row["tac"] for _, _, row in members)),
                    techniques=" ¦ ".join(_tokens(row["tech"] for _, _, row in members)),
                    rule_id=representative("rule"),
                    rule_file=representative("rfile"),
                    start=start,
                    end=end,
                    count=len(members),
                    samples=[index for _, index, _ in members[:MAX_SAMPLES]],
                    details=representative("det"),
                )
            )
    groups.sort(key=lambda item: (item.span(), -item.severity, item.title.casefold(), item.key))
    return groups, _incidents(groups, incident_window)


def _bursts(members, gap_seconds):
    """Sorted timestamped row tuples into runs separated by more than the gap."""
    if not members:
        return []
    runs, current = [], [members[0]]
    for member in members[1:]:
        if (member[0] - current[-1][0]).total_seconds() > gap_seconds:
            runs.append(current)
            current = [member]
        else:
            current.append(member)
    runs.append(current)
    return runs


def _incidents(groups, window):
    """Groups whose spans fall inside one rolling window become an incident."""
    dated = [group for group in groups if group.start is not None]
    undated = [group for group in groups if group.start is None]
    dated.sort(key=lambda item: item.span())
    incidents = []
    span = timedelta(seconds=window)
    for group in dated:
        if incidents and group.start <= incidents[-1].end + span:
            incident = incidents[-1]
        else:
            incident = Incident(
                key="incident-%d" % (len(incidents) + 1), start=group.start, end=group.end
            )
            incidents.append(incident)
        incident.groups.append(group)
        if group.end is not None and (incident.end is None or group.end > incident.end):
            incident.end = group.end
    if undated:
        incidents.append(Incident(key="incident-undated", start=None, end=None, groups=undated))
    for incident in incidents:
        for group in incident.groups:
            group.incident = incident.key
    return incidents


def summarise(groups):
    """Counts per level, for the header line an analyst reads first."""
    counts = {level: 0 for level in LEVELS}
    hits = 0
    for group in groups:
        counts[group.level] = counts.get(group.level, 0) + 1
        hits += group.count
    return dict(groups=len(groups), hits=hits, levels=counts)


def _columns(case):
    """Resolve Hayabusa column aliases, ignoring blanks and '-' placeholders."""
    headers = {name: i for i, name in enumerate(case.headers)}
    found = {}
    for key, names in _FIELDS.items():
        values = [
            f"nullif(nullif(trim({case.column(headers[name])}), ''), '-')"
            for name in names
            if name in headers
        ]
        if values:
            found[key] = "coalesce(" + ", ".join(values + ["''"]) + ")"
    return found


def _parsed_ctes(case):
    columns = _columns(case)
    if "title" not in columns:
        raise ValueError("Cette analyse ne contient pas de colonne RuleTitle")
    projections = ", ".join(columns.get(key, "''") + f" AS {key}" for key in _FIELDS)
    levels = (
        "CASE lower(lvl) "
        + " ".join(f"WHEN '{name}' THEN '{level}'" for name, level in _LEVEL_ALIASES.items())
        + " ELSE 'informational' END"
    )
    return f"""
WITH raw AS (
            SELECT __row_id AS rid, {projections} FROM events
        ), parsed AS (
            SELECT *, lower(title) AS title_key, lower(host) AS host_key,
                   lower(channel) AS channel_key, {levels} AS level_name,
                   CASE WHEN rule <> '' THEN 'id:' || lower(rule)
                        ELSE 'file:' || lower(rfile) END AS rule_key,
                   CASE WHEN isfinite(try_cast(stamp AS TIMESTAMPTZ))
                        THEN try_cast(stamp AS TIMESTAMPTZ) END AS ts
            FROM raw
        )
    """


def group_alerts_sql(
    case, gap_seconds=GAP_SECONDS, incident_window=INCIDENT_WINDOW_SECONDS, *, source_identity=""
):
    """The same grouping as ``group_alerts``, done by DuckDB.

    A window function assigns each alert its run. Undated alerts are partitioned
    separately, and aggregate samples are bounded to MAX_SAMPLES inside DuckDB.
    Distinct EventIDs and rule metadata are collected over the whole run, not only
    the sampled rows. The caller holds the case's operation lock.
    """
    parsed_ctes = _parsed_ctes(case)
    gap = int(gap_seconds)
    # Keep the normalized group identity independent of the spelling of the first
    # record, and preserve that record's displayed values for the analyst.
    partition = "title_key, host_key, channel_key, level_name, rule_key, ts IS NULL"
    order = "ts, rid"
    representative = "struct_pack(ts := coalesce(ts, TIMESTAMPTZ 'infinity'), rid := rid)"
    fields = ("title", "host", "channel", "rule", "rfile", "det")
    reps = ", ".join(f"arg_min(nullif({field}, ''), {representative})" for field in fields)
    query = f"""
        {parsed_ctes}, marked AS (
            SELECT *,
                   CASE WHEN row_number() OVER w = 1 THEN 1
                        WHEN ts - lag(ts) OVER w > {gap} * INTERVAL '1 second' THEN 1
                        ELSE 0 END AS starts
            FROM parsed WINDOW w AS (PARTITION BY {partition} ORDER BY {order})
        ), numbered AS (
            SELECT *, sum(starts) OVER (PARTITION BY {partition} ORDER BY {order}
                                        ROWS UNBOUNDED PRECEDING) AS burst
            FROM marked
        )
        SELECT title_key, host_key, channel_key, level_name, rule_key,
               min(ts), max(ts), count(*),
               list(DISTINCT eid), list(DISTINCT tac), list(DISTINCT tech),
               {reps}, arg_min(rid, {representative}, {MAX_SAMPLES})
        FROM numbered GROUP BY {partition}, burst
    """
    groups = []
    for record in case.db.execute(query).fetchall():
        identity = record[:5]
        start, end = (stamp.astimezone(UTC) if stamp is not None else None for stamp in record[5:7])
        (
            count,
            eids,
            tactics,
            techniques,
            title,
            host,
            channel,
            rule,
            rule_file,
            details,
            samples,
        ) = record[7:]
        groups.append(
            Group(
                key=_key(identity, start, source_identity),
                title=title or "(untitled rule)",
                level=identity[3],
                host=host or "",
                channel=channel or "",
                event_ids=_tokens(eids),
                tactics=" ¦ ".join(_tokens(tactics)),
                techniques=" ¦ ".join(_tokens(techniques)),
                rule_id=rule or "",
                rule_file=rule_file or "",
                start=start,
                end=end,
                count=int(count),
                samples=[int(value) for value in samples],
                details=details or "",
                _group_identity=identity,
            )
        )
    groups.sort(key=lambda item: (item.span(), -item.severity, item.title.casefold(), item.key))
    return groups, _incidents(groups, incident_window)


def _member_predicate(identity, start, end):
    where = "title_key=? AND host_key=? AND channel_key=? AND level_name=? AND rule_key=?"
    args = list(identity)
    if start is None:
        where += " AND ts IS NULL"
    else:
        where += " AND ts BETWEEN ? AND ?"
        args.extend((start, end))
    return where, args


def finding_filter(case, group):
    """Compact structured exact scope for a fresh SQL finding, even a large one."""
    from fireblade.core.models import Filter

    if group._group_identity is None:
        raise ValueError("An exact SQL finding is required")
    value = json.dumps(
        {
            "identity": group._group_identity,
            "start": group.start.isoformat() if group.start else None,
            "end": group.end.isoformat() if group.end else None,
            "count": group.count,
            "sha256": case.info.get("sha256"),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    finding_member_condition(case, value)
    return Filter(-1, "finding_members", value)


def finding_member_condition(case, value):
    """Compile only the bounded, typed member identity, never SQL from a filter."""
    if not isinstance(value, str) or len(value) > 16384:
        raise ValueError("Invalid finding scope")
    payload = json.loads(value)
    if (
        not isinstance(payload, dict)
        or set(payload) != {"identity", "start", "end", "count", "sha256"}
        or payload["sha256"] != case.info.get("sha256")
        or not isinstance(payload["sha256"], str)
        or not payload["sha256"]
        or type(payload["count"]) is not int
        or not 1 <= payload["count"] <= case.info.get("rows", 0)
    ):
        raise ValueError("The finding scope no longer matches the analysis; refresh the findings")
    identity = payload["identity"]
    if (
        not isinstance(identity, list)
        or len(identity) != 5
        or any(not isinstance(field, str) for field in identity)
        or identity[3] not in LEVELS
    ):
        raise ValueError("Invalid finding scope")
    start, end = payload["start"], payload["end"]
    if start is not None or end is not None:
        if not isinstance(start, str) or not isinstance(end, str):
            raise ValueError("Invalid finding time range")
        start, end = instant(start), instant(end)
        if start is None or end is None or start > end:
            raise ValueError("Invalid finding time range")
    where, args = _member_predicate(identity, start, end)
    # A stale group must never silently broaden to a different population.
    # Validate its count against the same source rows, independent of other
    # current grid filters and of the sampled rows used for previews.
    sql = (
        "events.__row_id IN ("
        + _parsed_ctes(case)
        + f", members AS (SELECT rid FROM parsed WHERE {where}) "
        + "SELECT rid FROM members WHERE (SELECT count(*) FROM members)=?)"
    )
    return sql, [*args, payload["count"]]


def finding_rows(case, group, *, limit):
    """Read a bounded, exact group membership from the same SQL grouping population.

    The group must come from this case's current SQL grouping. The caller holds
    its operation lock and resolves the stable finding key again before using it.
    Refuse oversized or changed populations; never silently return sample rows.
    """
    if type(limit) is not int or limit < 1 or group.count > limit:
        raise ValueError("The finding exceeds the row selection limit")
    if group._group_identity is None:
        raise ValueError("An exact SQL finding is required")
    where, args = _member_predicate(group._group_identity, group.start, group.end)
    rows = case.db.execute(
        _parsed_ctes(case) + f" SELECT rid FROM parsed WHERE {where} ORDER BY ts,rid LIMIT ?",
        [*args, group.count + 1],
    ).fetchall()
    if len(rows) != group.count:
        raise ValueError("The finding population changed; refresh the findings")
    return [int(row[0]) for row in rows]
