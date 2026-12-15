"""Describe source evidence and correlate exact recorded identifiers across a case."""

import re
from collections import defaultdict
from ipaddress import ip_address
from pathlib import PureWindowsPath
from uuid import UUID

from duckdb import Error as DuckDBError

from fireblade.core import case_workspace as ws
from fireblade.web import grid_review, row_tags
from fireblade.web.lineage_context import executable
from fireblade.web.process_lineage import MAX_PAYLOAD, DuplicateEvidenceKey, _payload_items

MAX_SAMPLES = 8
MAX_LINKS = 4
POWER_SHELL = {"powershell", "powershell_ise", "pwsh"}
EVENTS = {
    "sysmon": {
        "1": "Process creation",
        "2": "File creation time changed",
        "3": "Network connection",
        "5": "Process termination",
        "6": "Driver loaded",
        "7": "Image loaded",
        "8": "Remote thread created",
        "10": "Process access",
        "11": "File creation",
        "12": "Registry object created or deleted",
        "13": "Registry value set",
        "14": "Registry key or value renamed",
        "15": "File stream created",
        "17": "Named pipe created",
        "18": "Named pipe connection",
        "19": "WMI filter registered",
        "20": "WMI consumer registered",
        "21": "WMI consumer binding",
        "22": "DNS query",
        "23": "File deletion archived",
        "25": "Process tampering logged",
        "26": "File deletion",
    },
    "security": {
        "1102": "Security audit log cleared",
        "4624": "Successful logon",
        "4625": "Failed logon",
        "4634": "Logoff",
        "4648": "Explicit credentials used",
        "4672": "Special privileges assigned",
        "4688": "Process creation",
        "4689": "Process termination",
        "4697": "Service installation",
        "4698": "Scheduled task created",
        "4699": "Scheduled task deleted",
        "4702": "Scheduled task updated",
        "4719": "System audit policy changed",
        "4720": "User account created",
        "4726": "User account deleted",
        "4728": "Global group member added",
        "4732": "Local group member added",
        "4740": "Account locked out",
        "4768": "Kerberos TGT request",
        "4769": "Kerberos service ticket request",
        "4771": "Kerberos pre-authentication failure",
        "4776": "Credential validation",
        "5140": "Network share accessed",
        "5145": "Network share access check",
        "5156": "Filtering Platform allowed a connection",
        "5157": "Filtering Platform blocked a connection",
    },
    "powershell": {
        "400": "PowerShell engine startup",
        "403": "PowerShell engine shutdown",
        "4103": "PowerShell module activity",
        "4104": "PowerShell script block",
        "4105": "PowerShell script block invocation started",
        "4106": "PowerShell script block invocation completed",
    },
    "defender": {
        "1116": "Defender detection",
        "1117": "Defender remediation action",
        "5007": "Defender configuration changed",
    },
    "system": {
        "104": "Event log cleared",
        "7040": "Service start type changed",
        "7045": "Service installation",
    },
    "task": {
        "106": "Task registered",
        "140": "Task registration updated",
        "141": "Task registration deleted",
        "200": "Scheduled task action started",
        "201": "Scheduled task action completed",
    },
    "terminal": {
        "1149": "Remote Desktop authentication accepted",
        "21": "Remote Desktop session logon",
        "24": "Remote Desktop session disconnected",
        "25": "Remote Desktop session reconnected",
    },
}

