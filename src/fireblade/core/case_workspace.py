"""The operational record of a case: client, machines, actions, IOCs and graph tags.

``case.json`` is the catalogue manifest and stays small: it is read for every
listing, validated strictly and versioned by history. The work an analyst does
*during* an engagement — who owes what, which machine is being analysed for which
client, which indicator was confirmed, which node of the attack graph carries the
"persistence" tag — belongs to a separate file, written far more often and never
needed to draw the catalogue.

``<case>/workspace.json`` is that file. One format version, bounded sizes, an atomic
replace and a revision that refuses a stale overwrite: two windows on the same case
are already refused by the case lease, so the revision only has to catch a save built
from a copy the analyst has since left behind.

Every writer goes through :func:`save`; the helpers below are conveniences over the
same validated structure, not a second storage path.
"""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import RLock

from fireblade.core import graph_icons
from fireblade.core.ioc_hunt import KINDS as HUNT_KINDS
from fireblade.core.layout import write_json

FORMAT = "fireblade-workspace"
VERSION = 1
FILENAME = "workspace.json"
MAX_BYTES = 8 * 1024 * 1024
MEMORY_INDICATOR_DESCRIPTION_LIMIT = 8000
_MUTATION_LOCKS = tuple(RLock() for _ in range(64))

OWNERS = ("us", "client", "third_party", "vendor", "unassigned")
STATUSES = ("todo", "in_progress", "waiting_client", "waiting_us", "blocked", "done", "cancelled")
PRIORITIES = ("low", "medium", "high", "critical")
ENTITY_KINDS = ("machine", "account", "domain", "mailbox", "share")
ACTION_TYPES = (
    "collect",
    "analysis",
    "remediation",
    "coordination",
    "meeting",
    "report",
    "destruction",
    "legal",
    "other",
)
IOC_STATUSES = ("new", "confirmed", "benign", "unknown")
HUNT_IOC_KINDS = frozenset(HUNT_KINDS)
_OBSERVABLE_VALUE_KINDS = {
    "artifact-md5": "md5",
    "artifact-sha1": "sha1",
    "artifact-sha256": "sha256",
    "artifact-url": "url",
    "x509-certificate": "sha1",
}
STIX_IOC_KINDS = frozenset(
    {
        *_OBSERVABLE_VALUE_KINDS,
        "autonomous-system",
        "directory",
        "email-addr",
        "file-name",
        "file-path",
        "mac-addr",
        "mutex",
        "network-traffic",
        "process-cmdline",
        "process-cwd",
        "process-name",
        "software",
        "user-account",
        "windows-registry-key",
    }
)
CASE_IOC_KINDS = HUNT_IOC_KINDS | STIX_IOC_KINDS
_REGISTRY_ROOTS = {
    "hklm": "HKEY_LOCAL_MACHINE",
    "hkcu": "HKEY_CURRENT_USER",
    "hkcr": "HKEY_CLASSES_ROOT",
    "hku": "HKEY_USERS",
    "hkcc": "HKEY_CURRENT_CONFIG",
    "hkey_performance_data": "HKEY_PERFORMANCE_DATA",
    "hkey_performance_text": "HKEY_PERFORMANCE_TEXT",
    "hkey_performance_nlstext": "HKEY_PERFORMANCE_NLSTEXT",
    "hkey_dyn_data": "HKEY_DYN_DATA",
}
_MAIL_LOCAL = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*")
_MAC_ADDRESS = re.compile(
    r"(?:[A-Fa-f0-9]{12}|[A-Fa-f0-9]{2}([:-])(?:[A-Fa-f0-9]{2}\1){4}[A-Fa-f0-9]{2})"
)
HYPOTHESIS_VERDICTS = ("open", "supported", "refuted", "inconclusive")
EVIDENCE_STANCES = ("supports", "contradicts")
NODE_KINDS = ("host", "account", "technique", "stage", "ioc", "custom")
DIAGRAM_KINDS = (
    "attacker",
    "generic",
    "workstation",
    "server",
    "router",
    "switch",
    "firewall",
    "cloud",
    "database",
    "user",
    "storage",
    "document",
    "network",
    "zone",
    "laptop",
    "mobile",
    "access-point",
    "vpn",
    "load-balancer",
    "proxy",
    "endpoint",
    "identity",
    "mail",
    "printer",
    "sensor",
    "virtual-machine",
    "container",
    "internet",
    "subnet",
    "dns",
    "certificate",
    "file",
    "log",
    "alert",
    "process",
    "disk",
    "application",
    "repository",
    "custom",
)
DIAGRAM_ACCENTS = ("slate", "blue", "cyan", "green", "amber", "red", "purple")
DIAGRAM_ROUTES = ("straight", "orthogonal", "curved")
DIAGRAM_DIRECTIONS = ("forward", "both", "none")

LIMITS = dict(
    actions=2000,
    iocs=5000,
    entities=1000,
    nodes=2000,
    edges=4000,
    tags=20,
    tag_length=40,
    destruction=500,
)


def stamp():
    return datetime.now(UTC).isoformat()


def identifier():
    return uuid.uuid4().hex


def _text(value, field, maximum, *, allow_empty=False):
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    value = value.strip()
    if not value and not allow_empty:
        raise ValueError(f"{field} is required")
    if len(value) > maximum or "\0" in value:
        raise ValueError(f"{field} is limited to {maximum} characters on one line")
    return value


