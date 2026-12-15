"""Atomic spreadsheet transactions over the existing investigation observations."""

import hashlib
import hmac
import json
import re
import secrets
from copy import deepcopy
from pathlib import Path

from fireblade.core import case_workspace as ws
from fireblade.web import row_tags, tracking

FIELDS = (
    ("time", "Date/Time", 185),
    ("level", "Interest level", 130),
    ("description", "Description", 340),
    ("source", "Information source", 300),
    ("machine", "Impacted machine", 180),
    ("comment", "Comments", 300),
    ("tags", "Tags", 180),
    ("confidence", "Confidence", 130),
    ("verdict", "Verdict", 140),
    ("kind", "Event type", 160),
    ("direction", "Direction", 130),
    ("source_ip", "Source IP", 180),
    ("destination_ip", "Destination IP", 180),
    ("file", "File path", 300),
)
BUILTINS = {key for key, _label, _width in FIELDS}
CUSTOM = re.compile(r"custom_[0-9a-f]{32}")
MAX_CELLS = 10_000
MAX_CUSTOM_COLUMNS = 32
_UNDO_KEY = secrets.token_bytes(32)
_AUXILIARY = ("field_sources", "manual_fields", "quick_only")


class SheetConflict(ValueError):
    """The caller's cell or column snapshot is no longer current."""


def _columns(value):
    if (
        not isinstance(value, list)
        or not len(FIELDS) <= len(value) <= len(FIELDS) + MAX_CUSTOM_COLUMNS
    ):
        raise ValueError("Keep the standard columns and at most 32 custom columns.")
    keys, labels, result = set(), set(), []
    for column in value:
        if not isinstance(column, dict) or set(column) - {
            "key",
            "label",
            "width",
            "hidden",
            "frozen",
        }:
            raise ValueError("Invalid spreadsheet column.")
        key = column.get("key")
        if not isinstance(key, str) or key not in BUILTINS and not CUSTOM.fullmatch(key):
            raise ValueError("Unknown spreadsheet column.")
        label = ws._text(column.get("label"), "Column name", 80)
        width = column.get("width", 200)
        hidden, frozen = column.get("hidden", False), column.get("frozen", False)
        if (
            type(width) is not int
            or not 60 <= width <= 1200
            or type(hidden) is not bool
            or type(frozen) is not bool
        ):
            raise ValueError("Invalid column width or visibility.")
        if key in keys or label.casefold() in labels:
            raise ValueError("Column identifiers and names must be unique.")
        keys.add(key)
        labels.add(label.casefold())
        result.append(dict(key=key, label=label, width=width, hidden=hidden, frozen=frozen))
    if not BUILTINS <= keys or all(column["hidden"] for column in result):
        raise ValueError("Keep all standard columns and at least one visible column.")
    return result


def layout(data):
    stored = data.get("tracking_sheet")
    if stored is None:
        result = {
            "revision": None,
            "columns": [
                dict(key=key, label=label, width=width, hidden=index >= 6, frozen=False)
                for index, (key, label, width) in enumerate(FIELDS)
            ],
        }
    elif (
        not isinstance(stored, dict)
        or not isinstance(stored.get("revision"), str)
        or not re.fullmatch(r"[0-9a-f]{32}", stored["revision"])
    ):
        raise ValueError("Invalid saved spreadsheet layout.")
    else:
        result = {"revision": stored["revision"], "columns": _columns(stored.get("columns"))}
    result["column_revisions"] = {
        column["key"]: hashlib.sha256(
            _encoded(
                sorted(
                    (event["id"], value(event, column["key"]))
                    for event in data.get("evidence_events", [])
                    if value(event, column["key"])
                )
            )
        ).hexdigest()
        for column in result["columns"]
        if CUSTOM.fullmatch(column["key"])
    }
    return result


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _signature(folder, records, cells, columns):
    return hmac.new(
        _UNDO_KEY, _encoded([str(Path(folder).resolve()), records, cells, columns]), hashlib.sha256
    ).hexdigest()