KEY_FIELDS = {
    "eventuuid": "event",
    "eventinstanceid": "event",
    "processguid": "process",
    "processuuid": "process",
    "parentprocessguid": "parent",
    "parentprocessuuid": "parent",
    "scriptblockid": "script",
    "logonguid": "logon",
    "targetlogonguid": "logon",
    "md5": "hash",
    "sha1": "hash",
    "sha256": "hash",
    "sha512": "hash",
    "hash": "hash",
    "filehash": "hash",
    "sourceip": "ip",
    "srcip": "ip",
    "sourceaddress": "ip",
    "srcaddr": "ip",
    "destinationip": "ip",
    "destip": "ip",
    "dstip": "ip",
    "destinationaddress": "ip",
    "dstaddr": "ip",
    "remoteip": "ip",
    "remoteaddress": "ip",
    "ipaddress": "ip",
    "localip": "ip",
    "clientip": "ip",
    "serverip": "ip",
    "domain": "domain",
    "dnsquery": "domain",
    "queryname": "domain",
    "remotedomain": "domain",
    "url": "url",
    "requesturl": "url",
    "remoteurl": "url",
    "targeturl": "url",
}
KEY_LENGTHS = {
    "event": 36,
    "process": 36,
    "parent": 36,
    "script": 36,
    "logon": 36,
    "ip": 64,
    "hash": 128,
    "domain": 253,
    "url": 512,
}
UUID_KINDS = {"event", "process", "parent", "script", "logon"}
HOST_SCOPED = UUID_KINDS - {"event"}
UUID_PATTERN = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
EVENT_PAYLOADS = {"payload", "eventdata"}
UNKNOWN_HOSTS = {"", "-", "--", "?", "unknown", "n/a", "na", "none", "null", "undefined"}
ARTIFACTS = {
    "amcache": "Amcache application inventory record",
    "appcompatcache": "AppCompatCache file metadata record",
    "shimcache": "AppCompatCache file metadata record",
    "prefetch": "Windows Prefetch application activity",
    "srum": "SRUM resource usage record",
    "shellbags": "Shellbag folder metadata record",
    "jumplists": "Jump List item",
    "usnjrnl": "USN journal change record",
    "mft": "NTFS Master File Table record",
    "webcache": "Browser cache record",
}
ROW_DETAILS = {
    *KEY_FIELDS,
    *EVENT_PAYLOADS,
    *row_tags.MACHINE,
    "htedclar",
    "hte",
    "eventid",
    "eventcode",
    "id",
    "provider",
    "providername",
    "channel",
    "logname",
    "service",
    "program",
    "image",
    "processname",
    "newprocessname",
    "originalfilename",
    "commandline",
    "parentimage",
    "parentprocessname",
    "scriptblocktext",
    "message",
    "taskname",
    "servicename",
    "targetfilename",
    "targetobject",
    "targetusername",
    "subjectusername",
    "user",
    "username",
    "mitretactics",
    "mitretags",
    "tactic",
    "rule",
    "ruletitle",
    "alerttitle",
    "title",
    "description",
    "eventdescription",
    "summary",
    "actiontype",
    "eventtype",
    "status",
    "threatname",
    "systemdunit",
    "hashes",
    "application",
    "deviceaction",
    "persistentpath",
    "browser",
    "filetype",
    "destinationport",
    "localport",
    "artifact",
    "sourcefile",
    "httpmethod",
    "statuscode",
    "httpstatus",
    "command",
    "exe",
    "auditrecordtype",
    "syslogidentifier",
    "comm",
}


def name(header):
    clean = row_tags.normalized(header)
    for prefix in ("eventdata", "userdata", "system"):
        if clean.startswith(prefix) and clean[len(prefix) :] in ROW_DETAILS:
            return clean[len(prefix) :]
    return clean


def short(value, length=150):
    text = " ".join(str(value).replace("\x00", "").split())
    return text if len(text) <= length else text[: length - 1] + "…"


def columns(values):
    matches = defaultdict(dict)
    for column, value in values.items():
        if value is None or not str(value).strip():
            continue
        field, value = name(column), str(value).strip()
        if field in EVENT_PAYLOADS:
            if len(value) > MAX_PAYLOAD:
                continue
            try:
                items = _payload_items(value, field)
            except DuplicateEvidenceKey:
                continue
            for key, text in items:
                if (
                    key in ROW_DETAILS
                    and key not in EVENT_PAYLOADS
                    and isinstance(text, (str, int))
                ):
                    matches[key].setdefault(short(text, 4096), column)
        elif field in ROW_DETAILS:
            matches[field][short(value, 4096)] = column
    return {
        field: next(iter(candidates.items()))
        for field, candidates in matches.items()
        if len(candidates) == 1
    }