def _memory_indicator_description(value):
    if not isinstance(value, str) or len(value) > MEMORY_INDICATOR_DESCRIPTION_LIMIT:
        raise ValueError(
            f"Indicator description must be text of at most {MEMORY_INDICATOR_DESCRIPTION_LIMIT} characters."
        )
    if any(
        (ord(char) < 32 and char not in "\r\n\t")
        or ord(char) == 127
        or 0xD800 <= ord(char) <= 0xDFFF
        for char in value
    ):
        raise ValueError("Indicator description contains an invalid character.")
    return value.strip()


def _memory_ioc_origin(observation):
    origin = observation.get("memory") if isinstance(observation, dict) else None
    return origin if isinstance(origin, dict) else {}


def advance_indicator_stix_time(entry):
    """Give a changed description a distinct STIX revision at millisecond precision."""
    current = datetime.fromisoformat(stamp())
    try:
        previous = datetime.fromisoformat(entry.get("stix_modified") or entry.get("added"))
    except (TypeError, ValueError):
        pass  # Existing workspaces may not have an indicator timestamp.
    else:
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=UTC)
        current = max(current, previous + timedelta(milliseconds=1))
    entry["stix_modified"] = current.isoformat()
    return entry["stix_modified"]


def _choice(value, field, allowed):
    if value not in allowed:
        raise ValueError(f"{field} must be one of: " + ", ".join(allowed))
    return value


def observable_path(value):
    """Interpret a captured absolute path independently of the Host OS."""
    windows = PureWindowsPath(value)
    posix = PurePosixPath(value)
    if windows.is_absolute() or value.casefold().startswith(
        ("\\device\\", "\\??\\", "\\systemroot\\")
    ):
        path = windows
    elif posix.is_absolute():
        path = posix
    else:
        raise ValueError("An absolute Windows or POSIX path is required.")
    if ".." in path.parts:
        raise ValueError("Use a path without relative parent segments.")
    return path


def _registry_observable(value):
    for prefix, root in (
        ("\\registry\\machine", "HKEY_LOCAL_MACHINE"),
        ("\\registry\\user", "HKEY_USERS"),
    ):
        lowered = value.casefold()
        if lowered == prefix or lowered.startswith(prefix + "\\"):
            value = root + value[len(prefix) :]
            break
    root, separator, subkey = value.partition("\\")
    canonical = _REGISTRY_ROOTS.get(root.casefold())
    if canonical is None:
        canonical = next(
            (name for name in _REGISTRY_ROOTS.values() if name.casefold() == root.casefold()), None
        )
    if canonical is None or separator and any(not part for part in subkey.split("\\")):
        raise ValueError("A Windows registry key with a recognised hive is required.")
    return canonical + separator + subkey


def normalize_indicator(value, kind=None, label=""):
    """Validate explicitly declared STIX observables without changing automatic hunting."""
    from fireblade.core.ioc_hunt import Indicator, indicator, normalize_domain

    declared = (kind or "").strip().casefold()
    if declared.startswith("file-") and declared[5:] in {"md5", "sha1", "sha256", "sha512"}:
        declared = declared[5:]
    if declared not in STIX_IOC_KINDS:
        return indicator(value, declared, label)
    raw = _text(value, "Indicator value", 8192)
    label = _text(label, "Indicator label", 2000, allow_empty=True)
    if any(ord(char) < 32 or ord(char) == 127 for char in raw):
        raise ValueError("Indicator values cannot contain control characters.")
    if any(ord(char) < 32 and char not in "\t\r\n" for char in label):
        raise ValueError("Indicator label contains a control character.")
    normalized = raw
    if declared in _OBSERVABLE_VALUE_KINDS:
        normalized = indicator(raw, _OBSERVABLE_VALUE_KINDS[declared]).value
    elif declared == "mac-addr":
        if not _MAC_ADDRESS.fullmatch(raw):
            raise ValueError("A six-octet MAC address is required.")
        octets = raw.lower().replace(":", "").replace("-", "")
        normalized = ":".join(octets[index : index + 2] for index in range(0, 12, 2))
    elif declared == "windows-registry-key":
        normalized = _registry_observable(raw)
    elif declared in {"directory", "file-path", "process-cwd"}:
        path = observable_path(raw)
        if declared == "file-path" and (not path.name or raw.endswith(("/", "\\"))):
            raise ValueError("The absolute file path must include a filename.")
        normalized = str(path)
    elif declared in {"file-name", "process-name"}:
        if "/" in raw or "\\" in raw or raw in {".", ".."}:
            raise ValueError("Enter a filename without a directory path.")
    elif declared == "email-addr":
        local, _, domain = raw.rpartition("@")
        if not _MAIL_LOCAL.fullmatch(local) or len(local) > 64 or domain.startswith("*."):
            raise ValueError("A single email address is required.")
        normalized = f"{local}@{normalize_domain(domain)}"
        if len(normalized) > 254:
            raise ValueError("The email address exceeds its length limit.")
    elif declared in {"autonomous-system", "network-traffic"}:
        upper_bound = 2**32 - 1 if declared == "autonomous-system" else 65535
        number = raw.upper().removeprefix("AS") if declared == "autonomous-system" else raw
        if not re.fullmatch(r"[0-9]{1,10}", number) or int(number) > upper_bound:
            raise ValueError(f"The indicator requires an integer from 0 to {upper_bound}.")
        normalized = str(int(number))
    return Indicator(declared, normalized, raw, label)


