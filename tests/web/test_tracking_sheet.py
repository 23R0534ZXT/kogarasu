"""Atomic journal spreadsheet edits share observations and preserve source evidence."""

from copy import deepcopy
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from fireblade.core import case_workspace as ws
from fireblade.web.server import create_app


@pytest.fixture()
def journal(tmp_path):
    source = tmp_path / "events.csv"
    source.write_text("Host,Description\nWK-1,First\nWK-2,Second\n")
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library
        case = library.create_case("Spreadsheet", "", "windows")["id"]
        library.import_source(case, source, organization="files")
        base = f"/api/cases/{case}/tracking"
        events = [
            client.post(
                base + "/events",
                json={"analysis": 0, "row": row, "description": text, "tags": ["Review"]},
            )
            .raise_for_status()
            .json()
            for row, text in [(1, "First"), (2, "Second")]
        ]
        yield client, base, library.library.folder(case), events, source


def sheet(client, base):
    return client.get(base + "/sheet").raise_for_status().json()


def cell(event, field, value):
    expected = (
        event.get("sheet_values", {}).get(field, "")
        if field.startswith("custom_")
        else event.get(field)
    )
    return {"id": event["id"], "field": field, "value": value, "expected": expected}


def test_bulk_cells_persist_and_keep_other_fields_and_sources(journal):
    client, base, folder, events, source = journal
    before_source = source.read_bytes()
    layout = sheet(client, base)
    assert len(layout["columns"]) == 14
    changes = [
        cell(events[0], "comment", "Reviewed\nline two"),
        cell(events[1], "machine", "WK-NEW"),
    ]
    result = (
        client.patch(
            base + "/sheet", json={"expected_layout": layout["revision"], "cells": changes}
        )
        .raise_for_status()
        .json()
    )
    stored = {event["id"]: event for event in ws.load(folder)["evidence_events"]}
    assert stored[events[0]["id"]]["comment"] == "Reviewed\nline two"
    assert stored[events[1]["id"]]["machine"] == "WK-NEW"
    assert stored[events[0]["id"]]["field_sources"] == events[0]["field_sources"]
    assert stored[events[0]["id"]]["origin"] == events[0]["origin"]
    assert stored[events[1]["id"]]["origin"]["machine"] == "WK-NEW"
    assert source.read_bytes() == before_source
    client.patch(base + "/sheet", json=result["inverse"]).raise_for_status()
    stored = {event["id"]: event for event in ws.load(folder)["evidence_events"]}
    assert stored[events[0]["id"]]["comment"] == events[0]["comment"]
    assert stored[events[1]["id"]]["machine"] == events[1]["machine"]


def test_custom_column_values_layout_undo_redo_and_xlsx(journal):
    client, base, folder, events, _source = journal
    layout = sheet(client, base)
    key = "custom_" + "a" * 32
    columns = deepcopy(layout["columns"])
    columns.insert(
        2, {"key": key, "label": "Analyst decision", "width": 280, "hidden": False, "frozen": True}
    )
    literal = '=HYPERLINK("https://example.test")'
    added = (
        client.patch(
            base + "/sheet",
            json={
                "expected_layout": layout["revision"],
                "columns": columns,
                "cells": [cell(events[0], key, literal)],
            },
        )
        .raise_for_status()
        .json()
    )
    assert sheet(client, base)["columns"][2]["label"] == "Analyst decision"
    assert ws.load(folder)["evidence_events"][0]["sheet_values"][key] == literal
    found_events = client.get(base, params={"q": literal}).raise_for_status().json()["events"]
    assert [event["id"] for event in found_events] == [events[0]["id"]]
    workbook = load_workbook(BytesIO(client.get(base + "/export/xlsx").raise_for_status().content))
    timeline = workbook["Chronologie"]
    headers = [item.value for item in timeline[1]]
    column = headers.index("Analyst decision") + 1
    found = [
        timeline.cell(row, column)
        for row in range(2, timeline.max_row + 1)
        if timeline.cell(row, column).value == literal
    ]
    assert len(found) == 1 and found[0].data_type == "s"
    undone = client.patch(base + "/sheet", json=added["inverse"]).raise_for_status().json()
    assert all(item["key"] != key for item in sheet(client, base)["columns"])
    assert key not in ws.load(folder)["evidence_events"][0].get("sheet_values", {})
    client.patch(base + "/sheet", json=undone["inverse"]).raise_for_status()
    assert ws.load(folder)["evidence_events"][0]["sheet_values"][key] == literal


