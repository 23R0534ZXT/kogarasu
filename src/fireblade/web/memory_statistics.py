"""Case-local statistics from recorded memory results."""

STATUSES = ("complete", "empty", "partial", "error", "timeout")
OPERATION_CATEGORIES = {"timeline": "Timeline", "yara": "YARA"}


def _counts(results):
    statuses = dict.fromkeys(STATUSES, 0)
    for entry in results:
        statuses[entry["status"]] += 1
    return {
        "plugin_count": len(results),
        "row_count": sum(entry["row_count"] for entry in results),
        "statuses": statuses,
    }


def _recorded_at(run, entry, position):
    if isinstance(entry.get("recorded_at"), str):
        return entry["recorded_at"]
    # Older receipts have unit events and sometimes more than one result per unit.
    events = run.get("events", [])
    if position < len(events) and len(events) == len(run["results"]):
        event = events[position]
        if event.get("plugin_id") == entry["plugin_id"] and isinstance(event.get("time"), str):
            return event["time"]
    return run["created"]


def _category(run, entry):
    operation = entry.get("operation") or run.get("operation")
    if isinstance(operation, str) and operation in OPERATION_CATEGORIES:
        return OPERATION_CATEGORIES[operation]
    categories = run.get("plugin_categories")
    category = categories.get(entry["plugin_id"]) if isinstance(categories, dict) else None
    return category.strip() if isinstance(category, str) and category.strip() else "Other"


def summarize(source_id, runs):
    latest = {}
    for run in runs:
        retirement = run.get("retirement") or {}
        if (
            run.get("source_id") != source_id
            or run.get("removed_at")
            or retirement.get("kind") == "yara"
        ):
            continue
        for position, entry in enumerate(run["results"]):
            plugin = entry.get("plugin_id")
            status = entry.get("status")
            rows = entry.get("row_count")
            attempt = entry.get("attempt")
            if (
                entry.get("removed_at")
                or not isinstance(plugin, str)
                or not plugin
                or status not in STATUSES
                or type(rows) is not int
                or rows < 0
                or type(attempt) is not int
                or attempt < 1
            ):
                continue
            key = (_recorded_at(run, entry, position), run["created"], attempt, position, run["id"])
            if plugin in latest and latest[plugin][0] >= key:
                continue
            latest[plugin] = (
                key,
                {
                    "plugin_id": plugin,
                    "title": entry.get("title") or plugin,
                    "category": _category(run, entry),
                    "status": status,
                    "row_count": rows,
                    "run_id": run["id"],
                    "attempt": attempt,
                },
            )
    plugins = [latest[plugin][1] for plugin in sorted(latest)]
    grouped = {}
    for item in plugins:
        grouped.setdefault(item["category"], []).append(item)
    return {
        "source_id": source_id,
        **_counts(plugins),
        "categories": [
            {"name": name, **_counts(grouped[name])} for name in sorted(grouped, key=str.casefold)
        ],
        "plugins": plugins,
    }