def _date(value, field):
    if value in (None, ""):
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError(f"{field} must be an ISO date")
    try:
        datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO date") from exc
    return value


def _tags(value):
    if value in (None, ""):
        return []
    if not isinstance(value, list) or len(value) > LIMITS["tags"]:
        raise ValueError(f"At most {LIMITS['tags']} tags are allowed")
    result = []
    for item in value:
        tag = _text(item, "Tag", LIMITS["tag_length"])
        if tag.casefold() not in [existing.casefold() for existing in result]:
            result.append(tag)
    return result


def hypothesis_fields(payload):
    question = _text(payload.get("question"), "Hypothesis", 300)
    notes = _text(payload.get("notes", ""), "Hypothesis notes", 4000, allow_empty=True)
    verdict = _choice(payload.get("verdict", "open"), "Hypothesis verdict", HYPOTHESIS_VERDICTS)
    checks, links = payload.get("checks", []), payload.get("links", [])
    if not isinstance(checks, list) or len(checks) > 50:
        raise ValueError("A hypothesis can have up to 50 checks.")
    if not isinstance(links, list) or len(links) > 100:
        raise ValueError("A hypothesis can link up to 100 observations.")
    checked, evidence, events = [], [], set()
    for check in checks:
        if not isinstance(check, dict) or type(check.get("done")) is not bool:
            raise ValueError("Invalid hypothesis check.")
        checked.append({"text": _text(check.get("text"), "Check", 300), "done": check["done"]})
    for link in links:
        if not isinstance(link, dict):
            raise ValueError("Invalid hypothesis evidence.")
        event = _key({"id": link.get("event")})
        if event in events:
            raise ValueError("An observation can only be linked once to a hypothesis.")
        events.add(event)
        evidence.append(
            {
                "event": event,
                "stance": _choice(link.get("stance"), "Evidence stance", EVIDENCE_STANCES),
            }
        )
    return {
        "question": question,
        "notes": notes,
        "verdict": verdict,
        "checks": checked,
        "links": evidence,
    }


def _diagram_component_ids(components):
    if not isinstance(components, list) or len(components) > graph_icons.MAX_COMPONENTS:
        raise ValueError("A case can have up to 64 custom graph components.")
    ids, names = set(), set()
    total = 0
    for item in components:
        if not isinstance(item, dict) or set(item) != {"id", "name", "image"}:
            raise ValueError("Invalid custom graph component.")
        key = _key(item)
        if key in ids:
            raise ValueError("Duplicate custom graph component identifier.")
        ids.add(key)
        name = _text(item["name"], "Component name", 80)
        if name != item["name"]:
            raise ValueError("Invalid custom graph component name.")
        if name.casefold() in names:
            raise ValueError("A custom component already uses this name. Choose a different name.")
        names.add(name.casefold())
        graph_icons.validate_stored(item["image"])
        total += len(item["image"])
        if total > graph_icons.MAX_LIBRARY_BYTES:
            raise ValueError("Custom graph component images in a case are limited to 2 MiB.")
    return ids


def _diagram_node_style(node, component_ids):
    style = {}
    if "kind" in node:
        style["kind"] = _choice(node["kind"], "Node kind", DIAGRAM_KINDS)
    if style.get("kind") == "custom":
        key = _key({"id": node.get("component_id")})
        if key not in component_ids:
            raise ValueError("This custom component is missing from this case.")
        style["component_id"] = key
    elif "component_id" in node:
        raise ValueError("Only a custom node can reference a custom component.")
    if "accent" in node:
        style["accent"] = _choice(node["accent"], "Node accent", DIAGRAM_ACCENTS)
    if "details" in node:
        style["details"] = _text(node["details"], "Node details", 500, allow_empty=True)
    for field, minimum, maximum in (("width", 160, 2200), ("height", 100, 1800)):
        if field not in node:
            continue
        if style.get("kind") != "zone":
            raise ValueError(f"Only a zone can have a {field}.")
        size = node[field]
        if type(size) is not int or not minimum <= size <= maximum:
            raise ValueError(f"Zone {field} must be an integer between {minimum} and {maximum}.")
        style[field] = size
    return style