def test_stale_cell_refuses_the_whole_transaction(journal):
    client, base, folder, events, _source = journal
    layout = sheet(client, base)
    client.patch(
        base + "/sheet",
        json={
            "expected_layout": layout["revision"],
            "cells": [cell(events[1], "comment", "Other window")],
        },
    ).raise_for_status()
    before = ws.path_of(folder).read_bytes()
    result = client.patch(
        base + "/sheet",
        json={
            "expected_layout": layout["revision"],
            "cells": [
                cell(events[0], "comment", "Must not save"),
                cell(events[1], "comment", "Stale"),
            ],
        },
    )
    assert result.status_code == 409, result.text
    assert ws.path_of(folder).read_bytes() == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("level", "invalid"),
        ("time", "not a date"),
        ("source", "changed"),
        ("unknown", "value"),
        ("comment", {"bad": "type"}),
    ],
)
def test_invalid_or_readonly_cell_preserves_the_entire_workspace(journal, field, value):
    client, base, folder, events, _source = journal
    layout = sheet(client, base)
    before = ws.path_of(folder).read_bytes()
    result = client.patch(
        base + "/sheet",
        json={
            "expected_layout": layout["revision"],
            "cells": [cell(events[0], "comment", "Must not save"), cell(events[1], field, value)],
        },
    )
    assert result.status_code == 400, result.text
    assert ws.path_of(folder).read_bytes() == before


def test_stale_columns_are_refused_and_deleting_a_column_can_be_undone(journal):
    client, base, folder, events, _source = journal
    initial = sheet(client, base)
    key = "custom_" + "b" * 32
    columns = initial["columns"] + [
        {"key": key, "label": "Notes", "width": 200, "hidden": False, "frozen": False}
    ]
    added = (
        client.patch(
            base + "/sheet",
            json={
                "expected_layout": initial["revision"],
                "columns": columns,
                "cells": [cell(events[0], key, "Keep me")],
            },
        )
        .raise_for_status()
        .json()
    )
    before = ws.path_of(folder).read_bytes()
    stale = client.patch(
        base + "/sheet", json={"expected_layout": initial["revision"], "columns": columns}
    )
    assert stale.status_code == 409
    assert ws.path_of(folder).read_bytes() == before
    removed = (
        client.patch(
            base + "/sheet",
            json={
                "expected_layout": added["sheet"]["revision"],
                "columns": initial["columns"],
                "expected_removed": added["sheet"]["column_revisions"],
            },
        )
        .raise_for_status()
        .json()
    )
    assert key not in ws.load(folder)["evidence_events"][0].get("sheet_values", {})
    client.patch(base + "/sheet", json=removed["inverse"]).raise_for_status()
    assert ws.load(folder)["evidence_events"][0]["sheet_values"][key] == "Keep me"


def test_column_removal_refuses_an_inverse_larger_than_the_transaction_limit(journal, monkeypatch):
    from fireblade.web import tracking_sheet

    client, base, folder, events, _source = journal
    initial = sheet(client, base)
    key = "custom_" + "c" * 32
    columns = initial["columns"] + [
        {"key": key, "label": "Decision", "width": 200, "hidden": False, "frozen": False}
    ]
    added = (
        client.patch(
            base + "/sheet",
            json={
                "expected_layout": initial["revision"],
                "columns": columns,
                "cells": [cell(event, key, "Keep me") for event in events],
            },
        )
        .raise_for_status()
        .json()
    )
    before = ws.path_of(folder).read_bytes()
    monkeypatch.setattr(tracking_sheet, "MAX_CELLS", 1)
    result = client.patch(
        base + "/sheet",
        json={
            "expected_layout": added["sheet"]["revision"],
            "columns": initial["columns"],
            "expected_removed": added["sheet"]["column_revisions"],
        },
    )
    assert result.status_code == 400, result.text
    assert "undo limit" in result.text
    assert ws.path_of(folder).read_bytes() == before


