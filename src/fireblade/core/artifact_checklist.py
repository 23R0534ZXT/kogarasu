"""Case-local progress on the pinned artifact review checklist."""

from fireblade.core import case_workspace as ws

# Stable keys travel in workspace.json. The prompts are guidance, never findings.
CHECKS = {
    "scope": (
        "Case",
        "Scope and collection",
        "Identify the hosts, accounts, collection window and evidence sources in scope. Record gaps and the source time zones.",
    ),
    "prefetch": (
        "Windows",
        "Prefetch",
        "Compare executable names, run counts, recorded run times and referenced files with the host timeline.",
    ),
    "amcache": (
        "Windows",
        "Amcache",
        "Review inventoried paths, publishers and available hashes. Corroborate file presence with execution evidence.",
    ),
    "shimcache": (
        "Windows",
        "Shimcache and registry",
        "Review AppCompatCache paths and the source SYSTEM hive. Compare available timestamps with Prefetch, file metadata or process events before attributing execution.",
    ),
    "event-logs": (
        "Windows",
        "Windows event logs",
        "Review available Security, System, PowerShell and Sysmon records for logons, process activity and service changes.",
    ),
    "file-system": (
        "Windows",
        "MFT and USN Journal",
        "Compare $MFT file references and available timestamps with USN create, rename and delete reasons. Note journal rollover and resolve parent paths against the same volume.",
    ),
    "user-activity": (
        "Windows",
        "LNK files and Jump Lists",
        "Check LNK target paths, volume serials and user context. Compare Jump List application IDs and entries with recent files, including targets on removable or remote volumes.",
    ),
    "bam-dam": (
        "Windows",
        "BAM and DAM",
        "Review executable paths and last activity recorded under each user SID in the SYSTEM hive. Confirm the control set and compare with process or Prefetch records.",
    ),
    "registry-autoruns": (
        "Windows",
        "Registry startup entries",
        "Review Run and RunOnce values, Winlogon entries and service ImagePath values in the collected SOFTWARE, SYSTEM and user hives. Record the hive, key, value and resolved target.",
    ),
    "srum": (
        "Windows",
        "SRUM network and application use",
        "Identify the application, user SID, interface and time bucket in SRUDB.dat. Compare byte totals with network logs when investigating peers or transferred data.",
    ),
    "shellbags": (
        "Windows",
        "Shellbags",
        "Review BagMRU and Bags in available user hives for folder paths and volume identifiers. Compare directory interaction with file activity and record the owning profile.",
    ),
    "browser-activity": (
        "Windows",
        "Browser history and downloads",
        "Identify collected user profiles, history visits and downloads. Compare URLs, target paths and recorded times with file-system records and network logs.",
    ),
    "recycle-bin": (
        "Windows",
        "Recycle Bin",
        "Match available $I metadata with the corresponding $R content. Record the user SID, original path, deletion time and size, then check whether the item was recovered.",
    ),
    "powershell": (
        "Windows",
        "PowerShell activity",
        "Check PowerShell Operational events 4103 and 4104 where logging was enabled. Reassemble script-block fragments by ID and compare with process creation and available shell history.",
    ),
    "linux-journal": (
        "Linux",
        "Journal and authentication logs",
        "Review journal boot IDs, auth.log or secure, and rotated logs for SSH sessions, sudo and service starts. Record host time zones, authentication outcomes and gaps in coverage.",
    ),
    "linux-jobs": (
        "Linux",
        "Scheduled jobs and services",
        "Check system and per-user cron entries, systemd units, drop-ins and timers. Compare executable targets with package ownership, modification times and journal entries.",
    ),
    "linux-sessions": (
        "Linux",
        "Accounts and shell history",
        "Review account records, SSH authorized keys and available shell histories per user. Note which entries have timestamps, then corroborate commands and sessions with audit or authentication logs.",
    ),
    "linux-packages": (
        "Linux",
        "Package and installation history",
        "Review dpkg, APT, DNF or RPM history for package changes during the collection window. Compare installer logs and file ownership with modified services or executables.",
    ),
    "linux-audit": (
        "Linux",
        "Linux audit execution",
        "Join available SYSCALL, EXECVE, CWD and PATH records by audit serial. Record the executable, arguments, working directory and user IDs, along with any gaps in audit coverage.",
    ),
    "linux-files": (
        "Linux",
        "File metadata and permissions",
        "Review observed owners, permissions, links and timestamps for files in scope. Compare changes with package records or a known baseline and document the mount or namespace they came from.",
    ),
    "linux-network": (
        "Linux",
        "Network and socket inventory",
        "Review interfaces, routes, listening sockets and established connections in the capture. Record the observing host and collection time and correlate any available process IDs with process records.",
    ),
    "integrity": (
        "Case",
        "Evidence integrity",
        "Record original acquisition names, sizes, SHA-256 values and provenance. Verify expected archives and missing, unreadable or duplicate evidence before drawing conclusions.",
    ),
    "source-clocks": (
        "Case",
        "Source clocks and timeline",
        "Confirm the time basis of each source, offsets and clock uncertainty. Compare independent timestamps and distinguish recorded event time from collection time.",
    ),
    "account-scope": (
        "Case",
        "Accounts and host scope",
        "Associate observed accounts, machine identifiers and remote endpoints with the evidence. Document ambiguous identities and affected versus unaffected systems.",
    ),
    "windows-logons": (
        "Windows",
        "Interactive and remote logons",
        "Review recorded logon outcomes, sessions, remote desktop and account changes. Correlate session identifiers, source addresses and timestamps with other records.",
    ),
    "windows-tasks-services": (
        "Windows",
        "Scheduled tasks and services",
        "Review collected task definitions, service configuration and recorded installation or modification events. Compare resolved targets with process and file evidence.",
    ),
    "windows-wmi": (
        "Windows",
        "WMI activity and subscriptions",
        "Review available WMI activity logs and inventory of recorded subscriptions. Corroborate observed changes and process activity, noting collection limitations.",
    ),
    "windows-devices": (
        "Windows",
        "USB, removable media and mounted volumes",
        "Compare device and volume identifiers from available registry and installation records with file activity. Document the owning host, timestamps and confidence.",
    ),
    "windows-security": (
        "Windows",
        "Security product and audit coverage",
        "Review available security product alerts, configuration-change records and logging coverage. Separate validated evidence from unconfirmed alerts.",
    ),
    "windows-recent-docs": (
        "Windows",
        "Recent documents and user profiles",
        "Review collected recent-document, Explorer and profile records. Correlate paths, ownership and timestamps with LNK, Jump List and file-system evidence.",
    ),
    "linux-processes": (
        "Linux",
        "Process and service snapshots",
        "Review available process, executable and service inventory with parent identifiers and collection time. Correlate with journal or audit records; do not infer activity from an absent snapshot.",
    ),
    "linux-mounts": (
        "Linux",
        "Mounts, devices and containers",
        "Review observed mounts, volumes, containers and namespaces where collected. Identify which host or namespace each record represents and note missing coverage.",
    ),
    "network-activity": (
        "Case",
        "Network, DNS and proxy evidence",
        "Correlate recorded endpoints, DNS responses, proxy requests and firewall observations with host activity. Document time windows and distinguish observed communications from inferred relationships.",
    ),
    "impact-scope": (
        "Case",
        "Impact and recovery evidence",
        "Compare observed file changes, affected hosts, unavailable services and recovery records against the case scope. Record confirmed impact separately from hypotheses.",
    ),
    "corroborate": (
        "Case",
        "Evidence and handoff",
        "Link material observations to their source file and row. Record collection gaps, competing explanations and outstanding actions.",
    ),
}
STATUSES = ("pending", "in_progress", "reviewed", "unavailable", "not_applicable")
DEFAULT = {"status": "pending", "note": "", "follow_up": False}