def diagram_fields(payload, component_ids=()):
    """Normalize an authored diagram; references point to original rows across case layouts."""
    name = _text(payload.get("name"), "Graph name", 120)
    nodes, edges = payload.get("nodes"), payload.get("edges")
    if not isinstance(nodes, list) or len(nodes) > 250:
        raise ValueError("A diagram can have up to 250 nodes.")
    if not isinstance(edges, list) or len(edges) > 500:
        raise ValueError("A diagram can have up to 500 connections.")
    points, links, keys, pairs = [], [], set(), set()
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError("Invalid diagram node.")
        key = _key(node)
        if key in keys:
            raise ValueError("Duplicate diagram node.")
        keys.add(key)
        point = {"id": key, "label": _text(node.get("label"), "Node name", 200)}
        for axis in ("x", "y"):
            coordinate = node.get(axis)
            if type(coordinate) is not int or not 0 <= coordinate <= 8000:
                raise ValueError("Node coordinates must be between 0 and 8000.")
            point[axis] = coordinate
        if (reference := node.get("reference")) is not None:
            if (
                not isinstance(reference, dict)
                or type(reference.get("line")) is not int
                or not 1 <= reference["line"] < 2**63
            ):
                raise ValueError("Invalid diagram source row.")
            point["reference"] = {
                "record": _text(reference.get("record"), "Source record", 4096),
                "line": reference["line"],
            }
            if reference.get("unavailable") is True:
                point["reference"]["unavailable"] = True
        point.update(_diagram_node_style(node, component_ids))
        points.append(point)
    for edge in edges:
        if not isinstance(edge, dict):
            raise ValueError("Invalid diagram connection.")
        source, target = edge.get("source"), edge.get("target")
        if (
            not all(isinstance(key, str) and key in keys for key in (source, target))
            or source == target
        ):
            raise ValueError("Connect two different nodes in this graph.")
        if (source, target) in pairs:
            raise ValueError("This connection already exists.")
        pairs.add((source, target))
        link = dict(
            source=source,
            target=target,
            label=_text(edge.get("label", ""), "Relationship label", 120, allow_empty=True),
        )
        for field, choices in (
            ("route", DIAGRAM_ROUTES),
            ("direction", DIAGRAM_DIRECTIONS),
            ("accent", DIAGRAM_ACCENTS),
        ):
            if field in edge:
                link[field] = _choice(edge[field], f"Connection {field}", choices)
        if "dashed" in edge:
            if type(edge["dashed"]) is not bool:
                raise ValueError("Dashed must be true or false.")
            link["dashed"] = edge["dashed"]
        links.append(link)
    return dict(name=name, nodes=points, edges=links)


def empty(revision=None):
    """A fresh, valid workspace for one case."""
    return dict(
        format=FORMAT,
        version=VERSION,
        revision=revision or identifier(),
        updated=stamp(),
        client=dict(name="", reference="", sector="", contact=""),
        engagement=dict(contract="", lead="", start=None, end=None, notes=""),
        entities=[],
        actions=[],
        iocs=[],
        tags=[],
        graph=dict(nodes=[], edges=[]),
        destruction=[],
    )


def data_folder(folder):
    """Where the case's operational files live.

    A case imported from a portable archive keeps what it did not know how to place under
    ``case-extra/`` (that is the archive's documented layout, and the test suite asserts
    it). The workspace must be read and written there rather than at the top level, or a
    portable case would reopen with its actions and indicators apparently gone.
    """
    folder = Path(folder)
    extra = folder / "case-extra"
    if (
        not (folder / FILENAME).exists()
        and extra.is_dir()
        and not extra.is_symlink()
        and (extra / FILENAME).exists()
    ):
        return extra
    return folder


def path_of(folder):
    return data_folder(folder) / FILENAME


def load(folder):
    """The workspace of a case, or a fresh one when the case has never had one.

    A missing file is not an error: the analyst may have opened a case created by an
    earlier version. A *corrupt* file is an error, because silently starting from an
    empty workspace would hide the actions already recorded.
    """
    path = path_of(folder)
    if not path.exists():
        return empty()
    if path.is_symlink():
        raise ValueError("The case workspace file is a link")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("The case workspace is limited to 8 MiB")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("The case workspace cannot be read: " + str(exc)) from exc
    validate(data)
    return data