def test_custom_export_headings_do_not_shadow_standard_columns_or_template_aliases(journal):
    from fireblade.web import tracking

    client, base, folder, events, _source = journal
    initial = sheet(client, base)
    columns = initial["columns"] + [
        {
            "key": "custom_" + character * 32,
            "label": label,
            "width": 200,
            "hidden": False,
            "frozen": False,
        }
        for character, label in [("d", "Commentaires"), ("e", "Event")]
    ]
    client.patch(
        base + "/sheet",
        json={
            "expected_layout": initial["revision"],
            "columns": columns,
            "cells": [
                cell(events[0], columns[-2]["key"], "Custom comment"),
                cell(events[0], columns[-1]["key"], "Custom event"),
            ],
        },
    ).raise_for_status()
    data = ws.load(folder)
    timeline = next(
        section
        for section in tracking.tables(data, data["evidence_events"], [])
        if section[0] == "Chronologie"
    )
    headings = timeline[1]
    assert len(set(headings)) == len(headings)
    assert headings[-1] != "Event"  # Alias of the standard Description in XLSX templates.
    assert timeline[2][0][-2:] == ("Custom comment", "Custom event")


def test_custom_column_formula_like_heading_exports_as_literal_text(journal):
    client, base, _folder, _events, _source = journal
    initial = sheet(client, base)
    label = '=HYPERLINK("https://example.test")'
    columns = initial["columns"] + [
        {
            "key": "custom_" + "f" * 32,
            "label": label,
            "width": 200,
            "hidden": False,
            "frozen": False,
        }
    ]
    client.patch(
        base + "/sheet", json={"expected_layout": initial["revision"], "columns": columns}
    ).raise_for_status()
    book = load_workbook(BytesIO(client.get(base + "/export/xlsx").raise_for_status().content))
    exported = next(cell for cell in book["Chronologie"][1] if cell.value == label)
    assert exported.data_type == "s"


def quick_observation(client, base, events):
    client.delete(base + "/events/" + events[0]["id"]).raise_for_status()
    library = client.app.state.library
    case = base.split("/")[3]
    library.row_mark(case, 0, 1, "H", "High", "")
    return next(event for event in client.get(base).json()["events"] if "H" in event["tags"])


def test_undo_restores_provenance_and_quick_mark_and_redo_repeats_edit(journal):
    client, base, folder, events, _source = journal
    event = quick_observation(client, base, events)
    original = deepcopy(ws.load(folder))
    edited = (
        client.patch(
            base + "/sheet",
            json={
                "expected_layout": sheet(client, base)["revision"],
                "cells": [
                    cell(event, "description", "Manual description"),
                    cell(event, "tags", []),
                ],
            },
        )
        .raise_for_status()
        .json()
    )
    assert ws.load(folder)["row_marks"] == {}
    undone = client.patch(base + "/sheet", json=edited["inverse"]).raise_for_status().json()
    saved = next(item for item in ws.load(folder)["evidence_events"] if item["id"] == event["id"])
    for field in ("field_sources", "quick_only", "manual_fields", "origin"):
        assert saved.get(field) == event.get(field), field
    assert ws.load(folder)["row_marks"] == original["row_marks"]
    client.patch(base + "/sheet", json=undone["inverse"]).raise_for_status()
    assert ws.load(folder)["row_marks"] == {}


