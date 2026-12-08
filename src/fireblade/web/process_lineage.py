"""Build process lineage from case-local creation records and explicit identities."""

import json
import re
from bisect import bisect_right
from collections import defaultdict, deque
from contextlib import closing, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import PureWindowsPath
from uuid import UUID
from xml.etree import ElementTree

from duckdb import Error as DuckDBError

from fireblade.core.engine import Case
from fireblade.core.sparse_union import PREFIX
from fireblade.core.timeline import utc_label
from fireblade.web import grid_review, lineage_context, lineage_text, row_tags, tracking
from fireblade.web.service import ServiceError

MAX_CREATION_ROWS = 8000
MAX_ACTIVITY_ROWS = 1000
MAX_PROCESSES = 64
MAX_ACTIVITY = 100
MAX_DEPTH = 12
MAX_PAYLOAD = 65536
HOST = (*row_tags.MACHINE, "machinename", "csname", "pscomputername")
DECLARED_HOST = ("declaredhost",)
PROVIDER = ("provider", "providername", "channel")
EVENT = ("eventid", "eventcode")
ACTION = ("actiontype", "eventtype")
GUID = ("processguid", "processuuid")
PARENT_GUID = ("parentprocessguid", "parentprocessuuid")
UNIQUE = ("processuniqueid",)
PARENT_UNIQUE = ("parentprocessuniqueid", "initiatingprocessuniqueid")
EVENT_DATA = ("payload", "eventdata")
HAYABUSA_DATA = ("details", "extrafieldinfo", "allfieldinfo")
PAYLOAD = (*EVENT_DATA, *HAYABUSA_DATA)
MAPPED = tuple(f"payloaddata{index}" for index in range(1, 7))
PACKED_FIELDS = (*PAYLOAD, *MAPPED)
IMAGE = (
    "image",
    "executablepath",
    "imagename",
    "newprocessname",
    "processname",
    "executable",
    "application",
    "filename",
)
PARENT_IMAGE = (
    "parentimage",
    "parentprocessname",
    "creatorprocessname",
    "initiatingprocessfilename",
)
PID = ("processid", "newprocessid", "pid", "initiatingprocessid")
PARENT_PID = (
    "parentpid",
    "parentprocessid",
    "creatorprocessid",
    "creatorprocesspid",
    "initiatingprocessid",
)
COMMAND = ("commandline", "processcommandline", "scriptblocktext", "initiatingprocesscommandline")
DETAIL = (
    "remoteip",
    "destinationip",
    "targetfilename",
    "filepath",
    "filename",
    "queryname",
    "targetobject",
    "message",
)
FILE = ("firebladeevtxsource", "sourcefile", "sourcefilename")
SYSMON = ("microsoft-windows-sysmon", "microsoft-windows-sysmon/operational", "sysmon")
SYSMON_ACTIVITY = {
    "3",
    "5",
    "7",
    "11",
    "12",
    "13",
    "14",
    "15",
    "17",
    "18",
    "22",
    "23",
    "24",
    "25",
    "26",
    "27",
    "28",
    "29",
}
SECURITY = ("microsoft-windows-security-auditing", "security", "sec")
CREATE_ACTIONS = ("processcreated", "processcreation")
END_ACTIONS = ("processterminated", "processexited")
EVENT_CLOCK = (
    "utctime",
    "timestamputc",
    "timecreatedutc",
    "eventtimeutc",
    "timestamp",
    "timecreated",
    "eventtime",
    "eventtimestamp",
    "timegenerated",
    "datetime",
    "dateandtime",
)
SNAPSHOT_CLOCK = ("capturetimeutc", "collectiontimeutc", "capturetime", "collectiontime")
START_CLOCK = ("creationdate", "processcreationtime", "starttimeutc", "starttime")
STRUCTURED = {
    *lineage_context.CONTEXT_FIELDS,
    *SNAPSHOT_CLOCK,
    *START_CLOCK,
    "epid",
    *HOST,
    *DECLARED_HOST,
    *PROVIDER,
    *EVENT,
    *ACTION,
    *GUID,
    *PARENT_GUID,
    *UNIQUE,
    *PARENT_UNIQUE,
    *PAYLOAD,
    *IMAGE,
    *PARENT_IMAGE,
    *PID,
    *PARENT_PID,
    *COMMAND,
    *DETAIL,
    *FILE,
    *EVENT_CLOCK,
    "deviceid",
    "ruletitle",
    "recordid",
    "parentcommandline",
    "parentprocesscommandline",
    "proc",
    "process",
    "parent",
    "ppid",
    "command",
    "recordnumber",
    "eventrecordid",
    "chunknumber",
    "mapdescription",
    "threadid",
    "executableinfo",
    *MAPPED,
}
UNKNOWN_HOSTS = {"", "-", "?", "unknown", "n/a", "none", "null", "localhost"}
UNKNOWN_IDENTITIES = UNKNOWN_HOSTS | {
    "na",
    "undefined",
    "unspecified",
    "missing",
    "not_available",
    "not-available",
}
HEX_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
DEVICE_KEY = re.compile(r"[a-z0-9][a-z0-9._:-]{0,159}\Z")
FIELD_SPELLING = re.compile(r"[a-zA-Z0-9]+(?:[ _-][a-zA-Z0-9]+)*\Z")
EVENT_NAMESPACE = "{http://schemas.microsoft.com/win/2004/08/events/event}"


def request_options(payload):
    if "reference" in payload:
        reference = payload["reference"]
        if (
            not isinstance(reference, dict)
            or not isinstance(reference.get("record"), str)
            or not 1 <= len(reference["record"]) <= 4096
            or type(reference.get("line")) is not int
            or not 1 <= reference["line"] < 2**63
        ):
            raise ServiceError("Choose a valid source record for process lineage.")
        return {"reference": reference}
    analysis, row = payload.get("analysis"), payload.get("row_id")
    if type(analysis) is not int or analysis < 0 or type(row) is not int or not 1 <= row < 2**63:
        raise ServiceError("Choose an analysis and a valid row for process lineage.")
    return {"analysis": analysis, "row_id": row}


# Only known producer paths carry event semantics. In particular System.Execution
# identifies the logging process and UserData can contain arbitrary payloads.
SYSTEM_PATHS = {
    "computer": "computer",
    "channel": "channel",
    "eventid": "eventid",
    "eventid.#text": "eventid",
    "provider": "provider",
    "provider.name": "provider",
    "provider.@name": "provider",
    "provider_attributes.name": "provider",
    "timecreated.@systemtime": "timecreatedutc",
    "timecreated.systemtime": "timecreatedutc",
    "timecreated_attributes.systemtime": "timecreatedutc",
}
EXPORT_PATHS = {
    "Hôte".casefold(): "host",
    "Hôte déclaré".casefold(): "declaredhost",
    "horodatage": "timestamp",
    "commande": "command",
    "processus": "process",
    "winlog.computer_name": "computer",
    "winlog.channel": "channel",
    "winlog.event_id": "eventid",
    "winlog.provider_name": "provider",
    "event.code": "eventcode",
    "@timestamp": "timestamp",
    "host.name": "hostname",
    "process.pid": "processid",
    "process.name": "processname",
    "process.executable": "image",
    "process.command_line": "commandline",
    "process.parent.pid": "parentprocessid",
    "process.parent.executable": "parentimage",
    "process.parent.name": "parentprocessname",
    "process.parent.command_line": "parentcommandline",
}
HAYABUSA_ALIASES = {
    "proc": "image",
    "parentproc": "parentimage",
    "pguid": "processguid",
    "parentpguid": "parentprocessguid",
    "processguid": "processguid",
    "ppid": "parentprocessid",
    "parentpid": "parentprocessid",
    "cmdline": "commandline",
    "cmd": "commandline",
    "parentcmdline": "parentcommandline",
}
EVENT_FIELDS = {
    *GUID,
    *PARENT_GUID,
    *IMAGE,
    *PARENT_IMAGE,
    *PID,
    *PARENT_PID,
    *COMMAND,
    *DETAIL,
    "parentcommandline",
    "parentprocesscommandline",
    "utctime",
}
ARRAY_FIELD = re.compile(r"(?:event\.)?eventdata\.data\[(\d{1,3})]\.(@?name|#text|value)", re.I)


