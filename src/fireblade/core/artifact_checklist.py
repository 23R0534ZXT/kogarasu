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
        "Review AppCompatCache paths, user hives, services and Run keys. Check timestamps against independent records.",
    ),
    "event-logs": (
        "Windows",
        "Windows event logs",
        "Review available Security, System, PowerShell and Sysmon records for logons, process activity and service changes.",
    ),
    "file-system": (
        "Windows",
        "MFT and USN Journal",
        "Compare file creation, rename and deletion records. Cross-reference paths and file references with the other artifacts.",
    ),
    "user-activity": (
        "Windows",
        "LNK files and Jump Lists",
        "Check target paths, volume identifiers and user context against recent file activity.",
    ),
    "linux-journal": (
        "Linux",
        "Journal and authentication logs",
        "Review the system journal, auth.log or secure for sessions, sudo use and service starts. Note rotation and coverage.",
    ),
    "linux-jobs": (
        "Linux",
        "Scheduled jobs and services",
        "Check cron entries, systemd units and timers against package ownership, modification times and logs.",
    ),
    "linux-sessions": (
        "Linux",
        "Accounts and shell history",
        "Review available account records, SSH authorized keys and shell histories. Corroborate commands and sessions with system logs.",
    ),
    "corroborate": (
        "Case",
        "Evidence and handoff",
        "Link material observations to their source file and row. Record collection gaps, competing explanations and outstanding actions.",
    ),
}
STATUSES = ("pending", "in_progress", "reviewed", "unavailable", "not_applicable")
DEFAULT = {"status": "pending", "note": ""}


class ReviewConflict(ValueError):
    """The analyst opened a review that someone has since changed."""


def _fields(value):
    if not isinstance(value, dict):
        raise ValueError("Invalid artifact review.")
    return {
        "status": ws._choice(value.get("status"), "Review status", STATUSES),
        "note": ws._text(value.get("note", ""), "Evidence or notes", 1500, allow_empty=True),
    }


def validate(reviews):
    if not isinstance(reviews, dict) or len(reviews) > 100:
        raise ValueError("Invalid artifact checklist.")
    for key, review in reviews.items():
        ws._text(key, "Artifact check", 80)
        _fields(review)


def entry(key, progress):
    platform, label, prompt = CHECKS[key]
    return {"id": key, "platform": platform, "label": label, "prompt": prompt, **progress}


def checklist(data):
    progress = data.get("artifact_reviews", {})
    return [entry(key, progress.get(key, DEFAULT)) for key in CHECKS]


def update(folder, key, payload):
    if key not in CHECKS:
        raise KeyError(key)
    if (
        not payload.keys() <= {"status", "note", "previous"}
        or not {"status", "note"} & payload.keys()
    ):
        raise ValueError("Choose a review status or enter a note.")
    previous = _fields(payload["previous"]) if "previous" in payload else None

    def change(data):
        reviews = data.setdefault("artifact_reviews", {})
        current = reviews.get(key, DEFAULT)
        edited = _fields({**current, **payload})
        if previous is not None and current != previous and edited != current:
            raise ReviewConflict("This review changed elsewhere. Reopen it before saving.")
        reviews[key] = edited

    saved = ws.mutate(folder, change)
    return entry(key, saved["artifact_reviews"][key])
