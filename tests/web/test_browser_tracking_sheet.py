"""Spreadsheet gestures act on observation IDs and retain the detailed journal."""

import httpx
import pytest
from playwright.sync_api import expect


def open_sheet(page):
    page.get_by_role("tab", name="Actions & tracking", exact=True).click()
    page.get_by_role("tab", name="Investigation log", exact=True).click()
    page.get_by_role("button", name="Spreadsheet", exact=True).click(timeout=1500)
    expect(page.locator("#tracking-sheet-grid")).to_be_visible()
    expect(page.locator("#tracking-sheet-grid tbody tr")).to_have_count(4)


@pytest.fixture()
def journal_page(page, server):
    case = page.evaluate("state.openCase.id")
    for row in range(1, 5):
        reply = httpx.post(
            f"{server[0]}/api/cases/{case}/tracking/events",
            json={
                "analysis": 0,
                "row": row,
                "description": f"Observation {row}",
                "tags": ["Review"],
            },
        )
        reply.raise_for_status()
    open_sheet(page)
    return page, server[0], case


def sheet_cell(page, event, field):
    return page.locator(
        f'#tracking-sheet-grid [data-sheet-event="{event}"][data-sheet-field="{field}"]'
    )


def first_ids(page):
    return page.locator("#tracking-sheet-grid tbody tr").evaluate_all(
        "rows => rows.map(row => row.dataset.event)"
    )


def test_inline_edit_keyboard_undo_redo_and_existing_log(journal_page):
    page, _base, _case = journal_page
    event = first_ids(page)[0]
    cell = sheet_cell(page, event, "comment")
    cell.dblclick()
    editor = page.locator("#tracking-sheet-editor")
    editor.fill("Reviewed from spreadsheet")
    editor.press("Enter")
    expect(cell).to_have_text("Reviewed from spreadsheet")
    expect(page.locator("#tracking-sheet-status")).to_have_text("Saved")
    page.keyboard.press("Control+z")
    expect(cell).to_have_text("")
    page.keyboard.press("Control+Shift+z")
    expect(cell).to_have_text("Reviewed from spreadsheet")
    page.get_by_role("button", name="Log", exact=True).click()
    expect(page.locator("#tracking-rows")).to_contain_text("Reviewed from spreadsheet")


def test_rectangular_multiline_paste_is_saved_and_undone_as_one_action(journal_page):
    page, _base, _case = journal_page
    first, second = first_ids(page)[:2]
    before_first = sheet_cell(page, first, "machine").inner_text()
    before_second = sheet_cell(page, second, "machine").inner_text()
    sheet_cell(page, first, "machine").click()
    page.evaluate("navigator.clipboard.writeText('WK-X\\t\"line one\\nline two\"\\nWK-Y\\tNext')")
    page.keyboard.press("Control+v")
    expect(sheet_cell(page, first, "machine")).to_have_text("WK-X")
    expect(sheet_cell(page, first, "comment")).to_have_text("line one\nline two")
    expect(sheet_cell(page, second, "machine")).to_have_text("WK-Y")
    expect(sheet_cell(page, second, "comment")).to_have_text("Next")
    page.keyboard.press("Control+z")
    expect(sheet_cell(page, first, "machine")).to_have_text(before_first)
    expect(sheet_cell(page, second, "machine")).to_have_text(before_second)
    expect(sheet_cell(page, first, "comment")).to_have_text("")


def test_paste_keeps_a_final_explicitly_empty_cell(journal_page):
    page, _base, _case = journal_page
    first, second = first_ids(page)[:2]
    target = sheet_cell(page, first, "comment")
    target.click()
    page.evaluate("navigator.clipboard.writeText('First\\nPrevious')")
    page.keyboard.press("Control+v")
    expect(sheet_cell(page, second, "comment")).to_have_text("Previous")
    target.click()
    page.evaluate("navigator.clipboard.writeText('Revised\\n\"\"')")
    page.keyboard.press("Control+v")
    expect(target).to_have_text("Revised")
    expect(sheet_cell(page, second, "comment")).to_have_text("")


