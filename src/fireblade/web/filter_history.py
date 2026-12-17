"""Small, source-scoped history of explicit grid filters."""

import hashlib
import json

MAX_ENTRIES = 64
MAX_ENTRY_BYTES = 16 * 1024
MAX_HISTORY_BYTES = 256 * 1024


def entry(payload, headers):
    columns = {}

    def condition(value):
        if not isinstance(value, dict):
            raise ValueError("Invalid history filter.")
        if "children" in value:
            children = value["children"]
            logic = value.get("logic", "and")
            if logic not in ("and", "or", "not") or not isinstance(children, list) or not children:
                raise ValueError("Invalid history filter group.")
            return {"logic": logic, "children": [condition(child) for child in children]}
        column, operator, operand = (
            value.get("column"),
            value.get("operator"),
            value.get("value", ""),
        )
        if (
            type(column) is not int
            or not 0 <= column < len(headers)
            or not isinstance(operator, str)
            or not isinstance(operand, str)
        ):
            raise ValueError("Invalid history filter column or value.")
        columns[str(column)] = headers[column]
        return {"column": column, "operator": operator, "value": operand}

    kind = payload.get("kind")
    if kind not in {"column", "advanced"}:
        raise ValueError("Invalid history filter type.")
    try:
        # Apply the same structural limits as the grid before descending into an expression.
        from fireblade.core.models import condition_from_dict

        condition_from_dict(payload.get("condition"))
        clean = condition(payload["condition"])
    except (AttributeError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError("Invalid history filter.") from exc
    if ("children" in clean) != (kind == "advanced"):
        raise ValueError("Invalid history filter type.")
    supplied = payload.get("columns")
    if supplied is not None and supplied != columns:
        raise ValueError("Filter columns changed. Open the grid again.")
    item = {"kind": kind, "condition": clean, "columns": columns}
    encoded = json.dumps(item, sort_keys=True).encode()
    if len(encoded) > MAX_ENTRY_BYTES:
        raise ValueError("This filter is too large for the history.")
    item["id"] = hashlib.sha256(encoded).hexdigest()
    return item


def append(history, item):
    if history and history[0] == item:
        return history
    keep = [item]
    used = len(json.dumps(item).encode())
    for previous in history:
        if previous.get("id") == item["id"]:
            continue
        used += len(json.dumps(previous).encode())
        if len(keep) >= MAX_ENTRIES or used > MAX_HISTORY_BYTES:
            break
        keep.append(previous)
    return keep