def _auxiliary(data, event):
    origin = event["origin"]
    return deepcopy(
        {
            **{key: event.get(key) for key in _AUXILIARY},
            "mark": data.get("row_marks", {}).get(origin["record"], {}).get(str(origin["line"])),
        }
    )


def _values_revision(event):
    return hashlib.sha256(
        _encoded(
            {
                **{field: value(event, field) for field in BUILTINS - {"source"}},
                "sheet_values": event.get("sheet_values", {}),
            }
        )
    ).hexdigest()


def _restore(data, event, state):
    for key in _AUXILIARY:
        if state[key] is None:
            event.pop(key, None)
        else:
            event[key] = deepcopy(state[key])
    origin = event["origin"]
    bucket = data.setdefault("row_marks", {})
    if state["mark"] is None:
        row_tags.discard_mark(bucket, origin["record"], origin["line"])
    else:
        bucket.setdefault(origin["record"], {})[str(origin["line"])] = deepcopy(state["mark"])


def value(event, field):
    if CUSTOM.fullmatch(field):
        values = event.get("sheet_values", {})
        if not isinstance(values, dict):
            raise ValueError("Invalid custom observation values.")
        return values.get(field, "")
    return event.get(field, [] if field == "tags" else None if field == "time" else "")


def apply(folder, payload, timezone="UTC"):
    if not isinstance(payload, dict) or set(payload) - {
        "expected_layout",
        "columns",
        "cells",
        "expected_removed",
        "restore",
    }:
        raise ValueError("Invalid spreadsheet transaction.")
    if "expected_layout" not in payload:
        raise ValueError("A spreadsheet edit needs the column revision.")
    cells = payload.get("cells", [])
    if not isinstance(cells, list) or len(cells) > MAX_CELLS:
        raise ValueError("A spreadsheet transaction is limited to 10,000 cells.")
    requested_columns = _columns(payload["columns"]) if "columns" in payload else None
    restores = payload.get("restore")
    if restores is not None:
        if (
            not isinstance(restores, dict)
            or set(restores) != {"records", "signature"}
            or not isinstance(restores["records"], list)
            or not 1 <= len(restores["records"]) <= MAX_CELLS
            or not isinstance(restores["signature"], str)
            or not hmac.compare_digest(
                restores["signature"],
                _signature(folder, restores["records"], cells, requested_columns),
            )
        ):
            raise ValueError(
                "The undo provenance is invalid or expired after a Host restart. Refresh the sheet."
            )
    restore_records = restores["records"] if restores else []
    result = {}

    def change(data):
        tracking.restore_observation_rows(folder, data)
        previous = layout(data)
        if payload["expected_layout"] != previous["revision"]:
            raise SheetConflict(
                "The spreadsheet columns changed in another window. Refresh before saving."
            )
        columns = requested_columns if requested_columns is not None else previous["columns"]
        keys = {column["key"] for column in columns}
        old_keys = {column["key"] for column in previous["columns"]}
        events = {event["id"]: event for event in data.get("evidence_events", [])}
        before, before_aux, changes, seen = {}, {}, {}, set()

        def remember(identifier):
            before.setdefault(identifier, deepcopy(events[identifier]))
            before_aux.setdefault(identifier, _auxiliary(data, events[identifier]))

        for record in restore_records:
            identifier = record["id"]
            if (
                identifier not in events
                or _auxiliary(data, events[identifier]) != record["expected"]
            ):
                raise SheetConflict(
                    "Observation provenance or its quick tag changed. Refresh before undoing."
                )
            if (
                "expected_values" in record
                and _values_revision(events[identifier]) != record["expected_values"]
            ):
                raise SheetConflict(
                    "This observation contains later analyst work. Refresh before undoing."
                )
            remember(identifier)
        for cell in cells:
            if not isinstance(cell, dict) or set(cell) != {"id", "field", "expected", "value"}:
                raise ValueError(
                    "Each cell needs its observation, field, value and previous value."
                )
            identifier, field = cell["id"], cell["field"]
            if (
                not isinstance(identifier, str)
                or not isinstance(field, str)
                or identifier not in events
            ):
                raise ValueError("This observation is no longer in the investigation log.")
            if field not in keys or field == "source":
                raise ValueError("Unknown or read-only spreadsheet column.")
            if (identifier, field) in seen:
                raise ValueError("A transaction cannot edit the same cell twice.")
            seen.add((identifier, field))
            if cell["expected"] != value(events[identifier], field):
                raise SheetConflict(
                    "A selected cell changed in another window. Refresh before saving."
                )
            remember(identifier)
            changes.setdefault(identifier, {})[field] = cell["value"]

        removed = old_keys - keys
        expected_removed = payload.get("expected_removed", {})
        if not isinstance(expected_removed, dict) or set(expected_removed) != removed:
            raise ValueError(
                "Removing columns needs their current value revisions. Refresh the sheet."
            )
        if any(expected_removed[field] != previous["column_revisions"][field] for field in removed):
            raise SheetConflict(
                "A removed column's values changed in another window. Refresh before removing it."
            )
        for identifier, event in events.items():
            values = event.get("sheet_values", {})
            if removed.intersection(values):
                remember(identifier)
                for field in removed:
                    values.pop(field, None)

        for identifier, fields in changes.items():
            event = events[identifier]
            standard = {key: val for key, val in fields.items() if key in BUILTINS}
            if standard:
                validated = tracking.event_fields({**event, **standard}, timezone)
                if any(value(event, key) != candidate for key, candidate in validated.items()):
                    row_tags.edit_event(data, event, validated)
            for field, raw in fields.items():
                if CUSTOM.fullmatch(field):
                    text = ws._text(raw, "Cell value", 4000, allow_empty=True)
                    if text:
                        event.setdefault("sheet_values", {})[field] = text
                    else:
                        event.get("sheet_values", {}).pop(field, None)
            if any(
                CUSTOM.fullmatch(field) and value(before[identifier], field) != value(event, field)
                for field in fields
            ):
                if "quick_only" in event:
                    event["quick_only"] = False

        for record in restore_records:
            _restore(data, events[record["id"]], record["value"])

        updated, inverse_cells, inverse_aux = [], [], []
        for identifier, original in before.items():
            event = events[identifier]
            changed = False
            for field in (old_keys | keys) - {"source"}:
                old, new = value(original, field), value(event, field)
                if old != new:
                    changed = True
                    if field in old_keys:
                        inverse_cells.append(
                            dict(id=identifier, field=field, value=old, expected=new)
                        )
            current_aux = _auxiliary(data, event)
            if current_aux != before_aux[identifier]:
                restoration = dict(
                    id=identifier, value=before_aux[identifier], expected=current_aux
                )
                if (
                    before_aux[identifier]["quick_only"] is True
                    and current_aux["quick_only"] is not True
                ):
                    # Becoming quick-only again permits tag removal to delete the
                    # observation. Refuse if later work in any other cell remains.
                    restoration["expected_values"] = _values_revision(event)
                inverse_aux.append(restoration)
            if changed or current_aux != before_aux[identifier]:
                event["updated"] = ws.stamp()
                updated.append(event)
        inverse = {"cells": inverse_cells}
        if len(inverse_cells) > MAX_CELLS:
            raise ValueError(
                "This change would exceed the 10,000-cell undo limit. "
                "Clear custom values in smaller batches before removing the column."
            )
        if columns != previous["columns"]:
            data["tracking_sheet"] = {"columns": columns, "revision": ws.identifier()}
            inverse["columns"] = previous["columns"]
        current = layout(data)
        inverse["expected_layout"] = current["revision"]
        inverse["expected_removed"] = {
            key: current["column_revisions"][key] for key in keys - old_keys
        }
        if inverse_aux:
            inverse["restore"] = {
                "records": inverse_aux,
                "signature": _signature(folder, inverse_aux, inverse_cells, inverse.get("columns")),
            }
        result.update(sheet=current, events=updated, inverse=inverse)

    ws.mutate(folder, change)
    return result


def custom_columns(data):
    return [column for column in layout(data)["columns"] if CUSTOM.fullmatch(column["key"])]