def first(fields, *keys):
    return next((fields[key][0] for key in keys if key in fields), "")


def host(fields):
    if "htedclar" in fields:
        value = fields["htedclar"][0].casefold()
        return value if value not in UNKNOWN_HOSTS else ""
    names = {
        fields[key][0].casefold() for key in ("hte", *row_tags.MACHINE) if key in fields
    } - UNKNOWN_HOSTS
    return next(iter(names)) if len(names) == 1 else ""


def event_family(fields, origin):
    channel = first(fields, "channel", "logname").casefold()
    provider = first(fields, "provider", "providername").casefold()
    source = f"{provider} {channel} {origin.get('file', '') if not (provider or channel) else ''}".casefold()
    if "sysmon" in source:
        return "sysmon"
    if "powershell" in source or channel in ("pwsh", "pwshclassic") or "scriptblocktext" in fields:
        return "powershell"
    if "windows defender" in source or "windows-defender" in source:
        return "defender"
    if "taskscheduler" in source or channel == "tasksch":
        return "task"
    if "terminalservices" in source or "remotedesktop" in source:
        return "terminal"
    if "security-auditing" in source or channel in ("security", "sec"):
        return "security"
    if channel in ("system", "sys") or provider in (
        "service control manager",
        "microsoft-windows-eventlog",
    ):
        return "system"
    return ""


def description(fields, origin):
    event_id = first(fields, "eventid", "eventcode", "id")
    family = event_family(fields, origin)
    label = EVENTS.get(family, {}).get(event_id, "")
    image = first(
        fields, "image", "newprocessname", "processname", "originalfilename", "application", "exe"
    )
    command = first(fields, "commandline", "command")
    program = PureWindowsPath(image or executable(command)).name
    shell = program.casefold().removesuffix(".exe") in POWER_SHELL
    raw = first(fields, "scriptblocktext", "message", "description", "eventdescription", "summary")
    tactic = " ".join(first(fields, key) for key in ("mitretactics", "mitretags", "tactic"))
    alert = first(fields, "alerttitle", "ruletitle", "rule", "title", "threatname")
    dns = first(fields, "dnsquery", "queryname")
    url = first(fields, "url", "requesturl", "remoteurl", "targeturl")
    http = first(fields, "httpmethod", "httpstatus", "statuscode")
    source = first(fields, "sourceip", "srcip", "sourceaddress", "srcaddr", "localip", "clientip")
    destination = first(
        fields, "destinationip", "destip", "dstip", "destinationaddress", "remoteip", "serverip"
    )
    service = (
        first(fields, "program", "syslogidentifier", "comm", "service", "systemdunit")
        .casefold()
        .removesuffix(".service")
    )
    ssh = service == "sshd" or bool(re.match(r"^sshd(?:\[\d+\])?:", raw, re.I))
    if re.search(r"\b(?:ta0011|c2)\b|\bcommand[ _-]+and[ _-]+control\b", tactic, re.I):
        label = "Detection flagged possible command and control"
    elif shell and label in ("", "Process creation"):
        label = "PowerShell process"
    elif not label and dns:
        label = "DNS query"
    elif not label and url and http:
        label = "HTTP request record"
    elif not label and url and "browser" in fields:
        label = "Browser history record"
    elif not label and source and destination:
        label = "Network connection record"
    elif not label and ssh:
        message = re.sub(r"^sshd(?:\[\d+\])?:\s*", "", raw.casefold())
        if re.match(r"^accepted \S+ for\b", message):
            label = "SSH authentication accepted"
        elif re.search(r"failed |invalid user|authentication failure", message):
            label = "SSH authentication failed"
        else:
            label = "SSH activity"
    elif not label and (service == "sudo" or re.match(r"^sudo(?:\[\d+\])?:", raw, re.I)):
        label = "sudo activity"
    elif not label and service in ("cron", "crond"):
        label = "Cron activity"
    elif not label and first(fields, "auditrecordtype").upper() == "EXECVE":
        label = "Linux audit process execution"
    elif not label and family == "powershell":
        label = "PowerShell activity"
    elif not label and alert and (tactic or "threatname" in fields):
        label = "Detection alert"
    elif not label and "taskname" in fields:
        label = "Scheduled task record"
    elif not label and "servicename" in fields:
        label = "Service record"
    elif (
        not label
        and "targetobject" in fields
        and "registry" in first(fields, "eventtype", "actiontype").casefold()
    ):
        label = "Registry activity"

    if not label:
        artifact = origin.get("artifact") or first(fields, "artifact")
        family_name = row_tags.normalized(artifact).removesuffix("csv")
        label = ARTIFACTS.get(family_name, "")
        if not label:
            return ""
    details = []
    if label.startswith("Detection") or "Defender detection" in label:
        details.append(alert)
    if label.startswith("DNS"):
        details.append(dns)
    if label in ("HTTP request record", "Browser history record"):
        details.append(
            " ".join(
                filter(
                    None,
                    (first(fields, "httpmethod"), url, first(fields, "httpstatus", "statuscode")),
                )
            )
        )
    if source and destination:
        port = first(fields, "destinationport")
        details.append(f"{source} → {destination}" + (f" (port {port})" if port else ""))
    subject = first(
        fields,
        "taskname",
        "servicename",
        "targetobject",
        "targetfilename",
        "targetusername",
        "username",
        "user",
    )
    if subject:
        details.append(subject)
    if command:
        details.append(command)
    elif program:
        details.append(program)
    else:
        details.append(raw)
    parent = first(fields, "parentimage", "parentprocessname")
    if parent and (shell or "Process" in label):
        details.append(f"Parent: {PureWindowsPath(parent).name}")
    if (shell or family == "powershell") and re.search(
        r"(?:^|\s)[-/](?:enc|encodedcommand)(?:\s|:|$)", command, re.I
    ):
        details.append("encoded command recorded")
    detail = " · ".join(dict.fromkeys(short(item, 130) for item in details if item))
    return short(f"{label} — {detail}" if detail else label, 370)