def test_sort_by_instant_across_a_repeated_local_hour(journal_page):
    page, base, case = journal_page
    events_url = f"{base}/api/cases/{case}/tracking/events"
    observations = []
    for row, date in ((1, "2026-10-25T00:50:00Z"), (2, "2026-10-25T01:10:00Z")):
        response = httpx.post(events_url, json={"analysis": 0, "row": row, "time": date})
        response.raise_for_status()
        observations.append(response.json()["id"])
    page.reload()
    page.evaluate(
        "async id => { await openCase(id); state.openCase.display_timezone = 'Europe/Paris'; }",
        case,
    )
    open_sheet(page)
    page.locator('[data-sheet-sort="time"]').click()
    ordered = [identifier for identifier in first_ids(page) if identifier in observations]
    assert ordered == observations
    expect(sheet_cell(page, observations[0], "time")).to_contain_text("02:50")
    expect(sheet_cell(page, observations[1], "time")).to_contain_text("02:10")


def test_custom_column_literal_text_and_column_controls_persist(journal_page):
    page, base, case = journal_page
    page.get_by_role("button", name="Add column…", exact=True).click()
    page.locator("#ask-input").fill("Decision")
    page.locator('[data-act="ask-ok"]').click()
    header = page.get_by_role("button", name="Sort Decision", exact=True)
    expect(header).to_be_visible()
    key = header.get_attribute("data-sheet-sort")
    event = first_ids(page)[0]
    cell = sheet_cell(page, event, key)
    cell.dblclick()
    page.locator("#tracking-sheet-editor").fill('<img src=x onerror="alert(1)">')
    page.locator("#tracking-sheet-editor").press("Enter")
    expect(cell).to_have_text('<img src=x onerror="alert(1)">')
    assert cell.locator("img").count() == 0
    page.get_by_role("button", name="Columns…", exact=True).click()
    dialog = page.locator("#tracking-sheet-columns-modal")
    dialog.get_by_label("Name of Decision", exact=True).fill("Analyst decision")
    dialog.get_by_label("Freeze Decision", exact=True).check()
    dialog.get_by_role("button", name="Apply columns", exact=True).click()
    expect(page.get_by_role("button", name="Sort Analyst decision", exact=True)).to_be_visible()
    result = httpx.get(f"{base}/api/cases/{case}/tracking/sheet").raise_for_status().json()
    saved = next(column for column in result["columns"] if column["key"] == key)
    assert saved["frozen"] and saved["label"] == "Analyst decision"
    events = httpx.get(f"{base}/api/cases/{case}/tracking").json()["events"]
    assert (
        next(item for item in events if item["id"] == event)["sheet_values"][key]
        == '<img src=x onerror="alert(1)">'
    )


def test_concurrent_change_preserves_server_value_and_keeps_unsaved_editor(journal_page):
    page, base, case = journal_page
    event = first_ids(page)[0]
    cell = sheet_cell(page, event, "comment")
    layout = httpx.get(f"{base}/api/cases/{case}/tracking/sheet").json()
    httpx.patch(
        f"{base}/api/cases/{case}/tracking/sheet",
        json={
            "expected_layout": layout["revision"],
            "cells": [{"id": event, "field": "comment", "value": "Other window", "expected": ""}],
        },
    ).raise_for_status()
    cell.dblclick()
    page.locator("#tracking-sheet-editor").fill("My unsaved draft")
    page.locator("#tracking-sheet-editor").press("Enter")
    expect(page.locator("#tracking-sheet-status")).to_contain_text("changed in another window")
    expect(page.locator("#tracking-sheet-editor")).to_have_value("My unsaved draft")
    saved = httpx.get(f"{base}/api/cases/{case}/tracking/events/{event}").json()
    assert saved["comment"] == "Other window"