# Navigation suggestions for corroboration across the case. Matching records and
# the reasons for their inclusion come exclusively from the area evidence query.
RELATED_AREAS = {
    "prefetch": ("execution",),
    "amcache": ("execution",),
    "shimcache": ("execution", "persistence"),
    "event-logs": (
        "execution",
        "persistence",
        "initial-access",
        "lateral-movement",
        "privilege-escalation",
        "defense-impairment",
        "defense-evasion",
        "command-and-control",
        "impact",
    ),
    "file-system": ("impact",),
    "user-activity": ("execution", "collection"),
    "linux-journal": ("initial-access", "execution", "privilege-escalation"),
    "linux-jobs": ("persistence",),
    "linux-sessions": ("initial-access", "execution", "lateral-movement"),
    "bam-dam": ("execution",),
    "registry-autoruns": ("persistence",),
    "srum": ("command-and-control", "exfiltration"),
    "shellbags": ("discovery", "collection"),
    "browser-activity": ("initial-access", "collection"),
    "recycle-bin": ("impact",),
    "powershell": ("execution",),
    "linux-packages": ("persistence", "execution"),
    "linux-audit": ("execution",),
    "linux-files": ("persistence", "impact"),
    "linux-network": ("command-and-control", "lateral-movement"),
    "windows-logons": ("initial-access", "lateral-movement", "privilege-escalation"),
    "windows-tasks-services": ("persistence", "execution"),
    "windows-wmi": ("execution", "persistence"),
    "windows-devices": ("collection",),
    "windows-security": ("defense-impairment", "impact"),
    "windows-recent-docs": ("collection",),
    "linux-processes": ("execution",),
    "linux-mounts": ("collection",),
    "network-activity": ("command-and-control", "exfiltration", "lateral-movement"),
    "impact-scope": ("impact",),
}