def token(kind, value):
    if len(value) > KEY_LENGTHS[kind] + 2:
        return ""
    lowered = value.lower()
    if kind in UUID_KINDS:
        lowered = lowered.strip("{}")
        if not re.fullmatch(UUID_PATTERN, lowered) or not UUID(lowered).int:
            return ""
    elif kind == "hash" and (
        len(lowered) not in (32, 40, 64, 128) or not re.fullmatch(r"[0-9a-f]+", lowered)
    ):
        return ""
    elif kind == "ip":
        try:
            address = ip_address(lowered)
        except ValueError:
            return ""
        if (
            address.is_unspecified
            or address.is_loopback
            or address.is_multicast
            or lowered == "255.255.255.255"
        ):
            return ""
    elif kind == "domain":
        lowered = lowered.rstrip(".")
        if not re.fullmatch(r"(?:[a-z0-9_][a-z0-9_-]*\.)+[a-z0-9][a-z0-9_-]*", lowered):
            return ""
    elif kind == "url":
        if not lowered.startswith(("http://", "https://")):
            return ""
        return f"{kind}:{value}"  # URL paths can be case-sensitive.
    return f"{kind}:{lowered}"


def digests(value):
    return re.findall(r"(?:^|[,; ]+)sha256=([0-9a-f]{64})(?=$|[,; ])", value.lower())


def lookup_keys(fields):
    result = {}
    for field, (value, column) in fields.items():
        kind = KEY_FIELDS.get(field)
        if kind and (key := token(kind, value)):
            result[key] = column
        elif field == "hashes":
            for digest in digests(value):
                result[f"hash:{digest}"] = column
    return result


def projection(case):
    derived = {field["name"] for field in case.derived}
    return [
        (header, case.column(i))
        for i, header in enumerate(case.headers)
        if header not in derived and name(header) in ROW_DETAILS
    ]