@pytest.mark.parametrize("editor_kind", ["cell", "bar"])
def test_refresh_during_edit_does_not_replace_the_original_cell_expectation(
    journal_page, editor_kind
):
    page, base, case = journal_page
    event = first_ids(page)[0]
    sheet_cell(page, event, "comment").click()
    if editor_kind == "cell":
        sheet_cell(page, event, "comment").dblclick()
    editor = page.locator(
        "#tracking-sheet-editor" if editor_kind == "cell" else "#tracking-sheet-value"
    )
    editor.fill("My unsaved draft")
    layout = httpx.get(f"{base}/api/cases/{case}/tracking/sheet").json()
    httpx.patch(
        f"{base}/api/cases/{case}/tracking/sheet",
        json={
            "expected_layout": layout["revision"],
            "cells": [{"id": event, "field": "comment", "value": "Other window", "expected": ""}],
        },
    ).raise_for_status()
    page.evaluate("refreshTracking()")
    editor.press("Enter")
    expect(page.locator("#tracking-sheet-status")).to_contain_text("changed in another window")
    expect(editor).to_have_value("My unsaved draft")
    assert (
        httpx.get(f"{base}/api/cases/{case}/tracking/events/{event}").json()["comment"]
        == "Other window"
    )


def test_undo_crosses_column_changes_without_losing_earlier_cell_history(journal_page):
    page, _base, _case = journal_page
    event = first_ids(page)[0]
    cell = sheet_cell(page, event, "comment")
    cell.dblclick()
    page.locator("#tracking-sheet-editor").fill("Before column change")
    page.locator("#tracking-sheet-editor").press("Enter")
    expect(cell).to_have_text("Before column change")
    page.get_by_role("button", name="Add column…", exact=True).click()
    page.locator("#ask-input").fill("Temporary column")
    page.locator('[data-act="ask-ok"]').click()
    expect(page.get_by_role("button", name="Sort Temporary column", exact=True)).to_be_visible()
    page.get_by_role("button", name="Undo", exact=True).click()
    expect(page.get_by_role("button", name="Sort Temporary column", exact=True)).to_have_count(0)
    page.get_by_role("button", name="Undo", exact=True).click()
    expect(cell).to_have_text("")
    page.get_by_role("button", name="Redo", exact=True).click()
    expect(cell).to_have_text("Before column change")
    page.get_by_role("button", name="Redo", exact=True).click()
    expect(page.get_by_role("button", name="Sort Temporary column", exact=True)).to_be_visible()


def test_column_fill_and_shift_range_fill_down_can_be_undone(journal_page):
    page, _base, _case = journal_page
    identifiers = first_ids(page)
    page.locator('[data-sheet-select-column="comment"]').click()
    page.evaluate('navigator.clipboard.writeText("Reviewed all")')
    page.keyboard.press("Control+v")
    for event in identifiers:
        expect(sheet_cell(page, event, "comment")).to_have_text("Reviewed all")
    page.keyboard.press("Control+z")
    for event in identifiers:
        expect(sheet_cell(page, event, "comment")).to_have_text("")
    sheet_cell(page, identifiers[0], "comment").dblclick()
    page.locator("#tracking-sheet-editor").fill("Fill from top")
    page.locator("#tracking-sheet-editor").press("Enter")
    expect(sheet_cell(page, identifiers[0], "comment")).to_have_text("Fill from top")
    sheet_cell(page, identifiers[0], "comment").click()
    sheet_cell(page, identifiers[-1], "comment").click(modifiers=["Shift"])
    page.keyboard.press("Control+d")
    for event in identifiers:
        expect(sheet_cell(page, event, "comment")).to_have_text("Fill from top")
    page.keyboard.press("Control+z")
    for event in identifiers[1:]:
        expect(sheet_cell(page, event, "comment")).to_have_text("")


