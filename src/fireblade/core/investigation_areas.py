"""Explicit tactic tags and source-supported investigation leads for the pinned checklist."""

import json
import re
from unicodedata import normalize

from fireblade.core.attack_graph import TACTICS, tactic_name, tactic_slug

DESCRIPTIONS = (
    "Review detection tags for research into a target or its environment.",
    "Review detection tags for infrastructure and resources prepared before access.",
    "Review detections and remote sign-in records relevant to possible entry.",
    "Review detections, process creation and execution artifacts.",
    "Review detections and evidence of services, scheduled jobs and startup entries.",
    "Review detections and records of privileged access or elevation.",
    "Review detections explicitly associated with hiding activity.",
    "Review detections and changes to logging or other defensive controls.",
    "Review detections and records of attempts to clear logs or change auditing.",
    "Review detections associated with acquiring or using credentials.",
    "Review detection tags associated with discovery of accounts, hosts and services.",
    "Review detections and remote sign-in records relevant to movement between hosts.",
    "Review detection tags associated with gathering data.",
    "Review detections and recorded network connections for communication to investigate.",
    "Review detection tags associated with transferring collected information out.",
    "Review detections and records of deletion or disruption to assess their actual effects.",
)
AREAS = {
    tactic_slug(label): {"id": tactic_slug(label), "label": label, "description": description}
    for label, description in zip(TACTICS, DESCRIPTIONS, strict=True)
}


def normalized(value):
    return re.sub(r"[^a-z0-9]", "", normalize("NFKD", str(value)).casefold())


# Known source columns only. A table name or an occurrence of a tactic in a note is never a match.
FIELDS = {
    "ruletitle",
    "level",
    "mitretactics",
    "mitretacticsshort",
    "ruleid",
    "eventid",
    "recordid",
    "eventrecordid",
    "computer",
    "channel",
    "provider",
    "providername",
    "image",
    "processpath",
    "executable",
    "executablename",
    "processname",
    "newprocessname",
    "commandline",
    "targetfilename",
    "filename",
    "sourcefilename",
    "targetobject",
    "keypath",
    "value",
    "valuename",
    "logontype",
    "service",
    "servicename",
    "taskname",
    "sourceip",
    "destinationip",
    "username",
    "user",
    "path",
    "fullpath",
    "programname",
    "artifact",
    "category",
    "type",
    "kind",
    "targetpath",
    "processcommandline",
    "name",
    "originalpath",
    "sourcefile",
}


FIELDS.update(
    {
        "commande",
        "chemin",
        "champs",
        "format",
        "planification",
        "lecture",
        "unite",
        "cle",
        "valeur",
        "section",
        "etat",
        "chargement",
    }
)

# Normalized event IDs are refined against their channel/provider and structured fields below.
# Restrict each source to its own event identifiers. Windows channels reuse the same numbers.
WINDOWS_EVENTS = (
    (
        ("microsoft-windows-sysmon/operational",),
        ("microsoft-windows-sysmon",),
        True,
        {
            "execution": ("1",),
            "persistence": ("12", "13", "14"),
            "impact": ("23", "26"),
            "command-and-control": ("3",),
        },
    ),
    (
        ("security", "sec"),
        ("microsoft-windows-security-auditing",),
        True,
        {
            "execution": ("4688",),
            "persistence": ("4697", "4698", "4702"),
            "initial-access": ("4624",),
            "lateral-movement": ("4624",),
            "privilege-escalation": ("4672",),
        },
    ),
    (
        ("security", "sec"),
        ("microsoft-windows-eventlog", "microsoft-windows-security-auditing"),
        True,
        {"defense-evasion": ("1102",), "defense-impairment": ("1102",)},
    ),
    (
        ("system", "sys"),
        ("service control manager", "microsoft-windows-servicecontrolmanager"),
        False,
        {"persistence": ("7045",)},
    ),
)
PARSERS = {
    "execution": {"pecmd", "amcacheparser", "appcompatcacheparser", "linuxlogs"},
    "persistence": {"recmd", "catscale"},
    "impact": {"rbcmd"},
}


def _first(row, *fields):
    return next((row[field] for field in fields if row.get(field)), "")