def validate(data):
    if not isinstance(data, dict):
        raise ValueError("Invalid case workspace")
    if data.get("format") != FORMAT or data.get("version") != VERSION:
        raise ValueError("Invalid case workspace format")
    if not isinstance(data.get("revision"), str) or not re.fullmatch(
        r"[0-9a-f]{32}", data["revision"]
    ):
        raise ValueError("Invalid case workspace revision")
    if not isinstance(data.get("updated"), str) or len(data["updated"]) > 50:
        raise ValueError("Invalid case workspace date")
    datetime.fromisoformat(data["updated"])

    from fireblade.core.artifact_checklist import validate as validate_reviews

    validate_reviews(data.get("artifact_reviews", {}))
    if "case_information" in data:
        info = data["case_information"]
        if not isinstance(info, dict):
            raise ValueError("Invalid case information.")
        _text(info.get("analyst", ""), "Analyst", 200, allow_empty=True)
        descriptions = info.get("descriptions", {})
        if not isinstance(descriptions, dict):
            raise ValueError("Invalid archive descriptions.")
        for key, value in descriptions.items():
            if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
                raise ValueError("Invalid archive receipt identifier.")
            _text(value, "Archive description", 4000, allow_empty=True)
    hypotheses = data.get("hypotheses", [])
    if not isinstance(hypotheses, list) or len(hypotheses) > 200:
        raise ValueError("A case can have up to 200 hypotheses.")
    ids = set()
    for hypothesis in hypotheses:
        if not isinstance(hypothesis, dict):
            raise ValueError("Invalid hypothesis.")
        key = _key(hypothesis)
        if key in ids:
            raise ValueError("Duplicate hypothesis identifier.")
        ids.add(key)
        _key({"id": hypothesis.get("revision")})
        _date(hypothesis.get("updated"), "Hypothesis updated")
        hypothesis_fields(hypothesis)

    component_ids = _diagram_component_ids(data.get("graph_components", []))
    diagrams = data.get("analyst_graphs", [])
    if not isinstance(diagrams, list) or len(diagrams) > 100:
        raise ValueError("A case can have up to 100 analyst graphs.")
    graph_ids = set()
    for diagram in diagrams:
        if not isinstance(diagram, dict) or _key(diagram) in graph_ids:
            raise ValueError("Invalid analyst graph identifier.")
        graph_ids.add(diagram["id"])
        _key({"id": diagram.get("revision")})
        diagram_fields(diagram, component_ids)

    marks = data.get("row_marks", {})
    if not isinstance(marks, dict):
        raise ValueError("Invalid row marks")
    for record, entries in marks.items():
        _text(record, "Source record", 4096)
        if not isinstance(entries, dict):
            raise ValueError("Invalid row marks")
        for row, mark in entries.items():
            if not re.fullmatch(r"[1-9][0-9]{0,18}", row) or not isinstance(mark, dict):
                raise ValueError("Invalid marked row")
            _text(mark.get("code"), "Mark code", 8)
            _text(mark.get("label"), "Mark label", 80)
            _text(mark.get("file"), "Source file", 4096, allow_empty=True)
            _text(mark.get("machine", ""), "Machine", 200, allow_empty=True)

    clocks = data.get("timeline_clocks", {})
    if not isinstance(clocks, dict) or len(clocks) > 10000:
        raise ValueError("Invalid timeline source clocks.")
    from fireblade.core.timestamps import source_timezone

    for source, choice in clocks.items():
        _text(source, "Clock source", 32768)
        if not isinstance(choice, dict):
            raise ValueError("Invalid timeline source clock.")
        _text(choice.get("column"), "Clock column", 32768)
        source_timezone(choice.get("timezone"))
        if choice.get("date_order", "auto") not in ("auto", "dmy", "mdy"):
            raise ValueError("Invalid source date order.")

    client = data.get("client")
    if not isinstance(client, dict):
        raise ValueError("Invalid client record")
    for field, maximum in (("name", 200), ("reference", 120), ("sector", 120), ("contact", 300)):
        _text(client.get(field, ""), "Client " + field, maximum, allow_empty=True)

    engagement = data.get("engagement")
    if not isinstance(engagement, dict):
        raise ValueError("Invalid engagement record")
    _text(engagement.get("contract", ""), "Engagement contract", 120, allow_empty=True)
    _text(engagement.get("lead", ""), "Engagement lead", 200, allow_empty=True)
    _text(engagement.get("notes", ""), "Engagement notes", 8000, allow_empty=True)
    _date(engagement.get("start"), "Engagement start")
    _date(engagement.get("end"), "Engagement end")

    entities = data.get("entities")
    if not isinstance(entities, list) or len(entities) > LIMITS["entities"]:
        raise ValueError("Invalid entity list")
    seen = set()
    for entry in entities:
        if not isinstance(entry, dict):
            raise ValueError("Invalid entity")
        key = _key(entry)
        if key in seen:
            raise ValueError("Duplicate entity identifier")
        seen.add(key)
        _choice(entry.get("kind"), "Entity kind", ENTITY_KINDS)
        _text(entry.get("label"), "Entity label", 200)
        for field, maximum in (("hostname", 200), ("ip", 200), ("os", 120), ("notes", 4000)):
            _text(entry.get(field, ""), "Entity " + field, maximum, allow_empty=True)
        _tags(entry.get("tags"))

    actions = data.get("actions")
    if not isinstance(actions, list) or len(actions) > LIMITS["actions"]:
        raise ValueError("Invalid action list")
    seen.clear()
    for entry in actions:
        if not isinstance(entry, dict):
            raise ValueError("Invalid action")
        key = _key(entry)
        if key in seen:
            raise ValueError("Duplicate action identifier")
        seen.add(key)
        _text(entry.get("title"), "Action title", 200)
        _text(entry.get("detail", ""), "Action detail", 8000, allow_empty=True)
        _choice(entry.get("owner"), "Action owner", OWNERS)
        _choice(entry.get("status"), "Action status", STATUSES)
        _choice(entry.get("priority"), "Action priority", PRIORITIES)
        _choice(entry.get("type", "other"), "Action type", ACTION_TYPES)
        _text(entry.get("intervenant", ""), "Action intervenant", 200, allow_empty=True)
        _date(entry.get("date"), "Action date")
        _date(entry.get("due"), "Action due date")
        for field, maximum in (("case", 32), ("machine", 200), ("reference", 120), ("closed", 50)):
            _text(entry.get(field, "") or "", "Action " + field, maximum, allow_empty=True)
        if "observation" in entry:
            _key({"id": entry["observation"]})
        _tags(entry.get("tags"))
        iocs = entry.get("iocs", [])
        if not isinstance(iocs, list) or len(iocs) > 500:
            raise ValueError("Invalid action indicators")

    iocs = data.get("iocs")
    if not isinstance(iocs, list) or len(iocs) > LIMITS["iocs"]:
        raise ValueError("Invalid indicator list")
    seen.clear()
    for entry in iocs:
        if not isinstance(entry, dict):
            raise ValueError("Invalid indicator")
        key = _key(entry)
        if key in seen:
            raise ValueError("Duplicate indicator identifier")
        seen.add(key)
        kind = entry.get("kind")
        if not isinstance(kind, str) or kind not in CASE_IOC_KINDS:
            raise ValueError("Indicator kind is not supported")
        _text(entry.get("value"), "Indicator value", 8192)
        if (
            kind in STIX_IOC_KINDS
            and normalize_indicator(entry["value"], kind).value != entry["value"]
        ):
            raise ValueError("The STIX indicator value is not canonical")
        _text(entry.get("label", ""), "Indicator label", 2000, allow_empty=True)
        _text(entry.get("source", ""), "Indicator source", 200, allow_empty=True)
        _choice(entry.get("status", "new"), "Indicator status", IOC_STATUSES)
        _tags(entry.get("tags"))
        if "stix_modified" in entry:
            _date(entry["stix_modified"], "Indicator STIX modification")
        observations = entry.get("observations", [])
        if isinstance(observations, list):
            for observation in observations:
                origin = _memory_ioc_origin(observation)
                if "description" in origin:
                    _memory_indicator_description(origin["description"])
                    _date(origin.get("description_modified"), "Indicator description date")

    graph = data.get("graph")
    if (
        not isinstance(graph, dict)
        or not isinstance(graph.get("nodes"), list)
        or not isinstance(graph.get("edges"), list)
    ):
        raise ValueError("Invalid attack graph")
    if len(graph["nodes"]) > LIMITS["nodes"] or len(graph["edges"]) > LIMITS["edges"]:
        raise ValueError("The attack graph is too large")
    node_ids = set()
    for node in graph["nodes"]:
        if not isinstance(node, dict):
            raise ValueError("Invalid graph node")
        node_id = _text(node.get("id"), "Graph node identifier", 200)
        if node_id in node_ids:
            raise ValueError("Duplicate graph node identifier")
        node_ids.add(node_id)
        _text(node.get("label"), "Graph node label", 200)
        _choice(node.get("kind"), "Graph node kind", NODE_KINDS)
        _tags(node.get("tags"))
        for field in ("x", "y"):
            value = node.get(field)
            if value is not None and (
                not isinstance(value, (int, float)) or not -100000 <= value <= 100000
            ):
                raise ValueError("Invalid graph node position")
    for edge in graph["edges"]:
        if (
            not isinstance(edge, dict)
            or not isinstance(edge.get("source"), str)
            or not isinstance(edge.get("target"), str)
        ):
            raise ValueError("Invalid graph edge")
        if edge["source"] not in node_ids or edge["target"] not in node_ids:
            raise ValueError("Graph edge refers to an unknown node")
        _text(edge.get("label", ""), "Graph edge label", 120, allow_empty=True)

    destruction = data.get("destruction")
    if not isinstance(destruction, list) or len(destruction) > LIMITS["destruction"]:
        raise ValueError("Invalid destruction record list")
    for entry in destruction:
        if not isinstance(entry, dict):
            raise ValueError("Invalid destruction record")
        _key(entry)
        _text(entry.get("method"), "Destruction method", 40)
        for field in ("started", "finished"):
            _date(entry.get(field), "Destruction " + field)
        if not isinstance(entry.get("files"), list):
            raise ValueError("Invalid destruction file list")
        _tags(entry.get("tags"))

    if (
        len(json.dumps(data, ensure_ascii=False).encode("utf-8", errors="backslashreplace"))
        > MAX_BYTES
    ):
        raise ValueError("The case workspace is limited to 8 MiB")