def test_source_cells_refuse_editing_and_paste(journal_page):
    page, base, case = journal_page
    event = first_ids(page)[0]
    before = httpx.get(f"{base}/api/cases/{case}/tracking/events/{event}").json()["origin"]
    sheet_cell(page, event, "description").click()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("F2")
    expect(page.locator("#tracking-sheet-editor")).to_have_count(0)
    expect(page.locator("#tracking-sheet-status")).to_contain_text("read-only")
    page.evaluate('navigator.clipboard.writeText("Replace source")')
    page.keyboard.press("Control+v")
    expect(page.locator("#tracking-sheet-status")).to_contain_text("read-only")
    after = httpx.get(f"{base}/api/cases/{case}/tracking/events/{event}").json()["origin"]
    assert after == before


def test_saving_an_unchanged_cell_does_not_add_an_undo_step(journal_page):
    page, _base, _case = journal_page
    event = first_ids(page)[0]
    sheet_cell(page, event, "time").dblclick()
    page.locator("#tracking-sheet-editor").press("Enter")
    expect(page.locator("#tracking-sheet-editor")).to_have_count(0)
    expect(page.get_by_role("button", name="Undo", exact=True)).to_be_disabled()


def test_case_switch_clears_the_value_bar_before_the_next_log_arrives(journal_page, server):
    from conftest import make_case

    page, base, _case = journal_page
    event = first_ids(page)[0]
    sheet_cell(page, event, "description").click()
    assert page.locator("#tracking-sheet-value").input_value().startswith("Observation")
    other_name = "Other spreadsheet case"
    other = make_case(server, other_name, "Name,Value\nOther,1\n")
    page.evaluate("loadCases()")
    next_log = httpx.get(f"{base}/api/cases/{other}/tracking").json()
    held = []
    page.route(f"**/api/cases/{other}/tracking?*", lambda route: held.append(route))
    try:
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=other_name, exact=True).dblclick()
        page.get_by_role("tab", name="Actions & tracking", exact=True).click()
        page.get_by_role("tab", name="Investigation log", exact=True).click()
        expect(page.locator("#tracking-sheet-value")).to_have_value("")
        expect(page.locator("#tracking-sheet-value")).to_be_disabled()
    finally:
        for route in held:
            route.fulfill(json=next_log)


def test_removed_observation_keeps_the_unsaved_draft_instead_of_silently_discarding_it(
    journal_page,
):
    page, base, case = journal_page
    event = first_ids(page)[0]
    sheet_cell(page, event, "comment").dblclick()
    page.locator("#tracking-sheet-editor").fill("Draft to keep")
    httpx.delete(f"{base}/api/cases/{case}/tracking/events/{event}").raise_for_status()
    page.evaluate("refreshTracking()")
    page.locator("#tracking-sheet-editor").press("Enter")
    expect(page.locator("#tracking-sheet-status")).to_contain_text("no longer")
    expect(page.locator("#tracking-sheet-editor")).to_have_value("Draft to keep")
    page.locator("#tracking-sheet-editor").press("Escape")
    expect(page.locator("#tracking-sheet-editor")).to_have_count(0)
    expect(page.locator("#tracking-sheet-grid tbody tr")).to_have_count(3)