def candidate_rows(case, projected, wanted):
    expressions, packed = [], []
    kinds = {key.partition(":")[0] for key in wanted}
    for header, column in projected:
        field = name(header)
        kind = KEY_FIELDS.get(field)
        trimmed = f"trim(CAST({column} AS VARCHAR))"
        if kind in kinds:
            value = trimmed if kind == "url" else f"lower({trimmed})"
            if kind in UUID_KINDS:
                value = f"trim({value}, '{{}}')"
            if kind == "domain":
                value = f"rtrim({value}, '.')"
            expressions.append(f"'{kind}:' || left({value}, {KEY_LENGTHS[kind] + 1})")
        elif field == "hashes" and "hash" in kinds:
            expressions.append(
                f"'hash:' || regexp_extract(lower(left({trimmed}, 4096)), '(?:^|[,; ]+)sha256=([0-9a-f]{{64}})(?:$|[,; ])', 1)"
            )
        elif field in EVENT_PAYLOADS and kinds & UUID_KINDS:
            packed.append(
                f"list_transform(regexp_extract_all(lower(left({trimmed}, {MAX_PAYLOAD})), '{UUID_PATTERN}'), value -> 'packed:' || value)"
            )
    if not expressions and not packed:
        return [], set()
    tokens = (
        f"list_concat([{', '.join(expressions)}], {', '.join(packed)})"
        if packed
        else f"[{', '.join(expressions)}]"
    )
    search_keys = set(wanted)
    if packed:
        search_keys.update(
            f"packed:{key.partition(':')[2]}"
            for key in wanted
            if key.partition(":")[0] in UUID_KINDS
        )
    with case.lock, case.operation():
        matches = case.db.execute(
            f"WITH tokens AS (SELECT __row_id AS row_id, unnest({tokens}) AS token FROM events), "
            "matched AS (SELECT DISTINCT tokens.row_id, tokens.token FROM tokens SEMI JOIN "
            "(SELECT unnest(?::VARCHAR[]) AS key) wanted ON tokens.token = wanted.key), "
            f"samples AS (SELECT token, min(row_id, {MAX_SAMPLES + 1}) AS ids FROM matched GROUP BY token), "
            "ranks AS (SELECT unnest(ids) AS row_id, token, generate_subscripts(ids, 1) AS rank FROM samples) "
            "SELECT ranks.row_id, token, rank, "
            + ", ".join(
                f"left(CAST({column} AS VARCHAR), {MAX_PAYLOAD + 1 if name(header) in EVENT_PAYLOADS else 4096})"
                for header, column in projected
            )
            + " FROM ranks JOIN events ON ranks.row_id = events.__row_id ORDER BY token, rank",
            [list(search_keys)],
        ).fetchall()
    return matches, {key for _, key, rank, *_ in matches if rank > MAX_SAMPLES}


RELATIONS = {
    "event": (0, "Same event UUID"),
    "process": (1, "Same process UUID on the same host"),
    "script": (2, "Same PowerShell script block ID on the same host"),
    "logon": (3, "Same logon GUID on the same host"),
    "hash": (4, "Same file hash"),
    "url": (5, "Same recorded URL"),
    "domain": (6, "Same recorded domain"),
    "ip": (7, "Same recorded IP"),
}