def _simple_field(name):
    if FIELD_SPELLING.fullmatch(name):
        return re.sub(r"[ _-]", "", name).casefold()
    return ""


def _hayabusa_field(name):
    key = _simple_field(name.strip())
    key = HAYABUSA_ALIASES.get(key, key)
    return key if key in EVENT_FIELDS else ""


def _field(name):
    name = name.strip().casefold()
    if name in EXPORT_PATHS:
        return EXPORT_PATHS[name]
    parts = name.removeprefix("event.")
    if parts.startswith("system."):
        return SYSTEM_PATHS.get(parts[7:], "")
    for prefix in ("eventdata.", "winlog.event_data."):
        if parts.startswith(prefix):
            key = _simple_field(parts[len(prefix) :])
            return key if key in EVENT_FIELDS or key in lineage_context.CONTEXT_FIELDS else ""
    parent, dot, child = name.partition(".")
    if dot and parent in HAYABUSA_DATA and (key := _hayabusa_field(child)):
        return "hayabusa." + key
    return _simple_field(name)


def _named_values(items):
    values = defaultdict(list)
    for column, value in items:
        if (
            column in STRUCTURED or column == "_raw_key" or column.startswith("hayabusa.")
        ) and isinstance(value, (str, int)):
            value = str(value).strip()
            if value and len(value) <= (
                MAX_PAYLOAD if column in (*PAYLOAD, "taskcontent", "taskcontentnew") else 4096
            ):
                values[column].append(value)
    return values


def _first(values, *fields):
    return next((values[field][0] for field in fields if values.get(field)), "")


def _unique(values, fields, normalize=str.casefold):
    return {
        key: raw
        for field in fields
        for raw in values.get(field, ())
        if (key := normalize(raw)) not in (None, "")
    }


def _guid(text):
    try:
        value = UUID(text)
    except ValueError:
        return ""
    return str(value) if value.int else ""


def _device_key(text):
    value = text.casefold()
    # Endpoint lifetime identifiers may be opaque. An absence marker, though,
    # is not an identity and must never connect two independent records.
    if value in UNKNOWN_IDENTITIES or not DEVICE_KEY.fullmatch(value) or not value.strip("0-"):
        return ""
    return value


def _provider(value):
    value = value.casefold()
    if value in SYSMON:
        return "sysmon"
    if value in SECURITY:
        return "security"
    return value


def _pid(value):
    if re.fullmatch(r"[0-9]{1,14}", value):
        return int(value)
    if re.fullmatch(r"0[xX][0-9a-fA-F]{1,12}", value):
        return int(value, 16)
    return None


def _image(value):
    return PureWindowsPath(value.strip('"')).name.casefold()


class DuplicateEvidenceKey(ValueError):
    """An event payload offers competing values for a single structured key."""


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateEvidenceKey(key)
        result[key] = value
    return result


def _payload_items(text, field):
    """Read named EventData fields from an event export. Free text remains unstructured."""
    if not text:
        return []
    if text.startswith("<") and "<!" not in text:
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError:
            return []
        tag = root.tag.removeprefix(EVENT_NAMESPACE)
        event_data = (
            [child for child in root if child.tag.removeprefix(EVENT_NAMESPACE) == "EventData"]
            if tag == "Event"
            else [root]
            if tag == "EventData"
            else []
        )
        return [
            (_simple_field(node.attrib["Name"]), node.text)
            for container in event_data
            for node in container
            if node.tag.removeprefix(EVENT_NAMESPACE) == "Data" and "Name" in node.attrib
        ]
    try:
        event = json.loads(text, object_pairs_hook=_unique_json_object)
    except DuplicateEvidenceKey:
        raise
    except (ValueError, RecursionError):
        return []
    if not isinstance(event, dict):
        return []
    event = event.get("Event", event)
    data = (
        event.get("EventData", event if field == "eventdata" else None)
        if isinstance(event, dict)
        else None
    )
    entries = data.get("Data", data) if isinstance(data, dict) else None
    if not isinstance(entries, (dict, list)):
        return []
    if isinstance(entries, dict):
        entries = [entries] if "@Name" in entries else entries.items()
    if isinstance(entries, list):
        entries = (
            (item.get("@Name", item.get("Name", "")), item.get("#text", item.get("Value")))
            for item in entries
            if isinstance(item, dict)
        )
    return [
        (_simple_field(name), value) for name, value in (entries or ()) if isinstance(name, str)
    ]


# The bundled producers define fixed maps for these positions. Display-only
# descriptions from other templates never supply a process lifetime identity.
HAYABUSA_SYSMON_START = (
    "cmdline",
    "proc",
    "user",
    "parentcmdline",
    "lid",
    "lguid",
    "pid",
    "pguid",
    "parentpid",
    "parentpguid",
    "description",
    "product",
    "company",
    "hashes",
)


def _mapped_fields(values, event):
    """The EvtxECmd ProcessId column is System.Execution.ProcessID, not EventData."""
    values.pop("processid", None)
    if event == "1":
        for field, prefix, pid_field, guid_field in (
            ("payloaddata1", "Process", "processid", "processguid"),
            ("payloaddata5", "ParentProcess", "parentprocessid", "parentprocessguid"),
        ):
            for text in values.get(field, ()):
                match = re.fullmatch(
                    rf"{prefix}ID: ([0-9a-fx]+), {prefix}GUID: ([{{}}a-f0-9-]+)", text, re.I
                )
                if match and _pid(match[1]) is not None and _guid(match[2]):
                    values[pid_field].append(match[1])
                    values[guid_field].append(match[2])
        labels = (
            ("payloaddata4", "ParentProcess: ", "parentimage"),
            ("payloaddata6", "ParentCommandLine: ", "parentcommandline"),
        )
    elif event == "4688":
        labels = (
            ("payloaddata1", "Parent process: ", "parentprocessname"),
            ("payloaddata2", "PID: ", "newprocessid"),
            ("payloaddata3", "Parent PID: ", "processid"),
        )
    else:
        labels = ()
    for source, prefix, target in labels:
        for text in values.get(source, ()):
            if text.startswith(prefix) and (value := text[len(prefix) :].strip()):
                values[target].append(value)