def test_sorted_filtered_edits_follow_observation_ids_and_columns_survive_reload(journal_page):
    page, base, case = journal_page
    original = first_ids(page)
    page.get_by_role("button", name="Sort Description", exact=True).click()
    page.get_by_role("button", name="Sort Description", exact=True).click()
    assert first_ids(page) == list(reversed(original))
    page.get_by_label("Filter Description", exact=True).fill("Observation 2")
    expect(page.locator("#tracking-sheet-grid tbody tr")).to_have_count(1)
    sheet_cell(page, original[1], "comment").dblclick()
    page.locator("#tracking-sheet-editor").fill("Only the filtered observation")
    page.locator("#tracking-sheet-editor").press("Enter")
    expect(sheet_cell(page, original[1], "comment")).to_have_text("Only the filtered observation")
    page.get_by_label("Filter Description", exact=True).fill("")
    expect(page.locator("#tracking-sheet-grid tbody tr")).to_have_count(4)
    page.get_by_role("button", name="Columns…", exact=True).click()
    dialog = page.locator("#tracking-sheet-columns-modal")
    dialog.get_by_label("Show Information source", exact=True).uncheck()
    dialog.get_by_label("Freeze Description", exact=True).check()
    dialog.get_by_label("Width of Description", exact=True).fill("270")
    dialog.get_by_role("button", name="Move Comments earlier", exact=True).click()
    dialog.get_by_role("button", name="Apply columns", exact=True).click()
    expect(sheet_cell(page, original[0], "source")).to_have_count(0)
    page.reload()
    page.evaluate("id => openCase(id)", case)
    page.get_by_role("tab", name="Actions & tracking", exact=True).click()
    page.get_by_role("tab", name="Investigation log", exact=True).click()
    expect(page.locator("#tracking-sheet-grid")).to_be_visible()
    expect(sheet_cell(page, original[1], "comment")).to_have_text("Only the filtered observation")
    expect(sheet_cell(page, original[0], "source")).to_have_count(0)
    header = page.locator('th[data-sheet-col="description"]')
    expect(header).to_have_class(__import__("re").compile("sheet-frozen"))
    saved = httpx.get(f"{base}/api/cases/{case}/tracking/sheet").json()["columns"]
    assert next(column for column in saved if column["key"] == "description")["width"] == 270
    assert [column["key"] for column in saved].index("comment") < [
        column["key"] for column in saved
    ].index("machine")
    events = httpx.get(f"{base}/api/cases/{case}/tracking").json()["events"]
    assert [event["id"] for event in events if event["comment"]] == [original[1]]


def test_tab_wraps_to_the_next_observation(journal_page):
    page, _base, _case = journal_page
    first, second = first_ids(page)[:2]
    sheet_cell(page, first, "comment").click()
    page.keyboard.press("Tab")
    expect(sheet_cell(page, second, "time")).to_have_class(__import__("re").compile("sheet-focus"))


def test_cut_copies_literal_values_then_clears_and_can_be_undone(journal_page):
    page, _base, _case = journal_page
    event = first_ids(page)[0]
    cell = sheet_cell(page, event, "comment")
    cell.dblclick()
    page.locator("#tracking-sheet-editor").fill('Two\n"quoted" lines')
    page.locator("#tracking-sheet-editor").press("Enter")
    expect(cell).to_have_text('Two\n"quoted" lines')
    cell.click()
    page.keyboard.press("Control+x")
    expect(cell).to_have_text("")
    assert page.evaluate("navigator.clipboard.readText()") == '"Two\n""quoted"" lines"'
    page.keyboard.press("Control+z")
    expect(cell).to_have_text('Two\n"quoted" lines')


def test_long_text_wraps_and_can_be_collapsed_without_losing_its_content(journal_page):
    page, _base, _case = journal_page
    event = first_ids(page)[0]
    cell = sheet_cell(page, event, "comment")
    long_text = "Long analyst observation with supporting context. " * 12
    cell.dblclick()
    page.locator("#tracking-sheet-editor").fill(long_text)
    page.locator("#tracking-sheet-editor").press("Enter")
    expect(cell).to_have_text(long_text)
    wrap = page.get_by_role("checkbox", name="Wrap text", exact=True)
    expect(wrap).to_be_checked()
    wrapped = cell.evaluate("cell => cell.getBoundingClientRect().height")
    assert wrapped > 60
    wrap.uncheck()
    assert cell.evaluate("cell => cell.getBoundingClientRect().height") < wrapped
    assert cell.evaluate("cell => cell.scrollWidth > cell.clientWidth")
    cell.click()
    expect(page.locator("#tracking-sheet-value")).to_have_value(long_text.strip())
    wrap.check()
    assert cell.evaluate("cell => cell.getBoundingClientRect().height") == wrapped