def _key(entry):
    value = entry.get("id")
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ValueError("Identifier must be 32 hexadecimal characters")
    return value


def _mutation_lock(folder):
    return _MUTATION_LOCKS[hash(path_of(folder).resolve()) % len(_MUTATION_LOCKS)]


def save(folder, data, expected_revision=None):
    """Validate, bump and atomically replace the workspace file."""
    with _mutation_lock(folder):
        data = json.loads(json.dumps(data))  # snapshot: callers keep their own copy
        if expected_revision is not None and (
            data.get("revision") != expected_revision
            or path_of(folder).exists()
            and load(folder)["revision"] != expected_revision
        ):
            raise ValueError("This case was changed elsewhere. Reopen it before saving.")
        data["revision"] = identifier()
        data["updated"] = stamp()
        validate(data)
        write_json(path_of(folder), data, max_bytes=MAX_BYTES)
        return data


def mutate(folder, change, expected_revision=None):
    """Read, apply ``change(data)``, validate and save in one step."""
    with _mutation_lock(folder):
        data = load(folder)
        if (
            expected_revision is not None
            and path_of(folder).exists()
            and data["revision"] != expected_revision
        ):
            raise ValueError("This case was changed elsewhere. Reopen it before saving.")
        change(data)
        return save(folder, data)


# ------------------------------------------------------------------ conveniences
def add_entity(folder, kind, label, **fields):
    entry = dict(
        id=identifier(),
        kind=_choice(kind, "Entity kind", ENTITY_KINDS),
        label=_text(label, "Entity label", 200),
        hostname="",
        ip="",
        os="",
        notes="",
        tags=[],
        created=stamp(),
    )
    entry.update(
        {
            key: value
            for key, value in fields.items()
            if key in ("hostname", "ip", "os", "notes", "tags")
        }
    )
    entry["tags"] = _tags(entry.get("tags"))

    def change(data):
        if len(data["entities"]) >= LIMITS["entities"]:
            raise ValueError("Too many entities in this case")
        data["entities"].append(entry)

    mutate(folder, change)
    return entry