def _event_fields(values, hayabusa, sysmon_start):
    """Expand named structures; custom formatted descriptions remain display-only."""
    displayed = defaultdict(list)
    for field in EVENT_DATA:
        for raw in values.get(field, ()):
            for name, items in _named_values(_payload_items(raw, field)).items():
                if name in EVENT_FIELDS:
                    values[name].extend(items)
    if hayabusa:
        for name in EVENT_FIELDS:
            values[name].extend(values.get("hayabusa." + name, ()))
        for field in HAYABUSA_DATA:
            for raw in values.get(field, ()):
                if raw.startswith("{"):
                    try:
                        obj = json.loads(raw, object_pairs_hook=_unique_json_object)
                    except (ValueError, RecursionError) as error:
                        if isinstance(error, DuplicateEvidenceKey):
                            raise
                        continue
                    if isinstance(obj, dict):
                        for name, items in _named_values(
                            (_hayabusa_field(k), v) for k, v in obj.items()
                        ).items():
                            values[name].extend(items)
                else:
                    parts = [part.partition(": ") for part in raw.split(" ¦ ")]
                    fixed_map = (
                        field == "details"
                        and sysmon_start
                        and tuple(key.casefold() for key, _, _ in parts) == HAYABUSA_SYSMON_START
                        and all(sep for _, sep, _ in parts)
                    )
                    target = values if fixed_map else displayed
                    for key, sep, value in parts:
                        name = _hayabusa_field(key)
                        if sep and name and value.strip() not in ("", "-") and len(value) <= 4096:
                            target[name].append(value.strip())
    return displayed