def test_custom_edit_retains_quick_observation_after_removing_the_tag(journal):
    client, base, folder, events, _source = journal
    event = quick_observation(client, base, events)
    initial = sheet(client, base)
    key = "custom_" + "1" * 32
    columns = initial["columns"] + [
        {"key": key, "label": "Decision", "width": 200, "hidden": False, "frozen": False}
    ]
    client.patch(
        base + "/sheet",
        json={
            "expected_layout": initial["revision"],
            "columns": columns,
            "cells": [cell(event, key, "Analyst work")],
        },
    ).raise_for_status()
    client.app.state.library.row_mark(base.split("/")[3], 0, 1, "", "", "H")
    saved = next(item for item in ws.load(folder)["evidence_events"] if item["id"] == event["id"])
    assert saved["sheet_values"][key] == "Analyst work"


def test_undo_column_addition_refuses_values_saved_by_another_writer(journal):
    client, base, folder, events, _source = journal
    initial = sheet(client, base)
    key = "custom_" + "2" * 32
    columns = initial["columns"] + [
        {"key": key, "label": "Decision", "width": 200, "hidden": False, "frozen": False}
    ]
    added = (
        client.patch(
            base + "/sheet", json={"expected_layout": initial["revision"], "columns": columns}
        )
        .raise_for_status()
        .json()
    )
    client.patch(
        base + "/sheet",
        json={
            "expected_layout": added["sheet"]["revision"],
            "cells": [cell(events[0], key, "Another writer")],
        },
    ).raise_for_status()
    before = ws.path_of(folder).read_bytes()
    result = client.patch(base + "/sheet", json=added["inverse"])
    assert result.status_code == 409, result.text
    assert ws.path_of(folder).read_bytes() == before


@pytest.mark.parametrize("tamper", [False, True, "cells"])
def test_undo_refuses_changed_metadata_and_tampered_provenance(journal, tamper):
    client, base, folder, events, _source = journal
    event = quick_observation(client, base, events)
    edited = (
        client.patch(
            base + "/sheet",
            json={
                "expected_layout": sheet(client, base)["revision"],
                "cells": [cell(event, "description", "Manual description")],
            },
        )
        .raise_for_status()
        .json()
    )
    inverse = edited["inverse"]
    if tamper == "cells":
        inverse["cells"] = []
    elif tamper:
        inverse["restore"]["records"][0]["value"]["field_sources"] = {}
    else:
        client.app.state.library.row_mark(base.split("/")[3], 0, 1, "L", "Low", "H")
    before = ws.path_of(folder).read_bytes()
    result = client.patch(base + "/sheet", json=inverse)
    assert result.status_code == (400 if tamper else 409), result.text
    assert ws.path_of(folder).read_bytes() == before


def test_undo_cannot_restore_quick_only_over_another_writers_custom_work(journal):
    client, base, folder, events, _source = journal
    event = quick_observation(client, base, events)
    initial = sheet(client, base)
    first, second = "custom_" + "3" * 32, "custom_" + "4" * 32
    columns = initial["columns"] + [
        {"key": key, "label": label, "width": 200, "hidden": False, "frozen": False}
        for key, label in [(first, "First decision"), (second, "Second decision")]
    ]
    added = (
        client.patch(
            base + "/sheet", json={"expected_layout": initial["revision"], "columns": columns}
        )
        .raise_for_status()
        .json()
    )
    edited = (
        client.patch(
            base + "/sheet",
            json={
                "expected_layout": added["sheet"]["revision"],
                "cells": [cell(event, first, "First writer")],
            },
        )
        .raise_for_status()
        .json()
    )
    client.patch(
        base + "/sheet",
        json={
            "expected_layout": added["sheet"]["revision"],
            "cells": [cell(event, second, "Second writer")],
        },
    ).raise_for_status()
    before = ws.path_of(folder).read_bytes()
    result = client.patch(base + "/sheet", json=edited["inverse"])
    assert result.status_code == 409, result.text
    assert ws.path_of(folder).read_bytes() == before
    client.app.state.library.row_mark(base.split("/")[3], 0, 1, "", "", "H")
    saved = next(item for item in ws.load(folder)["evidence_events"] if item["id"] == event["id"])
    assert saved["sheet_values"][second] == "Second writer"