def action_entry(title, **fields):
    """Build a validated action for a workspace mutation."""
    entry = dict(
        id=identifier(),
        title=_text(title, "Action title", 200),
        detail="",
        owner="us",
        status="todo",
        priority="medium",
        type="other",
        intervenant="",
        date=stamp()[:10],
        due=None,
        machine="",
        reference="",
        case="",
        tags=[],
        iocs=[],
        created=stamp(),
        updated=stamp(),
        closed=None,
    )
    allowed = {
        "detail",
        "owner",
        "status",
        "priority",
        "type",
        "intervenant",
        "date",
        "due",
        "machine",
        "reference",
        "observation",
        "case",
        "tags",
        "iocs",
    }
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError("Unknown action fields: " + ", ".join(sorted(unknown)))
    entry.update(fields)
    entry["owner"] = _choice(entry["owner"], "Action owner", OWNERS)
    entry["status"] = _choice(entry["status"], "Action status", STATUSES)
    entry["priority"] = _choice(entry["priority"], "Action priority", PRIORITIES)
    entry["type"] = _choice(entry.get("type", "other"), "Action type", ACTION_TYPES)
    entry["date"] = _date(entry.get("date") or stamp()[:10], "Action date")
    entry["due"] = _date(entry["due"], "Action due date")
    entry["tags"] = _tags(entry.get("tags"))
    if not isinstance(entry.get("iocs", []), list):
        raise ValueError("Action indicators must be a list")

    return entry


def add_action(folder, title, **fields):
    entry = action_entry(title, **fields)

    def change(data):
        if len(data["actions"]) >= LIMITS["actions"]:
            raise ValueError("Too many actions in this case")
        if "observation" in entry and not any(
            event["id"] == entry["observation"] for event in data.get("evidence_events", [])
        ):
            raise ValueError("The linked observation is unavailable in this case.")
        data["actions"].append(entry)

    mutate(folder, change)
    return entry


def update_action(folder, action_id, **fields):
    allowed = {
        "title",
        "detail",
        "owner",
        "status",
        "priority",
        "type",
        "intervenant",
        "date",
        "due",
        "machine",
        "reference",
        "tags",
        "iocs",
    }
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError("Unknown action fields: " + ", ".join(sorted(unknown)))

    def change(data):
        entry = next((item for item in data["actions"] if item["id"] == action_id), None)
        if entry is None:
            raise ValueError("This action no longer exists")
        if "status" in fields and fields["status"] != entry["status"]:
            entry["closed"] = stamp() if fields["status"] in ("done", "cancelled") else None
        entry.update(fields)
        entry["updated"] = stamp()

    return mutate(folder, change)


def remove_action(folder, action_id):
    def change(data):
        before = len(data["actions"])
        data["actions"][:] = [item for item in data["actions"] if item["id"] != action_id]
        if len(data["actions"]) == before:
            raise ValueError("This action no longer exists")

    return mutate(folder, change)