def _recorded_time(text, *, utc_named):
    if cim := re.fullmatch(
        r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})\.(\d{6})([+-])(\d{3})", text
    ):
        year, month, day, hour, minute, second, micros, sign, offset = cim.groups()
        hours, minutes = divmod(int(offset), 60)
        text = (
            f"{year}-{month}-{day}T{hour}:{minute}:{second}.{micros}{sign}{hours:02}:{minutes:02}"
        )
    when = tracking.event_time(text)
    if when is None or len(text) <= 10 or (when.tzinfo is None and not utc_named):
        return None
    try:
        delta = when.replace(tzinfo=when.tzinfo or UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    except (OverflowError, ValueError):
        return None
    return (
        (delta.days * 86400 + delta.seconds) * 10**6 + delta.microseconds
    ) * 1000 + tracking.time_precision(text)


def _clock(values, fields):
    clocks = {
        stamp
        for field in fields
        for raw in values.get(field, ())
        if (stamp := _recorded_time(raw, utc_named=field.endswith("utc") or field == "utctime"))
        is not None
    }
    return next(iter(clocks)) if len(clocks) == 1 else None


@dataclass
class Record:
    node: dict
    identity: tuple | None
    creator: tuple | None
    creator_conflict: bool
    inconsistent: bool
    termination: bool
    time: int | None
    digest: str
    measured_pid: int | None
    reported_parent_pid: int | None
    snapshot: bool
    start: int | None
    image: str
    parent_image: str

    @property
    def copy_key(self):
        reference = self.node["reference"]
        if reference and self.node.get("source_span"):
            return (reference["record"], *self.node["source_span"])
        if self.digest and reference:
            return (
                self.digest,
                reference["line"],
                self.identity,
                self.creator,
                self.creator_conflict,
                self.time,
                *(
                    self.node[field]
                    for field in (
                        "kind",
                        "label",
                        "image",
                        "command",
                        "pid",
                        "parent_pid",
                        "parent_image",
                        "detail",
                    )
                ),
            )
        return (self.node["id"],)


def _record(row, values, reference, analysis, file, digest):
    providers = _unique(values, PROVIDER, _provider)
    events = _unique(values, EVENT)
    actions = _unique(values, ACTION, row_tags.normalized)
    service_config = (
        set(events) == {"7045"}
        and "service control manager" in providers
        and set(providers) <= {"service control manager", "system"}
    )
    conflicting_event = (
        (len(providers) > 1 and not service_config) or len(events) > 1 or len(actions) > 1
    )
    hayabusa = bool(values.get("ruletitle"))
    if hayabusa and any(
        "¦" in raw for name in ("recordid", *HOST, *EVENT) for raw in values.get(name, ())
    ):
        conflicting_event = True
    event = next(iter(events), "")
    sysmon = set(providers) == {"sysmon"} and not conflicting_event
    security = (
        set(providers) == {"security"} and event in ("4688", "4689") and not conflicting_event
    )
    security_creation = security and event == "4688"
    displayed = {}
    evtxecmd = bool(
        values.get("eventrecordid")
        and _first(values, "recordnumber", "chunknumber", "mapdescription")
        and values.get("threadid")
    )
    if sysmon or security:
        if evtxecmd:
            _mapped_fields(values, event)
        try:
            displayed = _event_fields(values, hayabusa, sysmon and event == "1")
        except DuplicateEvidenceKey:
            conflicting_event = True

    def shown(*fields):
        return _first(values, *fields) or next(
            (
                items[0]
                for field in fields
                if (items := displayed.get(field)) and len(set(items)) == 1
            ),
            "",
        )

    security_config = event in ("4697", "4698", "4702") and set(providers) == {"security"}
    if (security_config or service_config) and len(events) == 1:
        try:
            for field in EVENT_DATA:
                for text in values.get(field, ()):
                    for key, value in _payload_items(text, field):
                        if (
                            key in lineage_context.CONTEXT_FIELDS
                            and isinstance(value, str)
                            and value.strip()
                        ):
                            values[key].append(value.strip())
        except DuplicateEvidenceKey:
            conflicting_event = True
    family, context_image, context_label, context_command = lineage_context.context_values(
        values, _first
    )
    if events and (
        (
            family == "Windows service"
            and not (service_config or security_config and event == "4697")
        )
        or (family == "Scheduled task" and not (security_config and event in ("4698", "4702")))
    ):
        family = context_image = context_label = context_command = ""
    snapshot = not (providers or events or actions or family) and bool(
        _first(values, "pid", "processid")
        and _first(
            values,
            "image",
            "executablepath",
            "imagename",
            "processname",
            "executable",
            "process",
            "command",
            "commandline",
        )
    )
    start = _clock(values, START_CLOCK) if snapshot else None
    clocks = ("utctime",) if sysmon and values.get("utctime") else EVENT_CLOCK
    time = _clock(values, (*SNAPSHOT_CLOCK, *clocks) if snapshot else clocks)
    time_basis = "capture" if snapshot else "event"
    if snapshot and time is None and not _first(values, *SNAPSHOT_CLOCK, *clocks):
        time = start
        time_basis = "start"
    action = _first(values, *ACTION)
    action_type = next(iter(actions), "")
    device_lifetime = bool(_unique(values, UNIQUE, _device_key)) and not conflicting_event
    creation = not conflicting_event and (
        (sysmon and event == "1")
        or security_creation
        or (device_lifetime and action_type in CREATE_ACTIONS)
    )
    termination = not conflicting_event and (
        (sysmon and event == "5")
        or (security and event == "4689")
        or (device_lifetime and action_type in END_ACTIONS)
    )
    guids = _unique(values, GUID, _guid)
    unique = _unique(
        values, UNIQUE if creation else (*UNIQUE, "initiatingprocessuniqueid"), _device_key
    )
    devices = _unique(values, ("deviceid",), _device_key)
    hosts = _unique(values, DECLARED_HOST) or _unique(values, HOST)
    host_key, host = next(iter(hosts.items())) if len(hosts) == 1 else ("", "")
    if len(host_key) > 200 or host_key.strip("<>()") in UNKNOWN_HOSTS:
        host_key = host = ""
    device = next(iter(devices)) if len(devices) == 1 else ""
    parents = _unique(values, PARENT_GUID, _guid)
    device_parents = _unique(values, PARENT_UNIQUE, _device_key)
    identity = creator = None
    # In native 4688 EventData ProcessId identifies the creator; NewProcessId names the child.
    pid_fields = ("newprocessid", "pid") if security_creation else (PID[:-1] if creation else PID)
    parent_pid_fields = (
        (*PARENT_PID, "processid")
        if security_creation
        else (PARENT_PID if creation else PARENT_PID[:-1])
    )
    parent_image_fields = PARENT_IMAGE if creation else PARENT_IMAGE[:-1]
    if snapshot or creation:
        parent_pid_fields = (*parent_pid_fields, "ppid")
        parent_image_fields = (*parent_image_fields, "parent")
    parent_image, creator_conflict = lineage_context.image_aliases(values, parent_image_fields)
    creator_conflict |= len(_unique(values, parent_pid_fields, _pid)) > 1
    if host and len(guids) == 1:
        identity = ("guid", host_key, "", next(iter(guids)))
        creator_conflict |= len(parents) > 1
        if len(parents) == 1:
            creator = (*identity[:3], next(iter(parents)))
    elif host and not guids and len(unique) == 1 and len(devices) <= 1:
        identity = ("device", host_key, device, next(iter(unique)))
        creator_conflict |= len(device_parents) > 1
        if len(device_parents) == 1:
            creator = (*identity[:3], next(iter(device_parents)))
    elif host and sysmon and creation and not _first(values, *GUID) and len(parents) == 1:
        creator = ("guid", host_key, "", next(iter(parents)))
    if security:
        # A Security 4688 creator PID is reported in its source, without a lifetime ID.
        identity = creator = None
    image = context_image or shown(*IMAGE) or _first(values, "process", "proc")
    image_conflict = False
    if snapshot or creation:
        measured_image, image_conflict = lineage_context.image_aliases(
            values, (*IMAGE, "process", "proc")
        )
        image = measured_image or image
    parent_image = (
        parent_image or shown(*parent_image_fields) or (_first(values, "parent") if image else "")
    )
    command = shown(*COMMAND, "command") or (_first(values, "executableinfo") if evtxecmd else "")
    detail = _first(values, *DETAIL) or ("Process termination" if termination else "")
    activity = not conflicting_event and (
        (sysmon and event in SYSMON_ACTIVITY)
        or (action_type and action_type not in CREATE_ACTIONS)
        or (not events and detail)
    )
    if not creation and not activity:
        identity = creator = None
    label = (
        context_label
        or PureWindowsPath(image).name
        or action
        or ("Process creation" if creation else "Selected record")
    )
    identity_key = reference or {"analysis": analysis, "row": row}
    node_id = sha256(json.dumps(identity_key, sort_keys=True).encode()).hexdigest()[:24]
    time_label = (
        utc_label(time).removesuffix(" UTC").replace(" ", "T") + "Z" if time is not None else ""
    )
    node = dict(
        id=node_id,
        family=family,
        source_span=values.get("_span"),
        parent_reference=(
            {"record": reference["record"], "line": reference["line"] + values["_parent_offset"]}
            if reference and "_parent_offset" in values
            else None
        ),
        epid=_first(values, "epid")[:80],
        kind="process" if creation else "activity" if identity else "selection",
        label=label[:300],
        image=image[:1024],
        host=host[:200],
        time=time_label,
        time_basis=time_basis if time is not None else "",
        command=(context_command or command)[:2000],
        pid=shown(*pid_fields)[:80],
        guid=shown(*GUID)[:160],
        unique_id=_first(values, *(UNIQUE if creation else (*UNIQUE, "initiatingprocessuniqueid")))[
            :160
        ],
        device_id=_first(values, "deviceid")[:160],
        reference=reference,
        analysis=analysis,
        row=row,
        file=(_first(values, *FILE) or file)[:2048],
        detail=(_first(values, "description") if family else detail)[:500],
        parent_image=parent_image[:1024],
        parent_pid=(
            shown(*parent_pid_fields) or (_first(values, "ppid") if image or command else "")
        )[:80],
        parent_command=shown("parentcommandline", "parentprocesscommandline")[:2000],
        parent_guid=shown(*PARENT_GUID)[:160],
        parent_unique_id=_first(values, *(PARENT_UNIQUE if creation else PARENT_UNIQUE[:1]))[:160],
    )
    inconsistent = (
        conflicting_event
        or image_conflict
        or (snapshot and start is not None and time is not None and start > time)
        or len(hosts) > 1
        or len(guids) > 1
        or len(_unique(values, pid_fields, _pid)) > 1
        or (not guids and (len(unique) > 1 or len(devices) > 1))
    )
    return Record(
        node,
        identity,
        creator,
        creator_conflict,
        inconsistent,
        termination,
        time,
        digest,
        _pid(_first(values, *pid_fields)),
        _pid(_first(values, *parent_pid_fields)) if creation or snapshot else None,
        snapshot,
        start,
        image,
        parent_image,
    )


class Projection:
    def __init__(self, case):
        self.case = case
        derived = {field["name"] for field in case.derived}
        self.fields = []
        text_columns = {}
        parts = defaultdict(dict)
        for pos, name in enumerate(case.headers):
            if (case.sparse and pos < PREFIX) or name in derived:
                continue
            field = _field(name)
            if field in lineage_text.TEXT_COLUMNS:
                text_columns[field] = case.column(pos)
            if field in STRUCTURED or field.startswith("hayabusa."):
                self.fields.append((field, case.column(pos)))
            elif match := ARRAY_FIELD.fullmatch(name):
                key = "name" if match[2].casefold() in ("name", "@name") else "value"
                parts[match[1]][key] = case.column(pos)
        self.text_columns = text_columns if set(text_columns) == lineage_text.TEXT_COLUMNS else {}
        if self.text_columns:
            self.fields.append(("_raw_key", self.text_columns["key"]))
        if (
            parts
            and len(parts) <= 128
            and all(set(pair) == {"name", "value"} for pair in parts.values())
        ):
            entries = ", ".join(
                f"json_object('@Name', {pair['name']}, '#text', {pair['value']})"
                for pair in parts.values()
            )
            self.fields.append(("eventdata", f"json_object('Data', json_array({entries}))"))

    def columns(self, fields):
        return [column for name, column in self.fields if name.removeprefix("hayabusa.") in fields]

    def where(self, host, phase, identities):
        where, args = self.structured_where(host, phase, identities)
        raw, raw_args = lineage_text.where(
            self.text_columns,
            phase,
            _image(identities[0])
            if phase == "context"
            else identities[0]
            if phase == "history"
            else None,
        )
        return " OR ".join(f"({part})" for part in (where, raw) if part), [*args, *raw_args]

    def structured_where(self, host, phase, identities):
        if phase in ("context", "image_history"):
            fields = {name for name, _ in self.fields}
            columns = [
                column
                for _, names in lineage_context.configuration_images(fields)
                for column in self.columns(names)
            ]
            if phase == "image_history":
                columns = (
                    self.columns((*IMAGE, *PACKED_FIELDS))
                    if self.columns((*EVENT, *ACTION))
                    else []
                )
            checks, args = [], []
            if phase == "context" and self.columns(EVENT_DATA) and self.columns(EVENT):
                codes = " OR ".join(
                    f"trim(CAST({column} AS VARCHAR)) IN ('7045','4697','4698','4702')"
                    for column in self.columns(EVENT)
                )
                texts = " OR ".join(
                    f"contains(lower(CAST({column} AS VARCHAR)), ?)"
                    for column in self.columns(EVENT_DATA)
                )
                checks.append(f"(({codes}) AND ({texts}))")
                args.extend([_image(identities[0])] * len(self.columns(EVENT_DATA)))
            # Identifier and launch queries are always host-scoped. Configuration can
            # lack a host, in which case the final comparison requires a complete path.
            needle = _image(identities[0])
            checks.extend(f"contains(lower(CAST({column} AS VARCHAR)), ?)" for column in columns)
            return " OR ".join(checks), [*args, *([needle] * len(columns))]
        hosts = self.columns((*DECLARED_HOST, *HOST))
        searchable = (
            (*PID, *PACKED_FIELDS)
            if phase in ("pid", "history")
            else (*GUID, *UNIQUE, *PARENT_UNIQUE, *PACKED_FIELDS)
        )
        if not hosts or not self.columns(searchable):
            return "", []
        checks, values = [], []
        if phase in ("creation", "pid", "history"):
            if (
                phase == "history"
                and self.columns((*IMAGE, "process", "command", "commandline"))
                and self.columns(("pid", "processid"))
            ):
                checks.extend(
                    f"{column} IS NOT NULL" for column in self.columns(("pid", "processid"))
                )
            for code in self.columns(EVENT):
                for provider in self.columns(PROVIDER):
                    checks.append(
                        f"(trim(CAST({code} AS VARCHAR)) IN ('1', '5') AND lower(trim(CAST({provider} AS VARCHAR))) IN (SELECT unnest(?::VARCHAR[])))"
                    )
                    values.append(list(SYSMON))
                    if phase in ("pid", "history"):
                        checks.append(
                            f"(trim(CAST({code} AS VARCHAR)) IN ('4688', '4689') AND lower(trim(CAST({provider} AS VARCHAR))) IN (SELECT unnest(?::VARCHAR[])))"
                        )
                        values.append(list(SECURITY))
            for action in self.columns(ACTION):
                checks.append(
                    f"regexp_replace(lower(CAST({action} AS VARCHAR)), '[^a-z0-9]', '', 'g') IN (SELECT unnest(?::VARCHAR[]))"
                )
                values.append([*CREATE_ACTIONS, *END_ACTIONS])
        else:
            guids = sorted({value for scheme, _, _, value in identities if scheme == "guid"})
            device_keys = sorted(
                {value for scheme, _, _, value in identities if scheme == "device"}
            )
            if guids:
                for column in self.columns(GUID):
                    checks.append(
                        f"replace(lower(trim(trim(CAST({column} AS VARCHAR)), '{{}}')), '-', '') IN (SELECT unnest(?::VARCHAR[]))"
                    )
                    values.append([guid.replace("-", "") for guid in guids])
                for column in self.columns(PACKED_FIELDS):
                    checks.append(
                        f"EXISTS (SELECT 1 FROM unnest(?::VARCHAR[]) t(guid) WHERE contains(lower(CAST({column} AS VARCHAR)), t.guid))"
                    )
                    values.append([*guids, *(guid.replace("-", "") for guid in guids)])
            if device_keys:
                for column in self.columns((*UNIQUE, "initiatingprocessuniqueid")):
                    checks.append(
                        f"lower(trim(CAST({column} AS VARCHAR))) IN (SELECT unnest(?::VARCHAR[]))"
                    )
                    values.append(device_keys)
        if not checks:
            return "", []
        on_host = " OR ".join(f"lower(trim(CAST({column} AS VARCHAR))) = ?" for column in hosts)
        where = f"({on_host}) AND ({' OR '.join(checks)})"
        if phase in ("pid", "history") and not self.columns(PACKED_FIELDS):
            columns = self.columns(PID)
            where += (
                " AND ("
                + " OR ".join(f"TRY_CAST({column} AS BIGINT) = ?" for column in columns)
                + ")"
            )
            values.extend([identities[0]] * len(columns))
        return where, [*[host] * len(hosts), *values]

    def rows(self, where, args, limit):
        case = self.case
        fields = [
            f"left(CAST({column} AS VARCHAR), {MAX_PAYLOAD + 1 if name in (*PAYLOAD, 'taskcontent', 'taskcontentnew') else 4097})"
            for name, column in self.fields
        ]
        query = (
            f"SELECT {', '.join(['__row_id', *fields])} FROM events WHERE {where} "
            "ORDER BY __row_id LIMIT ?"
        )
        with case.lock, case.operation():
            cursor = case.db.execute(query, [*args, limit])
            while batch := cursor.fetchmany(128):
                rows = [
                    (
                        row,
                        _named_values(zip((name for name, _ in self.fields), cells, strict=True)),
                    )
                    for row, *cells in batch
                ]
                property_rows = [(row, values) for row, values in rows if values.get("_raw_key")]
                if property_rows:
                    lineage_text.enrich(case.db, self.text_columns, property_rows, _field)
                yield rows


def _records(library, folder, case, index, label, rows):
    try:
        sources = grid_review.source_ranges(case)
        refs = grid_review.record_keys(library, folder, case, [row for row, _ in rows])
    except (KeyError, OSError, ValueError):
        sources, refs = [], {}
    starts = [source["first_row"] for source in sources]
    for row, values in rows:
        key = refs.get(row)
        reference = {"record": key[0], "line": key[1]} if key else None
        source = sources[bisect_right(starts, row) - 1] if key else {}
        file = source.get("source_path") or case.info.get("path") or label
        digest = str(
            source.get("source_sha256")
            or (case.info.get("sha256") if not grid_review.organized(case) else "")
            or ""
        ).casefold()
        yield _record(
            row,
            values,
            reference,
            index,
            str(file),
            digest if HEX_DIGEST.fullmatch(digest) else "",
        )


def _selected(library, identifier, folder, entries, analysis, row_id, reference):
    expected = {
        (None if closed else entry["index"], entry["path"]): entry["source_info"]
        for entry, closed in entries
        if entry["found"]
    }

    def read(index, row, case, label):
        source_info = expected.get((index, str(case.path)))
        if source_info is None or not case.matches_source_info(source_info):
            raise ServiceError("The selected analysis differs from the original case registration.")
        rows = [item for batch in Projection(case).rows("__row_id = ?", [row], 1) for item in batch]
        record = next(_records(library, folder, case, index, label, rows), None)
        if record is None:
            raise ServiceError("The selected source record is unavailable.")
        return record

    if reference:
        return row_tags.read_reference(
            library, identifier, reference["record"], reference["line"], read
        )
    case = library._case_for(identifier, analysis)
    return read(analysis, row_id, case, case.path.name)


def _scan(library, identifier, folder, entries, host, phase, progress, *, ids=()):
    limit = (
        MAX_ACTIVITY_ROWS
        if phase in ("activity", "context", "image_history")
        else MAX_CREATION_ROWS
    )
    processed = checked = 0
    scanned = set()
    limited = False
    records = []
    total = len(entries)
    for position, (entry, closed) in enumerate(entries, 1):
        headers = entry["source_info"].get("headers") or ()
        header_fields = {_field(name).removeprefix("hayabusa.") for name in headers}
        raw_text = lineage_text.TEXT_COLUMNS <= header_fields
        if phase == "context":
            potentially_relevant = (
                not headers
                or raw_text
                or any(lineage_context.configuration_images(header_fields))
                or (
                    (
                        bool(header_fields.intersection(EVENT_DATA))
                        or any(ARRAY_FIELD.fullmatch(name) for name in headers)
                    )
                    and bool(header_fields.intersection(EVENT))
                )
            )
        else:
            wanted = (
                (*EVENT, *ACTION)
                if phase == "image_history"
                else (*PID, *PACKED_FIELDS)
                if phase in ("pid", "history")
                else (*GUID, *UNIQUE, *PARENT_UNIQUE, *PACKED_FIELDS)
            )
            potentially_relevant = (
                not headers
                or bool(header_fields.intersection(wanted))
                or (phase == "history" and raw_text)
                or any(ARRAY_FIELD.fullmatch(name) for name in headers)
            )
        index = None if closed else entry["index"]
        try:
            if potentially_relevant and not entry["found"]:
                limited = True
            if potentially_relevant and entry["found"]:
                handle = (
                    closing(Case(entry["path"], settings=library._settings(), shared_read=True))
                    if closed
                    else nullcontext(library._case_for(identifier, index, entry))
                )
                with handle as case:
                    if not case.matches_source_info(entry["source_info"]):
                        raise ServiceError(
                            "The analysis differs from the original case registration."
                        )
                    projection = Projection(case)
                    where, args = projection.where(host, phase, ids)
                    if where:
                        scanned.add((closed, entry["index"]))
                        for batch in projection.rows(where, args, limit - processed + 1):
                            processed += len(batch)
                            progress(phase, position - 1, processed, "")
                            for record in _records(
                                library, folder, case, index, entry["label"], batch
                            ):
                                if record.inconsistent:
                                    limited |= phase != "activity"
                                    continue
                                if phase in ("context", "image_history"):
                                    row_host = record.node["host"].casefold()
                                    if (
                                        (
                                            record.node["family"]
                                            if phase == "context"
                                            else record.node["kind"] == "process"
                                        )
                                        and (not host or not row_host or row_host == host)
                                        and lineage_context.images_match(
                                            record.image,
                                            ids[0],
                                            require_path=not (row_host and host),
                                        )
                                        and record.node["reference"]
                                    ):
                                        records.append(record)
                                    continue
                                if record.node["host"].casefold() != host:
                                    continue
                                if phase in ("pid", "history"):
                                    if record.measured_pid not in ids or not (
                                        record.node["kind"] == "process"
                                        or record.termination
                                        or (phase == "history" and record.snapshot)
                                    ):
                                        continue
                                elif not record.identity:
                                    continue
                                if not record.node["reference"]:
                                    limited |= phase != "activity"
                                    continue
                                records.append(record)
        except (DuckDBError, ServiceError, OSError, ValueError, KeyError):
            # A missing or unreadable participating analysis makes the search incomplete.
            limited = True
        checked = position
        noun = "recorded activity" if phase == "activity" else "process lifetime records"
        progress(phase, position, processed, f"Checked {position}/{total} analyses for {noun}")
        if processed > limit:
            limited = True
            break
    return records[:limit], scanned, checked, processed, limited


def _creation_index(records, anchor):
    grouped = defaultdict(dict)
    for record in (anchor, *records):
        if record.identity and record.node["kind"] == "process" and record.node["reference"]:
            grouped[record.identity].setdefault(record.copy_key, record)
    return grouped


def _within_lifetime(process, time, endings):
    return (
        time is not None
        and process.time is not None
        and process.time <= time
        and not any(process.time <= end < time for end in endings.get(process.identity, ()))
    )


def _different_pid(left, right):
    reported, observed = _pid(left), _pid(right)
    return reported is not None and observed is not None and reported != observed


def _contradicts_creator(record, parent):
    if _different_pid(record.node["parent_pid"], parent.node["pid"]):
        return True
    return bool(
        record.parent_image
        and parent.image
        and not lineage_context.images_match(record.parent_image, parent.image)
    )


def _parent(record, groups, endings):
    if record.creator_conflict or (record.creator and record.creator == record.identity):
        return None, "ambiguous", "The creation record contains inconsistent creator identities."
    if not record.creator:
        return (
            None,
            "unrecorded",
            "The creation record provides no unique creator identity. Any reported image or PID is shown with its source.",
        )
    candidates = groups.get(record.creator, {})
    if not candidates:
        return (
            None,
            "unrecorded",
            "The source reports a creator identity. Its creation record was not found in the case.",
        )
    if len(candidates) != 1:
        return (
            None,
            "ambiguous",
            "Separate creation records report this creator identity. The case does not establish one creator lifetime.",
        )
    parent = next(iter(candidates.values()))
    if _contradicts_creator(record, parent):
        return (
            None,
            "ambiguous",
            "The creator image or PID recorded by the child conflicts with the matching creation record.",
        )
    if not _within_lifetime(parent, record.time, endings) or parent.time == record.time:
        return (
            None,
            "unresolved_time",
            "The source timestamps do not place the selected creation after the creator started and within its recorded lifetime.",
        )
    return (
        parent,
        "observed",
        "One earlier creation record on the same host matches the creator identity recorded by the selected process.",
    )


def _tree(anchor, creations, endings, limited):
    nodes = {anchor.node["id"]: anchor}
    if anchor.inconsistent:
        return (
            nodes,
            [],
            None,
            "ambiguous",
            "The row combines multiple records or contains inconsistent process fields. Review the original row.",
            False,
        )
    if not anchor.identity and not anchor.creator:
        explanation = (
            "This process snapshot reports a parent PID without a recorded launch. Check process creation or audit records for the host."
            if anchor.node["kind"] == "selection" and anchor.node["parent_pid"]
            else "The row has no host-scoped process lifetime identifier. Check the original fields or look for a Sysmon process creation (event 1), a Security process creation (4688), or an endpoint process event on this host."
        )
        return (
            nodes,
            [],
            None,
            "no_identity",
            explanation,
            False,
        )
    if limited:
        return (
            nodes,
            [],
            None,
            "unrecorded",
            "The creation scan was incomplete. A unique creator lifetime could not be established.",
            False,
        )
    groups = _creation_index(creations, anchor)
    matching = groups.get(anchor.identity, {}) if anchor.identity else {anchor.copy_key: anchor}
    if len(matching) > 1:
        return (
            nodes,
            [],
            None,
            "ambiguous",
            "Separate creation records report the selected process identity. The case does not establish one lifetime.",
            False,
        )
    if not matching:
        return (
            nodes,
            [],
            None,
            "unrecorded",
            "The case does not contain a creation record for the selected process identity.",
            False,
        )
    center = next(iter(matching.values()))
    if anchor.node["kind"] == "activity" and _different_pid(anchor.node["pid"], center.node["pid"]):
        return (
            nodes,
            [],
            None,
            "ambiguous",
            "The selected activity's process ID conflicts with the matching creation record.",
            False,
        )
    if anchor.node["kind"] == "activity" and not _within_lifetime(center, anchor.time, endings):
        return (
            nodes,
            [],
            None,
            "unresolved_time",
            "The source timestamps do not place the selected activity within the recorded process lifetime.",
            False,
        )
    unique = [next(iter(group.values())) for group in groups.values() if len(group) == 1]
    child_lists = defaultdict(list)
    for record in unique:
        parent, _, _ = _parent(record, groups, endings)
        if parent:
            child_lists[parent.identity].append(record)
    parent, status, explanation = _parent(center, groups, endings)
    nodes[center.node["id"]] = center
    links = []
    current = center
    for _ in range(MAX_DEPTH):
        if not parent:
            break
        nodes[parent.node["id"]] = parent
        links.append((parent, current))
        current = parent
        parent, _, _ = _parent(current, groups, endings)
    truncated = parent is not None
    descendants = deque([(center, 0)])
    while descendants:
        process, depth = descendants.popleft()
        for child in sorted(
            child_lists[process.identity], key=lambda record: (record.time, record.node["id"])
        ):
            if depth >= MAX_DEPTH or len(nodes) >= MAX_PROCESSES:
                truncated = True
                break
            nodes[child.node["id"]] = child
            links.append((process, child))
            descendants.append((child, depth + 1))
    return nodes, links, center, status, explanation, truncated


def _pid_candidate(child, matches, incomplete):
    """Offer one reviewable lead only if the PID history and recorded image agree."""
    if incomplete:
        return [], "The PID search was incomplete. A creator record could not be isolated."
    earlier = {}
    ends = []
    residents = []
    for record in matches:
        if record.node["id"] == child.node["id"]:
            continue
        if record.snapshot:
            if (
                record.time == child.time
                and child.node["time_basis"] == record.node["time_basis"] == "capture"
            ):
                residents.append(record)
            continue
        if record.time is None or record.time == child.time:
            return (
                [],
                "A matching PID has an unknown or simultaneous event time. The order of these records is uncertain.",
            )
        if record.time > child.time:
            continue
        if record.termination:
            ends.append(record.time)
        elif record.node["kind"] == "process":
            earlier.setdefault(record.copy_key, record)
    if len(earlier) > 1:
        return (
            [],
            "More than one earlier creation uses the reported PID on this host. PID reuse prevents choosing one creator.",
        )
    if not earlier and child.snapshot and len(residents) == 1 and not ends:
        parent = residents[0]
        if (
            parent.node["reference"]["record"] == child.node["reference"]["record"]
            and parent.image
            and not _contradicts_creator(child, parent)
            and (child.start is None or parent.start is None or parent.start < child.start)
        ):
            reason = "The same capture lists this image under the reported parent PID. The snapshot records which process held the PID at collection time."
            return [
                dict(
                    confidence="candidate",
                    basis="same_snapshot",
                    record=parent.node,
                    child=child.node,
                    explanation=reason,
                )
            ], reason
    if not earlier:
        return (
            [],
            "No earlier creation with the reported PID was found on this host. The selected row still supplies the reported parent fields.",
        )
    parent = next(iter(earlier.values()))
    if (
        _contradicts_creator(child, parent)
        or any(end >= parent.time for end in ends)
        or (child.start is not None and parent.time >= child.start)
        or any(not lineage_context.images_match(parent.image, other.image) for other in residents)
    ):
        return (
            [],
            "The matching PID has a conflicting image or a recorded termination before the child started.",
        )
    explanation = "One earlier creation uses the reported parent PID on the same host. A PID can be reused. Compare both source rows to check the possible launcher."
    return [
        {
            "confidence": "candidate",
            "record": parent.node,
            "child": child.node,
            "explanation": explanation,
        }
    ], explanation


def _matching_parent_report(child, matches):
    """Align the selected child with a citable row that explicitly names its creator."""
    starts = {}
    snapshots = {}
    ends = []
    for record in matches:
        if record.copy_key == child.copy_key:
            continue
        if record.time is None:
            return None, "A row for the child PID lacks a comparable timestamp."
        if record.termination:
            ends.append(record.time)
        elif record.snapshot:
            if record.start is not None and record.start == (
                child.start if child.snapshot else child.time
            ):
                snapshots.setdefault(record.copy_key, record)
        elif record.node["kind"] == "process":
            starts.setdefault(record.copy_key, record)

    start_times = [record.time for record in starts.values()]
    if child.snapshot:
        starts = {key: record for key, record in starts.items() if record.time <= child.time}
        if child.start is not None:
            starts = {key: record for key, record in starts.items() if record.time == child.start}
        if len(starts) > 1:
            return (
                None,
                "Multiple process starts use the child PID before the snapshot. Its lifetime is ambiguous.",
            )
    else:
        starts = {key: record for key, record in starts.items() if record.time == child.time}
    matches = list(starts.values()) + list(snapshots.values())
    if not matches:
        return None, ""
    if len(matches) != 1:
        return (
            None,
            "Several source rows match the child PID and clock. Review their creator fields individually.",
        )
    record = matches[0]
    start = record.start if record.snapshot else record.time
    last = max(record.time, child.time)
    if any(start < other <= last for other in start_times):
        return None, "A new creation reused the child PID before the snapshot was captured."
    if any(start <= end <= last for end in ends):
        return None, "A recorded termination interrupts the proposed child lifetime."
    if (
        record.creator_conflict
        or (
            record.identity
            and child.identity
            and record.identity[0] == child.identity[0]
            and record.identity != child.identity
        )
        or not lineage_context.images_match(record.image, child.image)
        or _different_pid(record.node["parent_pid"], child.node["parent_pid"])
        or (
            record.parent_image
            and child.parent_image
            and not lineage_context.images_match(record.parent_image, child.parent_image)
        )
    ):
        return None, "The proposed child record conflicts with the selected process fields."
    if not any(
        record.node[field]
        for field in ("parent_image", "parent_pid", "parent_guid", "parent_unique_id")
    ):
        return None, ""
    explanation = (
        "One process creation preceding the snapshot matches its host, child PID and image. Its source reports the parent shown here."
        if child.snapshot and child.start is None
        else "The host, child PID, image and recorded start time match. The other source reports the parent shown here."
    )
    return record, explanation


def _edge(source, target, relation):
    fields = "ProcessGuid" if source.identity[0] == "guid" else "ProcessUniqueId"
    if relation == "parent_of":
        reported = (
            "ParentProcessGuid"
            if fields == "ProcessGuid"
            else "ParentProcessUniqueId or InitiatingProcessUniqueId"
        )
        explanation = f"The child's {reported} matches the earlier creation's {fields} on the same recorded host and within the recorded lifetime."
    else:
        explanation = f"Both rows carry the same host-scoped {fields}. The activity is within the recorded process lifetime."
    return dict(
        id=f"{source.node['id']}:{target.node['id']}:{relation}",
        source=source.node["id"],
        target=target.node["id"],
        relation=relation,
        confidence="observed",
        explanation=explanation,
        records=[source.node, target.node],
    )


def build(library, identifier, *, analysis=None, row_id=None, reference=None, progress):
    folder = library.library.folder(identifier)
    progress("Resolving selected record…", phase="anchor", done=0, total=1, percent=None, rows=0)
    session = library.library.read(identifier)
    entries = [
        (entry, closed)
        for closed in (False, True)
        for entry in library._analyses(session, closed=closed)
    ]
    anchor = _selected(library, identifier, folder, entries, analysis, row_id, reference)
    total = len(entries)
    scanned = set()
    checked = rows = 0
    limited = False
    lifetime = []
    scope = anchor.identity or anchor.creator
    planned = (2 * total if scope else 0) + 4 * total + 2

    def update(phase, current, processed, message):
        offset = 1 if phase == "creation" else checked + 2
        done = offset + current
        progress(
            message,
            phase="scan",
            done=done,
            total=planned,
            rows=rows + processed,
            percent=round(min(99, 100 * done / planned), 1),
        )

    if scope:
        lifetime, scanned, checked, rows, limited = _scan(
            library, identifier, folder, entries, scope[1], "creation", update
        )
    progress(
        "Checking process lifetimes and creator references…",
        phase="link",
        done=checked + 1,
        total=planned,
        rows=rows,
    )
    endings = defaultdict(list)
    for record in lifetime:
        if record.termination and record.time is not None:
            endings[record.identity].append(record.time)
    nodes, links, center, status, explanation, tree_limited = _tree(
        anchor, lifetime, endings, limited
    )
    edges = [_edge(parent, child, "parent_of") for parent, child in links]
    omitted = int(tree_limited)
    process_nodes = {
        record.identity: record
        for record in nodes.values()
        if record.identity and record.node["kind"] == "process"
    }
    if center and process_nodes:
        activity, activity_scanned, activity_checked, considered, activity_limited = _scan(
            library,
            identifier,
            folder,
            entries,
            scope[1],
            "activity",
            update,
            ids=process_nodes,
        )
        scanned.update(activity_scanned)
        rows += considered
        checked += activity_checked
        limited |= activity_limited
        activities = {}
        for record in (anchor, *activity):
            if record.node["kind"] != "activity" or record.identity not in process_nodes:
                continue
            process = process_nodes[record.identity]
            if (
                record.node["reference"]
                and _within_lifetime(process, record.time, endings)
                and not _different_pid(record.node["pid"], process.node["pid"])
            ):
                activities.setdefault(record.copy_key, (process, record))
        for process, record in sorted(
            activities.values(),
            key=lambda pair: (pair[1] is not anchor, pair[1].time, pair[1].node["id"]),
        )[:MAX_ACTIVITY]:
            nodes[record.node["id"]] = record
            edges.append(_edge(process, record, "same_process"))
        omitted += max(0, len(activities) - MAX_ACTIVITY)

    def search(phase, subject, value):
        nonlocal checked, rows
        records, consulted, count, processed, incomplete = _scan(
            library,
            identifier,
            folder,
            entries,
            subject.node["host"].casefold(),
            phase,
            update,
            ids=(value,),
        )
        scanned.update(consulted)
        checked += count
        rows += processed
        return records, incomplete

    candidates = []
    parent_reports = []
    child = center or anchor
    can_correlate = (
        status in ("no_identity", "unrecorded")
        and not limited
        and not child.inconsistent
        and not child.creator_conflict
        and child.node["reference"]
        and not child.node["parent_guid"]
        and not child.node["parent_unique_id"]
    )
    reporter = child
    if (
        can_correlate
        and not child.reported_parent_pid
        and child.measured_pid
        and (child.snapshot or child.node["kind"] == "process")
        and child.node["host"]
        and child.image
        and child.time is not None
    ):
        matches, incomplete = search("history", child, child.measured_pid)
        limited |= incomplete
        if incomplete:
            explanation = "The search for records of the child PID was incomplete."
        else:
            report, reason = _matching_parent_report(child, matches)
            if reason:
                explanation = reason
            if report:
                reporter = report
                parent_reports.append(
                    dict(
                        confidence="correlated",
                        explanation=reason,
                        record=report.node,
                        child=child.node,
                    )
                )

    if reporter is not child and reporter.creator:
        # The matched record may have an exact parent. The connection to the
        # selected row remains a correlation, so this belongs with candidates.
        if scope and scope[1] == reporter.creator[1]:
            family = lifetime
        else:
            family, incomplete = search("creation", reporter, reporter.creator)
            limited |= incomplete
        groups = _creation_index(family, reporter)
        if not limited and (not reporter.identity or len(groups[reporter.identity]) == 1):
            deaths = defaultdict(list)
            for record in family:
                if record.termination and record.time is not None:
                    deaths[record.identity].append(record.time)
            parent, _, reason = _parent(reporter, groups, deaths)
            if parent:
                candidates.append(
                    dict(
                        confidence="candidate",
                        basis="reported_identity",
                        record=parent.node,
                        child=child.node,
                        records=[parent.node, reporter.node, child.node],
                        explanation=explanation
                        + " "
                        + reason.replace("selected process", "matching child record"),
                    )
                )
    elif (
        can_correlate
        and not limited
        and reporter.reported_parent_pid
        and reporter.reported_parent_pid != child.measured_pid
    ):
        if not reporter.node["host"] or reporter.time is None:
            explanation = "Checking the reported PID requires a host and a timestamp with a known time zone. Review the process snapshot or creation record."
        else:
            matches, incomplete = search(
                "history" if reporter.snapshot else "pid", reporter, reporter.reported_parent_pid
            )
            limited |= incomplete
            candidates, reason = _pid_candidate(reporter, matches, incomplete)
            if reporter is child:
                explanation = reason
            elif candidates:
                lead = candidates[0]
                lead.update(
                    child=child.node,
                    records=[lead["record"], reporter.node, child.node],
                    explanation=explanation + " " + reason,
                )

    context = []
    if not limited and not child.inconsistent and child.node["reference"] and _image(child.image):
        phase = "image_history" if child.node["family"] else "context"
        matches, incomplete = search(phase, child, child.image)
        limited |= incomplete
        for match in matches:
            if match.copy_key == child.copy_key:
                continue
            if len(context) == MAX_ACTIVITY:
                omitted += 1
                continue
            context.append(
                dict(
                    confidence="context",
                    family=match.node["family"] or "Process creation",
                    host_status="matched"
                    if match.node["host"] and child.node["host"]
                    else "unknown",
                    record=match.node,
                )
            )
    completed = checked + 2
    progress(
        "Process lineage ready",
        phase="done",
        done=completed,
        total=completed,
        rows=rows,
        percent=100.0,
    )
    return dict(
        anchor=anchor.node,
        node_id=anchor.node["id"],
        nodes=[record.node for record in nodes.values()],
        edges=edges,
        candidates=candidates,
        parent_reports=parent_reports,
        context=context,
        summary=dict(
            analyses=total,
            scanned=len(scanned),
            rows=rows,
            observed=len(edges),
            omitted=omitted,
            limited=limited or bool(omitted),
            parent_status=status,
            parent_explanation=explanation,
            process_node_id=center.node["id"] if center else None,
        ),
    )