class ReviewConflict(ValueError):
    """The analyst opened a review that someone has since changed."""


def _fields(value):
    if not isinstance(value, dict):
        raise ValueError("Invalid artifact review.")
    follow_up = value.get("follow_up", False)
    if not isinstance(follow_up, bool):
        raise ValueError("Follow-up must be true or false.")
    return {
        "status": ws._choice(value.get("status"), "Review status", STATUSES),
        "note": ws._text(value.get("note", ""), "Evidence or notes", 1500, allow_empty=True),
        "follow_up": follow_up,
    }


def validate(reviews):
    if not isinstance(reviews, dict) or len(reviews) > 10000:
        raise ValueError("Invalid artifact checklist.")
    for key, review in reviews.items():
        ws._text(key, "Artifact check", 80)
        _fields(review)
        if "family_label" in review:
            ws._text(review["family_label"], "Artifact family", 4096)
        if review.get("action_id"):
            ws._key({"id": review["action_id"]})
        if "source_records" in review:
            if not isinstance(review["source_records"], list):
                raise ValueError("Invalid artifact review sources.")
            for record in review["source_records"]:
                ws._text(record, "Review source", 4096)


def entry(key, progress):
    platform, label, prompt = CHECKS[key]
    return {
        "id": key,
        "platform": platform,
        "label": label,
        "prompt": prompt,
        "areas": list(RELATED_AREAS.get(key, ())),
        **_fields(progress),
        "action_id": progress.get("action_id"),
    }


def checklist(data):
    progress = data.get("artifact_reviews", {})
    return [entry(key, progress.get(key, DEFAULT)) for key in CHECKS]


def update(folder, key, payload, family=None):
    if key not in CHECKS and family is None:
        raise KeyError(key)
    if not payload.keys() <= {*DEFAULT, "previous"} or not DEFAULT.keys() & payload.keys():
        raise ValueError("Choose a review status, enter a note or set the follow-up flag.")
    previous = _fields(payload["previous"]) if "previous" in payload else None
    if previous is not None and "follow_up" not in payload["previous"]:
        # Older clients don't see the flag and must preserve another analyst's choice.
        del previous["follow_up"]

    def change(data):
        reviews = data.setdefault("artifact_reviews", {})
        current = _fields(reviews.get(key, DEFAULT))
        edited = _fields({**current, **payload})
        if (
            previous is not None
            and edited != current
            and any(current[field] != value for field, value in previous.items())
        ):
            raise ReviewConflict("This review changed elsewhere. Reopen it before saving.")
        saved = reviews.setdefault(key, {})
        saved.update(edited)
        if family:
            saved["family_label"] = family["label"]
        if (
            family
            and family["sources"]
            and edited["note"]
            and (edited["note"] != current["note"] or "source_records" not in saved)
        ):
            saved["source_records"] = [source["record"] for source in family["sources"]]
        if not edited["note"]:
            saved.pop("source_records", None)
        if edited["status"] == "in_progress":
            label = family["label"] if family else CHECKS[key][1]
            prompt = family["prompt"] if family else CHECKS[key][2]
            action = next((a for a in data["actions"] if a["id"] == saved.get("action_id")), None)
            if action is None:
                action = ws.action_entry(
                    "Review " + label[:190],
                    status="in_progress",
                    type="analysis",
                    detail=edited["note"] or prompt,
                    reference="Checklist · " + label[:180],
                )
                data["actions"].append(action)
                saved["action_id"] = action["id"]
            elif current["status"] != "in_progress" or edited["note"] != current["note"]:
                if current["status"] != "in_progress":
                    action.update(status="in_progress", closed=None)
                if action["detail"] in {current["note"], prompt}:
                    action["detail"] = edited["note"] or prompt
                action["updated"] = ws.stamp()

    saved = ws.mutate(folder, change)
    progress = saved["artifact_reviews"][key]
    if family:
        return {
            **family,
            **_fields(progress),
            "action_id": progress.get("action_id"),
            "source_records": progress.get("source_records", []),
        }
    return entry(key, progress)