def add_ioc(folder, value, kind=None, label="", *, observation=None, **fields):
    """Track a native hunt indicator or an explicitly declared STIX observable."""
    parsed = normalize_indicator(value, kind, label)
    entry = dict(
        id=identifier(),
        kind=parsed.kind,
        value=parsed.value,
        raw=parsed.raw,
        label=parsed.label,
        source="",
        status="new",
        tags=[],
        machine="",
        case="",
        added=stamp(),
    )
    allowed = {"source", "status", "tags", "machine", "case", "label"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError("Unknown indicator fields: " + ", ".join(sorted(unknown)))
    entry.update(fields)
    _choice(entry["status"], "Indicator status", IOC_STATUSES)
    entry["tags"] = _tags(entry.get("tags"))
    origin = _memory_ioc_origin(observation)
    description = _memory_indicator_description(origin.get("description", ""))
    if "description" in origin:
        origin = {key: value for key, value in origin.items() if key != "description"}
        observation = {**observation, "memory": origin}

    def change(data):
        nonlocal entry
        existing = next(
            (
                item
                for item in data["iocs"]
                if (item["kind"], item["value"]) == (parsed.kind, parsed.value)
            ),
            None,
        )
        if existing is not None:
            if observation is None:
                raise ValueError("This indicator is already tracked in the case")
            entry = existing
        else:
            if len(data["iocs"]) >= LIMITS["iocs"]:
                raise ValueError("Too many indicators in this case")
            data["iocs"].append(entry)
        if observation is not None:
            observations = entry.setdefault("observations", [])
            identity = ("record", "line", "column")
            recorded = next(
                (
                    old
                    for old in observations
                    if all(old.get(key) == observation.get(key) for key in identity)
                ),
                None,
            )
            if recorded is None:
                if description:
                    origin["description"] = description
                    origin["description_modified"] = (
                        entry["added"] if existing is None else advance_indicator_stix_time(entry)
                    )
                observations.append(observation)
            elif description:
                previous = _memory_ioc_origin(recorded)
                if previous and previous.get("description") != description:
                    previous["description"] = description
                    previous["description_modified"] = advance_indicator_stix_time(entry)

    mutate(folder, change)
    return entry


def add_iocs(folder, values, source="", case="", *, label="", status="new", tags=None):
    """Track many indicators in one write.

    The interactive path saves after every indicator; a list of 50 000 would rewrite the
    workspace file 50 000 times. Here the whole batch is validated, then saved once.
    Existing indicators are skipped rather than refused, so a partially imported list can
    be re-imported without losing what already got in.
    """
    from fireblade.core.ioc_hunt import indicator

    _text(label, "Indicator label", 2000, allow_empty=True)
    _choice(status, "Indicator status", IOC_STATUSES)
    tags = _tags(tags)
    entries, skipped = [], 0
    seen = set()
    for value in values:
        try:
            parsed = indicator(value, label=label)
        except (ValueError, UnicodeError):
            skipped += 1
            continue
        key = (parsed.kind, parsed.value)
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        entries.append(
            dict(
                id=identifier(),
                kind=parsed.kind,
                value=parsed.value,
                raw=parsed.raw,
                label=parsed.label,
                source=source[:200],
                status=status,
                tags=tags,
                machine="",
                case=case,
                added=stamp(),
            )
        )
    with _mutation_lock(folder):
        data = load(folder)
        existing = {(item["kind"], item["value"]) for item in data["iocs"]}
        additions = [item for item in entries if (item["kind"], item["value"]) not in existing]
        skipped += len(entries) - len(additions)
        if additions:
            if len(data["iocs"]) + len(additions) > LIMITS["iocs"]:
                raise ValueError(f"At most {LIMITS['iocs']} indicators per case")
            data["iocs"].extend(additions)
            save(folder, data)
    return dict(added=len(additions), skipped=skipped)


def remove_ioc(folder, ioc_id):
    def change(data):
        before = len(data["iocs"])
        data["iocs"][:] = [item for item in data["iocs"] if item["id"] != ioc_id]
        if len(data["iocs"]) == before:
            raise ValueError("This indicator no longer exists")

    return mutate(folder, change)


def tag_node(folder, label, kind="custom", tags=(), position=None, node_id=None):
    """Add tags to a graph node, creating it when the identifier is new.

    ``node_id`` is the identifier the graph builder gives the node
    (``host:srv01``, ``technique:t1059-001``); without it a free node is created from
    the label, so an analyst can add a node the data does not carry.
    """
    label = _text(label, "Graph node label", 200)
    folded = unicodedata.normalize("NFC", label.casefold())
    slug = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")[:60]
    legacy_id = "custom-" + slug

    def change(data):
        nonlocal node_id
        if node_id is None:
            nodes = data["graph"]["nodes"]
            used = next((item for item in nodes if item["id"] == legacy_id), None)
            if (
                used is not None
                and unicodedata.normalize("NFC", used["label"].casefold()) == folded
            ):
                node_id = legacy_id  # Preserve the ID of an existing node with the same label.
            elif used is None and folded == slug and slug:
                node_id = legacy_id
            else:
                digest = sha256(folded.encode("utf-8", errors="surrogatepass")).hexdigest()[:16]
                node_id = legacy_id + "-" + digest
        node = next((item for item in data["graph"]["nodes"] if item["id"] == node_id), None)
        if node is None:
            if len(data["graph"]["nodes"]) >= LIMITS["nodes"]:
                raise ValueError("The attack graph is too large")
            node = dict(
                id=node_id,
                label=label,
                kind=_choice(kind, "Graph node kind", NODE_KINDS),
                tags=[],
            )
            if position:
                node["x"], node["y"] = position
            data["graph"]["nodes"].append(node)
        for tag in _tags(list(tags)):
            if tag.casefold() not in [existing.casefold() for existing in node["tags"]]:
                node["tags"].append(tag)

    mutate(folder, change)
    return node_id


def summary(data):
    """Counts the operations board shows without opening the case."""
    actions = data.get("actions", [])
    return dict(
        actions=len(actions),
        open_actions=sum(1 for item in actions if item["status"] not in ("done", "cancelled")),
        overdue=sum(
            1
            for item in actions
            if item["due"] and item["status"] not in ("done", "cancelled") and _overdue(item["due"])
        ),
        iocs=len(data.get("iocs", [])),
        entities=len(data.get("entities", [])),
        graph=len(data.get("graph", {}).get("nodes", [])),
        destroyed=sum(len(item.get("files", [])) for item in data.get("destruction", [])),
    )


def _overdue(value):
    try:
        due = datetime.fromisoformat(value)
    except ValueError:
        return False
    if due.tzinfo is None:
        due = due.replace(tzinfo=UTC)
    return due < datetime.now(UTC)


def collect(root):
    """Every case's workspace, for the cross-case board. Unreadable ones are reported."""
    from fireblade.core.investigations import InvestigationLibrary

    library = InvestigationLibrary(root)
    cases, errors = library.list()
    board = []
    for case in cases:
        folder = library.folder(case["id"])
        record = dict(
            case=case["id"],
            name=case["name"],
            status=case["status"],
            environment=case["environment"],
            workspace=None,
            error=None,
        )
        try:
            record["workspace"] = load(folder)
        except (OSError, ValueError) as exc:
            record["error"] = str(exc)
            errors.append(case["name"] + " : " + str(exc))
        board.append(record)
    return board, errors