def classify(area, row, parser):
    title = row.get("ruletitle")
    tactics = _first(row, "mitretactics", "mitretacticsshort")
    if (
        title
        and row.get("level")
        and tactics
        and _first(row, "ruleid", "eventid", "recordid", "eventrecordid")
    ):
        tokens = [token.strip() for token in re.split(r"[,;¦|]+", tactics)]
        tag = next((token for token in tokens if tactic_slug(tactic_name(token)) == area), None)
        if tag:
            return (
                "findings",
                title,
                f"This detection row explicitly lists {tag} in its ATT&CK tactics field.",
            )
        return None
    reader = normalized(parser)
    if area == "execution" and reader in ("pecmd", "amcacheparser", "appcompatcacheparser"):
        reason = {
            "pecmd": "The Prefetch parser recorded this executable. Compare its recorded runs with process and event history.",
            "amcacheparser": "Amcache inventoried this application or file. Corroborate its presence with execution records.",
            "appcompatcacheparser": "AppCompatCache recorded this path. Corroborate the entry before attributing execution.",
        }[reader]
        return (
            "candidates",
            _first(
                row,
                "executablename",
                "executable",
                "fullpath",
                "path",
                "programname",
                "filename",
                "sourcefilename",
            )
            or parser + " record",
            reason,
        )
    if area == "impact" and reader == "rbcmd":
        return (
            "candidates",
            _first(row, "originalpath", "filename", "path") or "Recycle Bin entry",
            "The Recycle Bin parser recorded a removed item. Verify its importance and whether it was recoverable.",
        )
    key = _first(row, "keypath", "targetobject").replace("/", "\\").casefold()
    if (
        area == "persistence"
        and reader == "recmd"
        and re.search(r"\\currentversion\\run(?:once)?(?:\\|$)", key)
    ):
        return (
            "candidates",
            _first(row, "valuename", "value", "keypath", "targetobject"),
            "The registry parser recorded a Windows Run or RunOnce entry. Verify its target and owner.",
        )
    if (
        area == "persistence"
        and reader == "catscale"
        and row.get("lecture", "").casefold() == "structured"
    ):
        kind = row.get("type", "").casefold()
        if kind == "cron" and row.get("planification") and row.get("commande"):
            return (
                "candidates",
                row["commande"],
                "The CatScale crontab records this command and its schedule ("
                + row["planification"]
                + "). Verify the owner and purpose.",
            )
        if (
            kind in ("services", "unit-files")
            and row.get("service")
            and (row.get("chargement") or row.get("etat"))
        ):
            return (
                "candidates",
                row["service"],
                "The CatScale service inventory records this systemd unit. Verify the unit configuration and owner.",
            )
        if (
            kind == "systemd"
            and row.get("section")
            and row.get("cle", "").casefold().startswith("execstart")
            and row.get("valeur")
        ):
            return (
                "candidates",
                row["valeur"],
                "The CatScale systemd unit records an ExecStart directive. Verify the unit configuration and owner.",
            )
    if (
        area == "execution"
        and reader == "linuxlogs"
        and row.get("format") == "Linux audit"
        and row.get("champs")
    ):
        try:
            audit = json.loads(row["champs"])
        except (ValueError, TypeError):
            audit = {}
        if isinstance(audit, dict) and str(audit.get("type", "")).casefold() == "execve":
            value = str(
                audit.get("a0") or row.get("chemin") or row.get("commande") or "Linux audit EXECVE"
            ).strip('"')
            return (
                "candidates",
                value,
                "Linux audit recorded this EXECVE event. Review its arguments and correlate records by their audit serial.",
            )
    channel = row.get("channel", "").casefold()
    provider = _first(row, "provider", "providername").casefold()
    eid = row.get("eventid", "")
    if (
        provider == "microsoft-windows-sysmon"
        and channel in ("", "microsoft-windows-sysmon/operational")
    ) or (
        channel == "microsoft-windows-sysmon/operational"
        and provider in ("", "microsoft-windows-sysmon")
    ):
        checks = {
            "1": ("execution", "Sysmon recorded a process creation"),
            "3": (
                "command-and-control",
                "Inspect the process and peer associated with the network connection Sysmon recorded",
            ),
            "23": ("impact", "Use the Sysmon file deletion archive to identify what was removed"),
            "26": ("impact", "Inspect the deleted file path recorded by Sysmon"),
        }
        if eid in ("12", "13", "14") and re.search(r"\\currentversion\\run(?:once)?(?:\\|$)", key):
            checks[eid] = (
                "persistence",
                "Sysmon recorded a change to a Windows Run or RunOnce entry",
            )
    elif (
        (
            provider == "microsoft-windows-security-auditing"
            or (eid == "1102" and provider == "microsoft-windows-eventlog")
        )
        and channel in ("", "security", "sec")
    ) or (channel in ("security", "sec") and not provider):
        checks = {
            "4688": ("execution", "Windows Security recorded a newly created process"),
            "4697": ("persistence", "Windows Security recorded a newly installed service"),
            "4698": ("persistence", "Windows Security recorded a newly created scheduled task"),
            "4702": ("persistence", "Windows Security recorded an updated scheduled task"),
            "4672": (
                "privilege-escalation",
                "Review the account and session to explain the special privileges assigned to this logon",
            ),
        }
        if (
            eid == "4624"
            and row.get("logontype") in ("3", "10")
            and area in ("initial-access", "lateral-movement")
        ):
            checks[eid] = (
                area,
                "Verify the source and account of the remote or network sign-in recorded by Windows Security",
            )
        if eid == "1102" and area in ("defense-evasion", "defense-impairment"):
            checks[eid] = (area, "Windows Security recorded that the audit log was cleared")
    elif channel in ("system", "sys") and provider in (
        "service control manager",
        "microsoft-windows-servicecontrolmanager",
    ):
        checks = {
            "7045": ("persistence", "Service Control Manager recorded a newly installed service")
        }
    else:
        return None
    match = checks.get(eid)
    if match and match[0] == area:
        detail = _first(
            row,
            "image",
            "newprocessname",
            "targetfilename",
            "servicename",
            "taskname",
            "targetobject",
            "username",
            "destinationip",
            "commandline",
        )
        return "candidates", detail or f"Event {eid}", f"{match[1]} (event {eid})."
    return None