def enrich(library, identifier, seeds):
    """Match the selection in one query per relevant analysis, with bounded proof links."""
    from fireblade.web.service import ServiceError

    if not seeds:
        return {}
    folder = library.library.folder(identifier)
    data = ws.load(folder)
    tracked = {}
    for ioc in data.get("iocs", []):
        kind = "hash" if ioc["kind"] in ("md5", "sha1", "sha256", "sha512", "hash") else ioc["kind"]
        if kind in KEY_LENGTHS and (key := token(kind, ioc["value"])):
            tracked[key] = ioc
    contexts, owners, anchors, scores = {}, defaultdict(list), {}, defaultdict(dict)
    for origin, values, info in seeds:
        identity = origin["record"], origin["line"]
        derived = {item["name"] for item in info.get("derived", [])}
        fields = columns({key: value for key, value in values.items() if key not in derived})
        local = description(fields, origin)
        keys = lookup_keys(fields)
        anchors[identity] = host(fields)
        contexts[identity] = {"summary": local, "matches": [], "limited": False}
        for key in keys:
            kind = key.partition(":")[0]
            if kind != "parent":
                owners[key].append((identity, RELATIONS[kind]))
            if kind in ("process", "parent"):
                relation = (
                    "Recorded child of this process"
                    if kind == "process"
                    else "Recorded parent process"
                )
                target = "parent" if kind == "process" else "process"
                owners[f"{target}:{key.partition(':')[2]}"].append((identity, (3, relation)))
        iocs = [tracked[key] for key in keys if key in tracked][:3]
        if iocs:
            labels = ", ".join(f"{short(ioc['value'], 70)} ({ioc['status']})" for ioc in iocs)
            contexts[identity]["summary"] = " · ".join(
                filter(None, (local, f"Case indicators: {labels}"))
            )

    limited = set()
    if owners:
        packed_owners = defaultdict(list)
        for key in owners:
            kind, _, value = key.partition(":")
            if kind in UUID_KINDS:
                packed_owners[f"packed:{value}"].append(key)
        try:
            for entry, case in row_tags.indexed_cases(library, identifier):
                if case is None:
                    limited.update(contexts)
                    continue
                projected = projection(case)
                try:
                    samples, capped = candidate_rows(case, projected, owners)
                    records = grid_review.record_keys(
                        library, folder, case, {sample[0] for sample in samples}
                    )
                except (DuckDBError, OSError, ValueError):
                    limited.update(contexts)
                    continue
                for key in capped:
                    for typed_key in packed_owners.get(key, (key,)):
                        limited.update(anchor for anchor, _ in owners[typed_key])
                for row, key, rank, *values in samples:
                    if rank > MAX_SAMPLES or row not in records:
                        continue
                    identity = records[row]
                    raw = dict(zip((header for header, _ in projected), values, strict=True))
                    fields = columns(raw)
                    machine = host(fields)
                    verified = lookup_keys(fields)
                    for typed_key in packed_owners.get(key, (key,)):
                        if typed_key not in verified:
                            continue
                        family = typed_key.partition(":")[0]
                        proof = {
                            "record": identity[0],
                            "line": identity[1],
                            "file": first(fields, "sourcefile") or entry["label"],
                            "record_resolution": "bound",
                            "columns": [verified[typed_key]],
                        }
                        detail = description(fields, proof)
                        if detail:
                            proof["detail"] = short(detail, 125)
                        for anchor, (score, relation) in owners[typed_key]:
                            original = anchors[anchor]
                            if anchor == identity or (
                                family in HOST_SCOPED and (not machine or machine != original)
                            ):
                                continue
                            if family == "event" and machine and machine != original:
                                continue
                            previous = scores[anchor].get(identity)
                            if previous is None or score < previous[0]:
                                scores[anchor][identity] = score, {**proof, "reason": relation}
        except (DuckDBError, OSError, ValueError, ServiceError):
            limited.update(contexts)

    for identity, context in contexts.items():
        matches = [
            match
            for _, match in sorted(
                scores[identity].values(),
                key=lambda value: (value[0], value[1]["record"], value[1]["line"]),
            )
        ]
        context["matches"] = matches[:MAX_LINKS]
        context["limited"] = identity in limited or len(matches) > MAX_LINKS
        if matches:
            reasons = {}
            for match in context["matches"]:
                reasons.setdefault(match["reason"].lower(), match.get("detail", ""))
            labels = [
                f"{reason} ({detail})" if detail else reason for reason, detail in reasons.items()
            ]
            summary = context["summary"]
            context["summary"] = short(
                " · ".join(filter(None, (summary, f"Case matches: {' / '.join(labels)}"))), 480
            )
    return contexts


def suggest_description(fields, sources, context):
    summary = context.get("summary", "")
    if not summary:
        return
    original = fields.get("description", "")
    columns = sources.get("description", {}).get("columns", [])
    command_only = bool(columns) and all(name(column) == "commandline" for column in columns)
    if original and not command_only:
        return
    fields["description"] = (
        f"{short(original)} · {summary}" if original and summary.startswith("Case ") else summary
    )
    sources.pop("description", None)  # A synthesis does not come from a single field.
