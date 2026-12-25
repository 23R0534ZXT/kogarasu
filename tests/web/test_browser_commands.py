"""Every command the Host offers, run with a real mouse, judged by what it does to the grid.

A command that opens without an error is not a command that works. Each test below presses a
command on a case with known rows and asserts the effect an analyst would see: the rows that are
left, the marks, the notes, the order, the columns, the groups.

Skipped without Playwright and a Chromium; never failed for lack of them.
"""

import csv
import os

import httpx
import pytest
from _audit import (
    ROWS,
    answer,
    command,
    pick_import_source,
    rows,
    select,
    total,
)
from _audit import cell as _cell
from _audit import column_values as _column_values
from _audit import context as _context
from _audit import headers as _headers
from _audit import import_more as _import_more
from _browser import browser_page
from conftest import make_case

# -- Edit ------------------------------------------------------------------------------------


def test_mark_and_unmark_the_selection(page):
    select(page, 0, 1, 2)
    command(page, "mark-selection")
    page.wait_for_function("document.querySelectorAll('#body .cb.marked').length === 3")
    command(page, "unmark-selection")
    page.wait_for_function("document.querySelectorAll('#body .cb.marked').length === 0")


def test_a_pending_selection_marks_only_the_original_case(page, server):
    first = page.evaluate("state.openCase.id")
    name = "Another case with the same row IDs"
    second = make_case(server, name, "User\nalice\nbob\n")
    source = f"{server[0]}/api/cases/{first}/analyses/0"
    held = []
    page.route(f"{source}/bookmark", lambda route: held.append(route), times=1)
    select(page, 0, 1)
    with page.expect_request(f"{source}/bookmark"):
        command(page, "mark-selection")
    page.get_by_role("tab", name="Cases", exact=True).click()
    command(page, "refresh-cases")
    page.get_by_role("cell", name=name, exact=True).dblclick()
    page.wait_for_function("id => state.openCase.id === id && rowsRequest === null", arg=second)
    with page.expect_response(
        lambda response: response.url.endswith("/bookmark")
        and response.request.post_data_json["row_id"] == 2
    ):
        held[0].continue_()
    assert len(httpx.get(f"{source}/bookmarks").json()["bookmarks"]) == 2
    other = httpx.get(f"{server[0]}/api/cases/{second}/analyses/0/bookmarks")
    assert other.json()["bookmarks"] == []
    assert page.locator("#body .cb.marked").count() == 0


def test_the_bookmarks_button_keeps_only_the_marked_rows(page):
    select(page, 0, 1)
    command(page, "mark-selection")
    page.wait_for_function("document.querySelectorAll('#body .cb.marked').length === 2")
    page.click('button:text-is("Bookmarks")')
    page.click("#case-bookmark-current-filter")
    page.wait_for_function("document.querySelectorAll('#body tr[data-row]').length === 2")
    page.click('button:text-is("Bookmarks")')
    page.click("#case-bookmark-current-filter")
    page.wait_for_function("document.querySelectorAll('#body tr[data-row]').length > 2")
    select(page, 0, 1)
    command(page, "unmark-selection")


def test_a_note_is_added_then_replaced(page):
    """A selection's note is the note of its bookmarks, as in the desktop."""
    mark = "#body tr[data-row] >> nth=3 >> .cb"
    select(page, 3)
    command(page, "note-selection")
    answer(page, "first lead")
    page.wait_for_function("document.querySelectorAll('#body .cb.marked').length === 1")
    assert page.get_attribute(mark, "title") == "first lead"
    command(page, "note-selection")
    answer(page, "second lead")
    page.wait_for_function(
        "document.querySelector('#body .cb.marked').title === 'first lead\\nsecond lead'"
    )
    command(page, "note-replace")
    answer(page, "only this")
    page.wait_for_function("document.querySelector('#body .cb.marked').title === 'only this'")


def test_copy_the_rows_puts_them_on_the_clipboard(page):
    select(page, 0, 1)
    command(page, "copy-row")
    page.wait_for_function("document.getElementById('status').innerText.length > 0")
    text = page.evaluate("navigator.clipboard.readText()")
    assert "PC01" in text and "alice" in text and "bob" in text
    assert len(text.strip().splitlines()) >= 2


# -- Filters ---------------------------------------------------------------------------------


def test_add_a_filter_keeps_the_rows_that_contain_the_value_and_clear_brings_them_back(page):
    assert total(page) == ROWS
    command(page, "add-filter")
    answer(page, "User")
    answer(page, "bob")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 20')")
    assert rows(page) == 20
    command(page, "clear-filters")
    page.wait_for_function(f"document.getElementById('pageinfo').innerText.includes('/ {ROWS}')")


def test_filter_on_the_active_cell_keeps_that_value(page):
    page.locator("#body tr[data-row] td[data-cell='2']").first.click()
    value = page.locator("#body tr[data-row] td[data-cell='2']").first.inner_text()
    command(page, "filter-active-cell")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 20')")
    cells = page.eval_on_selector_all(
        "#body td[data-cell='2']", "els => [...new Set(els.map(e => e.innerText))]"
    )
    assert cells == [value]
    command(page, "clear-filters")


def test_the_advanced_filter_combines_conditions(page):
    command(page, "expression-andor")
    page.wait_for_selector("#expr-modal.show, .modal.show .dialog")
    dialog = page.locator(".modal.show .dialog")
    selects = dialog.locator("select")
    selects.nth(1).select_option(label="User")
    selects.nth(2).select_option("eq")
    dialog.locator("input").first.fill("alice")
    dialog.locator("[data-expr-add]").click()
    second = dialog.locator(".expr-row").last
    second.locator("[data-expr-col]").select_option(label="Host")
    second.locator("[data-expr-op]").select_option("eq")
    second.locator("[data-expr-value]").fill("PC02")
    dialog.locator('[data-act="expr-apply"]').click()
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 5 row')")
    assert set(_column_values(page, "User")) == {"alice"}
    assert set(_column_values(page, "Host")) == {"PC02"}
    command(page, "expression-andor")
    page.locator('.modal.show [data-act="expr-clear"]').click()
    page.wait_for_function(f"document.getElementById('pageinfo').innerText.includes('/ {ROWS}')")


def test_ctrl_click_adds_a_row_and_a_second_ctrl_click_takes_it_out(page):
    select(page, 0, 1, 2)
    assert page.locator("#body tr.sel").count() == 3
    page.locator("#body tr[data-row]").nth(1).locator("td[data-cell]").first.click(
        modifiers=["Control"]
    )
    assert page.locator("#body tr.sel").count() == 2
    page.locator("#body tr[data-row]").nth(4).locator("td[data-cell]").first.click(
        modifiers=["Shift"]
    )
    assert page.locator("#body tr.sel").count() == 4  # the range runs from the anchor


# -- View ------------------------------------------------------------------------------------


def test_group_by_lists_the_values_with_their_counts_and_back_returns(page):
    from playwright.sync_api import expect

    command(page, "group-column")
    page.locator("#group-levels").get_by_role("checkbox", name="User", exact=True).check()
    page.click('[data-act="group-apply"]')
    page.wait_for_selector("#body tr[data-group]")
    groups = page.eval_on_selector_all(
        "#body tr[data-group]",
        "els => els.map(e => [e.dataset.group, e.querySelector('.group-count')?.innerText])",
    )
    assert sorted(groups) == [["alice", "20"], ["bob", "20"], ["carol", "20"]]
    page.click('#body tr[data-group="bob"]')
    expect(page.locator("#body tr[data-row]")).to_have_count(20)
    assert set(_column_values(page, "User")) == {"bob"}
    command(page, "group-column")
    page.click('[data-act="group-remove"]')
    expect(page.locator("#body tr[data-row]")).to_have_count(ROWS)


def test_grouping_stacks_levels_and_a_level_can_be_removed(page):
    command(page, "group-column")
    page.locator("#group-levels").get_by_role("checkbox", name="User", exact=True).check()
    page.click('[data-act="group-apply"]')
    page.wait_for_selector("#body tr[data-group]")
    command(page, "group-column")
    page.locator("#group-levels").get_by_role("checkbox", name="Host", exact=True).check()
    page.click('[data-act="group-apply"]')
    page.wait_for_function("document.querySelectorAll('#group-chips .gchip').length === 2")
    assert page.locator("#group-chips .gchip").count() == 2
    page.click("#group-chips .gchip >> nth=0 >> .gx")
    page.wait_for_function("document.querySelectorAll('#group-chips .gchip').length === 1")
    assert page.locator("#group-chips .gchip").count() == 1
    command(page, "group-column")
    page.click('[data-act="group-remove"]')
    page.wait_for_function(f"document.querySelectorAll('#body tr[data-row]').length === {ROWS}")


def test_group_summaries_add_a_column_of_counts_per_group(page):
    command(page, "group-column")
    page.locator("#group-levels").get_by_role("checkbox", name="Host", exact=True).check()
    page.click('[data-act="group-apply"]')
    page.wait_for_selector("#body tr[data-group]")
    command(page, "summaries")
    page.click("#summary-add")
    page.click("#summary-apply")
    page.wait_for_function("document.querySelectorAll('#head tr:first-child th').length > 4")
    command(page, "group-column")
    page.click('[data-act="group-remove"]')


def test_grouping_orders_multiple_levels_and_shows_each_branch(page):
    command(page, "group-column")
    levels = page.locator("#group-levels")
    levels.get_by_role("checkbox", name="Host", exact=True).check()
    levels.get_by_role("checkbox", name="User", exact=True).check()
    levels.get_by_role("button", name="Move User up", exact=True).click()
    page.click('[data-act="group-apply"]')
    assert page.locator("#group-chips .gname").all_text_contents() == ["User", "Host"]
    page.locator('#body tr[data-group="bob"]').locator(".group-focus").click()
    page.locator("#head tr").first.get_by_role("columnheader", name="Host", exact=True).wait_for()
    child = page.locator("#body tr[data-group]").first
    host = child.get_attribute("data-value")
    child.locator(".group-focus").click()
    page.wait_for_selector("#body tr[data-row]")
    assert set(_column_values(page, "User")) == {"bob"}
    assert set(_column_values(page, "Host")) == {host}
    assert page.locator("#group-path").inner_text() == f"User: bob › Host: {host}"
    command(page, "expand-groups")
    page.wait_for_function(f"document.querySelectorAll('#body tr[data-row]').length === {ROWS}")
    expanded = page.locator("#body .outline-group").all_text_contents()
    assert all(
        any(f"User: {user}" in heading for heading in expanded)
        for user in ("alice", "bob", "carol")
    )
    assert any("Host:" in heading for heading in expanded)
    command(page, "collapse-groups")
    page.wait_for_function("document.querySelectorAll('#body tr[data-group]').length === 3")


def test_grouping_dialog_reorders_checked_columns_by_dragging(page):
    clear = page.locator("#group-clear")
    assert clear.is_hidden()
    command(page, "group-column")
    levels = page.locator("#group-levels")
    host = levels.get_by_role("checkbox", name="Host", exact=True)
    user = levels.get_by_role("checkbox", name="User", exact=True)
    host.check()
    user.check()
    user.locator("../..").drag_to(host.locator("../.."), target_position={"x": 12, "y": 3})
    page.locator('[data-act="group-apply"]').click()
    assert page.locator("#group-chips .gname").all_text_contents() == ["User", "Host"]
    page.locator('#body tr[data-group="bob"]').wait_for()
    clear.click()
    assert clear.is_hidden()


def test_dragging_the_bookmark_header_groups_rows_and_updates_when_a_mark_changes(page):
    select(page, 0, 1)
    command(page, "mark-selection")
    page.wait_for_function("document.querySelectorAll('#body .cb.marked').length === 2")

    header = page.get_by_role("columnheader", name="Bookmark status")
    header.drag_to(page.locator("#groupbar"))
    marked = page.locator('#body tr[data-group="Marked"]')
    unmarked = page.locator('#body tr[data-group="Unmarked"]')
    marked.wait_for()
    assert marked.locator(".group-count").inner_text() == "2"
    assert unmarked.locator(".group-count").inner_text() == str(ROWS - 2)

    marked.locator(".group-focus").click()
    page.locator("#body tr[data-row] .cb.marked").first.click(modifiers=["Shift"])
    page.wait_for_function("document.querySelectorAll('#body tr[data-row]').length === 1")
    assert page.locator("#group-path").inner_text() == "Bookmark status: Marked"
    command(page, "expand-groups")
    page.wait_for_function(f"document.querySelectorAll('#body tr[data-row]').length === {ROWS}")
    assert page.locator("#body .outline-group b").all_text_contents() == [
        "Bookmark status: Unmarked",
        "Bookmark status: Marked",
    ]
    assert page.locator("#body tr[data-row] .cb.marked").count() == 1


def test_columns_hides_and_shows_a_column(page):
    assert "Path" in _headers(page)
    command(page, "columns")
    box = page.locator('.modal.show .dialog label:has-text("Path") input[data-col]')
    box.uncheck()
    page.click('.modal.show [data-act="settings-close"]')
    page.wait_for_function(
        "![...document.querySelectorAll('#head tr:first-child th')].some(t => t.innerText.trim().startsWith('Path'))"
    )
    command(page, "columns")
    page.click('[data-act="columns-reset"]')
    page.click('.modal.show [data-act="settings-close"]')
    page.wait_for_function(
        "[...document.querySelectorAll('#head tr:first-child th')].some(t => t.innerText.trim().startsWith('Path'))"
    )


def test_column_search_keeps_hidden_columns_reachable(page):
    command(page, "columns")
    search = page.get_by_role("searchbox", name="Find a column")
    search.fill("PATH")
    assert page.locator("#columns-list label:visible [data-column-label]").all_text_contents() == [
        "Path"
    ]
    page.locator("#columns-list label:visible input[data-col]").uncheck()
    assert page.locator("#column-visibility").inner_text() == "1 hidden"
    search.fill("")
    page.check("#columns-hidden-only")
    assert page.locator("#columns-list [data-column-label]").all_text_contents() == ["Path"]
    page.uncheck("#columns-hidden-only")
    assert "Host" in page.locator("#columns-list [data-column-label]").all_text_contents()
    search.fill("does not exist")
    assert page.locator("#columns-no-match").is_visible()
    search.fill("path")
    assert not page.locator("#columns-list label:visible input[data-col]").is_checked()
    page.locator('[data-act="columns-reset"]').click()
    assert search.input_value() == "path"
    assert page.locator("#column-visibility").inner_text() == "0 hidden"
    assert "Path" in _headers(page)


def test_hide_empty_columns_checks_beyond_the_first_page_and_show_all_is_saved(page, server):
    from conftest import make_case

    csv = "Name,AlwaysEmpty,Later\n" + "".join(f"row {number},   ,\n" for number in range(260))
    make_case(server, "Sparse columns", csv + "last,,present\n")
    command(page, "refresh-cases")
    page.locator('[data-tab="cases"]').click()
    page.locator('#cases-body tr:has(td:text-is("Sparse columns")) td').first.dblclick()
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 261')")
    assert {"AlwaysEmpty", "Later"} <= set(_headers(page))
    command(page, "columns")
    page.click("#hide-empty-columns")
    page.wait_for_function(
        "document.getElementById('status').innerText === '1 empty column(s) hidden'"
    )
    assert "AlwaysEmpty" not in _headers(page) and "Later" in _headers(page)
    with page.expect_response(
        lambda response: response.url.endswith("/display")
        and response.request.method == "POST"
        and response.request.post_data_json["hidden"] == []
    ) as saved:
        page.click('[data-act="columns-reset"]')
    assert saved.value.ok and saved.value.json()["hidden"] == []
    assert "AlwaysEmpty" in _headers(page)


def test_multi_column_sort_orders_by_each_key_in_turn(page):
    command(page, "sort-priority")
    page.click("#sort-add")
    page.click("#sort-add")
    columns = page.locator(".modal.show select[data-sort-column]")
    directions = page.locator(".modal.show select[data-sort-direction]")
    columns.nth(0).select_option(label="User")
    directions.nth(0).select_option("asc")
    columns.nth(1).select_option(label="Event")
    directions.nth(1).select_option("desc")
    page.click("#sort-apply")
    page.wait_for_function("document.querySelectorAll('#body tr[data-row]').length > 0")
    page.wait_for_timeout(500)
    users = _column_values(page, "User")
    events = _column_values(page, "Event")
    pairs = list(zip(users, events, strict=True))
    assert users == sorted(users)
    for user in set(users):
        mine = [int(e) for u, e in pairs if u == user]
        assert mine == sorted(mine, reverse=True), (user, mine)


def test_row_details_and_the_artifact_panel_toggle(page):
    visible = lambda selector: page.evaluate(  # noqa: E731
        f"(() => {{ const e = document.querySelector('{selector}'); "
        "return !!e && e.offsetParent !== null && e.getBoundingClientRect().height > 0; })()"
    )
    assert visible("#artifacts")
    command(page, "toggle-artifacts")
    page.wait_for_function("document.querySelector('#artifacts').offsetParent === null")
    command(page, "toggle-artifacts")
    page.wait_for_function("document.querySelector('#artifacts').offsetParent !== null")
    assert visible("#details")
    command(page, "details-toggle")
    page.wait_for_function("document.querySelector('#details').offsetParent === null")
    command(page, "details-toggle")
    page.wait_for_function("document.querySelector('#details').offsetParent !== null")


def test_row_height_changes_the_height_of_the_rows(page):
    before = page.locator("#body tr[data-row]").first.bounding_box()["height"]
    command(page, "row-height")
    page.fill("#rowheight-rows", "60")
    page.click('[data-act="rowheight-apply"]')
    page.wait_for_function(
        f"document.querySelector('#body tr[data-row]').getBoundingClientRect().height > {before} + 10"
    )
    command(page, "row-height")
    page.fill("#rowheight-rows", "0")
    page.click('[data-act="rowheight-apply"]')


def test_reset_widths_restores_the_default_width_of_a_column(page):
    grip = page.locator("#head tr:first-child th .grip").nth(2)
    th = grip.locator("xpath=ancestor::th")
    index = page.evaluate(
        "el => [...el.closest('tr').children].indexOf(el.closest('th'))", grip.element_handle()
    )
    before = th.bounding_box()["width"]
    box = grip.bounding_box()
    page.mouse.move(box["x"] + 2, box["y"] + 5)
    page.mouse.down()
    page.mouse.move(box["x"] + 120, box["y"] + 5, steps=5)
    page.mouse.up()
    assert th.bounding_box()["width"] > before + 60
    command(page, "reset-widths")
    page.wait_for_function(
        f"Math.abs(document.querySelectorAll('#head tr:first-child th')[{index}].getBoundingClientRect().width - {before}) < 4"
    )


# -- The right-click menu of a cell, and the column headers -----------------------------------


def test_the_context_menu_copies_the_value_of_the_cell(page):
    _context(page, 1, 2, "copy-value")
    assert page.evaluate("navigator.clipboard.readText()") == "bob"


def test_the_context_menu_filters_on_a_value_and_excludes_it(page):
    _context(page, 0, 2, "filter-value")  # alice
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 20')")
    assert set(_column_values(page, "User")) == {"alice"}
    command(page, "clear-filters")
    _context(page, 0, 2, "exclude-value")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 40')")
    assert "alice" not in set(_column_values(page, "User"))
    command(page, "clear-filters")


def test_the_context_menu_sorts_ascending_and_descending(page):
    _context(page, 0, 3, "sort-asc")
    page.wait_for_function(
        "(() => { const v = [...document.querySelectorAll('#body td[data-cell=\"3\"]')]"
        ".map(e => +e.innerText); return v.length === 60 && v.every((x, i) => !i || v[i - 1] <= x); })()"
    )
    events = [int(v) for v in _column_values(page, "Event")]
    assert events == sorted(events)
    _context(page, 0, 3, "sort-desc")
    page.wait_for_function(
        "document.querySelector('#body tr[data-row] td[data-cell=\"3\"]').innerText === '4688'"
    )
    events = [int(v) for v in _column_values(page, "Event")]
    assert events == sorted(events, reverse=True)


def test_the_context_menu_groups_by_the_column_of_the_cell(page):
    _context(page, 0, 1, "group-by-column")
    page.wait_for_selector("#body tr[data-group]")
    assert page.locator("#body tr[data-group]").count() == 4
    command(page, "group-column")
    page.click('[data-act="group-remove"]')


def test_the_context_menu_hides_a_column_and_pins_another(page):
    _context(page, 0, 4, "hide-column")
    page.wait_for_function(
        "![...document.querySelectorAll('#head tr:first-child th')].some(t => t.innerText.trim() === 'Path')"
    )
    _context(page, 0, 1, "pin-column")
    page.wait_for_function("document.querySelectorAll('#head th.pinned-left').length > 0")
    _context(page, 0, 1, "pin-column")
    page.wait_for_function("document.querySelectorAll('#head th.pinned-left').length === 0")
    _context(page, 0, 3, "pin-column-right")
    page.wait_for_function("document.querySelectorAll('#head th.pinned-right').length > 0")
    _context(page, 0, 3, "pin-column-right")
    command(page, "columns")
    page.click('[data-act="columns-reset"]')
    page.click('.modal.show [data-act="settings-close"]')


def test_the_context_menu_marks_a_row_and_a_colour_rule_paints_what_it_matches(page):
    _cell(page, 2, 0).click()
    _context(page, 2, 0, "mark-selection")
    page.wait_for_function("document.querySelectorAll('#body .cb.marked').length === 1")
    _context(page, 2, 0, "unmark-selection")
    page.wait_for_function("document.querySelectorAll('#body .cb.marked').length === 0")
    _context(page, 1, 2, "rule-from-cell")  # bob
    page.wait_for_function(
        "[...document.querySelectorAll('#body tr[data-row]')].some(r => r.style.background)"
    )
    painted = page.eval_on_selector_all(
        "#body tr[data-row]",
        "rows => rows.filter(r => r.style.background).map(r => r.querySelector('td[data-cell=\"2\"]').innerText)",
    )
    assert painted and set(painted) == {"bob"}


def test_clicking_a_header_sorts_by_it_and_a_second_click_reverses(page):
    head = page.locator("#head tr:first-child th", has_text="Host")
    head.click()
    page.wait_for_function("document.querySelector('#head th.sorted') !== null")
    hosts = _column_values(page, "Host")
    assert hosts == sorted(hosts)
    page.locator("#head tr:first-child th", has_text="Host").click()
    page.wait_for_timeout(600)
    hosts = _column_values(page, "Host")
    assert hosts == sorted(hosts, reverse=True)


def test_a_column_filter_box_filters_that_column_only(page):
    page.fill('#head input[data-filter="2"]', "carol")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 20')")
    assert set(_column_values(page, "User")) == {"carol"}
    page.fill('#head input[data-filter="2"]', "")
    page.wait_for_function(f"document.getElementById('pageinfo').innerText.includes('/ {ROWS}')")


def test_the_search_box_searches_every_column_and_clear_resets_it(page):
    page.fill("#search", "C:\\Users\\bob\\f4.exe")
    page.press("#search", "Enter")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 1 ')")
    page.click('button:text-is("Clear the filters")')
    page.wait_for_function(f"document.getElementById('pageinfo').innerText.includes('/ {ROWS}')")
    assert page.input_value("#search") == ""


# -- Analysis --------------------------------------------------------------------------------


def test_highlight_text_marks_the_matches_in_the_cells(page):
    command(page, "highlight-text")
    answer(page, "alice")
    page.wait_for_selector("#body mark")
    marks = page.eval_on_selector_all(
        "#body mark", "els => [...new Set(els.map(e => e.innerText.toLowerCase()))]"
    )
    assert marks == ["alice"]


def test_a_date_condition_keeps_the_rows_of_that_day(page):
    command(page, "date-filter")
    page.select_option("#date-column", label="Time")
    page.select_option("#date-mode", "day")
    page.fill("#date-day", "2026-11-02")
    page.click("#date-add")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 12')")
    days = {v[:10] for v in _column_values(page, "Time")}
    assert days == {"2026-11-02"}
    command(page, "clear-filters")


def test_date_window_intersects_an_or_filter_and_covers_the_calendar_period(page):
    page.evaluate("""async () => {
      state.expression = {logic: "or", children: [
        {column: 2, operator: "eq", value: "alice"},
        {column: 2, operator: "eq", value: "bob"},
      ]};
      await loadRows(true);
    }""")
    assert total(page) == 40
    command(page, "date-filter")
    page.select_option("#date-column", label="Time")
    page.select_option("#date-mode", "day")
    page.fill("#date-day", "2026-11-02")
    for mode, interval in (
        ("month", ["2026-11-01", "2026-12-01"]),
        ("year", ["2026-01-01", "2027-01-01"]),
    ):
        page.select_option("#date-mode", mode)
        assert page.evaluate("dateCondition()[0].map(atom => atom.value)") == interval
    page.select_option("#date-mode", "day")
    page.click("#date-add")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 8')")
    assert {value[:10] for value in _column_values(page, "Time")} == {"2026-11-02"}
    assert set(_column_values(page, "User")) == {"alice", "bob"}


def test_a_derived_column_from_an_expression_joins_the_grid(page):
    command(page, "derived")
    page.fill("#derived-name", "HostLower")
    page.select_option("#derived-operation", "expression")
    page.fill("#derived-expression", "lower(Host)")
    page.click('[data-act="derived-add"]')
    page.wait_for_function(
        "[...document.querySelectorAll('#head tr:first-child th')].some(t => t.innerText.startsWith('HostLower'))"
    )
    assert set(_column_values(page, "HostLower")) == {"pc01", "pc02", "pc03", "pc04"}
    command(page, "derived-check")
    page.wait_for_selector(".modal.show .dialog")
    assert "HostLower" in page.inner_text(".modal.show .dialog")


def test_a_derived_column_converts_a_date_into_the_chosen_format(page):
    original = _column_values(page, "Time")
    command(page, "derived")
    page.fill("#derived-name", "Day")
    page.select_option("#derived-operation", "timestamp")
    page.select_option("#derived-source", label="Time")
    page.click('[data-act="derived-add"]')
    page.wait_for_function(
        "[...document.querySelectorAll('#head tr:first-child th')].some(t => t.innerText.startsWith('Day'))"
    )
    values = _column_values(page, "Day")
    assert values == [value.removesuffix("Z") + ".000000000Z" for value in original]


def test_the_cell_window_shows_the_whole_value_and_copies_it(page):
    _cell(page, 3, 4).click()
    command(page, "cell-json")
    page.wait_for_selector("#cell-modal.show")
    assert page.input_value("#cell-full") == "C:\\Users\\alice\\f3.exe"
    page.click('[data-act="cell-copy"]')
    page.wait_for_function("document.getElementById('status').innerText.includes('Cell copied')")
    assert page.evaluate("navigator.clipboard.readText()") == "C:\\Users\\alice\\f3.exe"


def test_provenance_gives_the_sha256_of_the_source_file(page, server):
    import hashlib

    _base, _root, evidence = server
    command(page, "integrity")
    page.wait_for_selector(".modal.show .dialog")
    page.wait_for_function(
        "/[0-9a-f]{64}/.test(document.querySelector('.modal.show .dialog').innerText)"
    )
    shown = set(__import__("re").findall(r"[0-9a-f]{64}", page.inner_text(".modal.show .dialog")))
    case = page.evaluate("state.openCase.id")
    expected = hashlib.sha256((evidence / case / "events.csv").read_bytes()).hexdigest()
    assert expected in shown, (shown, expected)


def test_reload_and_stop_keep_the_analysis_as_it_was(page):
    command(page, "stop-query")
    page.wait_for_function("document.getElementById('status').innerText.includes('No query')")
    command(page, "reload-analysis")
    page.wait_for_function(f"document.getElementById('pageinfo').innerText.includes('/ {ROWS}')")
    assert rows(page) == ROWS


def test_the_layout_leaves_as_a_file_and_comes_back(page, tmp_path):
    grip = page.locator("#head tr:first-child th .grip").nth(2)
    th = grip.locator("xpath=ancestor::th")
    index = page.evaluate(
        "el => [...el.closest('tr').children].indexOf(el.closest('th'))", grip.element_handle()
    )
    box = grip.bounding_box()
    page.mouse.move(box["x"] + 2, box["y"] + 5)
    page.mouse.down()
    page.mouse.move(box["x"] + 140, box["y"] + 5, steps=5)
    page.mouse.up()
    widened = th.bounding_box()["width"]
    with page.expect_download() as download:
        command(page, "layout-export")
    saved = tmp_path / "layout.json"
    download.value.save_as(str(saved))
    assert saved.stat().st_size > 2
    command(page, "reset-widths")
    page.wait_for_function(
        f"document.querySelectorAll('#head th')[{index}].getBoundingClientRect().width < {widened} - 40"
    )
    reset = th.bounding_box()["width"]
    with page.expect_file_chooser() as chooser:
        command(page, "layout-import")
    chooser.value.set_files(str(saved))
    # The table is laid out to fit its pane, so the stored width is a target, not a pixel count:
    # what the file brings back is a column wider than the default.
    page.wait_for_function(
        f"document.querySelectorAll('#head th')[{index}].getBoundingClientRect().width > {reset} + 40"
    )


def test_the_advanced_filter_offers_the_engines_operators_by_name(page):
    command(page, "expression-andor")
    options = page.eval_on_selector_all(
        ".modal.show [data-expr-op] option", "els => els.map(e => e.innerText)"
    )
    for wanted in (
        "Does not contain",
        "Regular expression (RE2)",
        "Date ≥ (ISO)",
        "Date < (ISO)",
        "Text >",
        "Named expression",
    ):
        assert wanted in options, options
    assert "contains" not in options, "the operators are named, not shown as codes"


def test_the_advanced_filter_applies_a_regular_expression_and_a_date_operator(page):
    command(page, "expression-andor")
    dialog = page.locator(".modal.show .dialog")
    dialog.locator("select").nth(1).select_option(label="Path")
    dialog.locator("[data-expr-op]").first.select_option("regex")
    dialog.locator("input").first.fill(r"\\bob\\f\d+\.exe$")
    dialog.locator('[data-act="expr-apply"]').click()
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 20')")
    assert set(_column_values(page, "User")) == {"bob"}
    command(page, "expression-andor")
    dialog = page.locator(".modal.show .dialog")
    dialog.locator("[data-expr-op]").first.select_option("date_before")
    dialog.locator("select").nth(1).select_option(label="Time")
    dialog.locator("input").first.fill("2026-11-02")
    dialog.locator('[data-act="expr-apply"]').click()
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 12')")
    assert {v[:10] for v in _column_values(page, "Time")} == {"2026-11-01"}


# -- Exporter --------------------------------------------------------------------------------


def _download(page, act, tmp_path, name):
    with page.expect_download(timeout=30000) as download:
        command(page, act)
    saved = tmp_path / name
    download.value.save_as(str(saved))
    return saved


def test_export_csv_gives_the_rows_the_grid_shows_with_the_names_on_screen(page, tmp_path):
    import csv

    command(page, "add-filter")
    answer(page, "User")
    answer(page, "bob")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 20')")
    saved = _download(page, "export-csv", tmp_path, "grid.csv")
    with open(saved, encoding="utf-8-sig", newline="") as handle:
        table = list(csv.reader(handle))
    # The export carries the visible columns, as the desktop's export does; the provenance and note
    # columns belong to the bookmarks-and-notes export.
    assert table[0] == ["Time", "Host", "User", "Event", "Path", "Src"], table[0]
    assert len(table) == 21, len(table)
    assert {row[2] for row in table[1:]} == {"bob"}
    assert table[1][4].startswith("C:\\Users\\bob\\"), "a value is exported as it is in the source"


def test_export_xlsx_is_a_workbook_with_the_same_rows(page, tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    saved = _download(page, "export-xlsx", tmp_path, "grid.xlsx")
    sheet = openpyxl.load_workbook(saved).active
    rows = list(sheet.iter_rows(values_only=True))
    assert list(rows[0])[:6] == ["Time", "Host", "User", "Event", "Path", "Src"], rows[0]
    assert len(rows) == ROWS + 1
    assert {row[2] for row in rows[1:]} == {"alice", "bob", "carol"}


def test_export_annotations_lists_the_bookmarks_and_the_notes(page, tmp_path):
    select(page, 0, 1)
    command(page, "mark-selection")
    page.wait_for_function("document.querySelectorAll('#body .cb.marked').length === 2")
    select(page, 2)
    command(page, "note-selection")
    answer(page, "check this one")
    page.wait_for_function("document.querySelectorAll('#body .cb.marked').length === 3")
    saved = _download(page, "export-annotations", tmp_path, "annotations.out")
    with saved.open(encoding="utf-8-sig", newline="") as stream:
        annotations = list(csv.DictReader(stream))
    assert [row["Fireblade_Bookmarked"].lower() for row in annotations].count("true") == 3
    assert [row["Fireblade_Note"] for row in annotations] == ["", "", "check this one"]


def test_an_empty_bookmark_export_never_reports_success(page):
    page.evaluate("""() => {
      window.exportMessages = [];
      const status = document.getElementById("status");
      new MutationObserver(() => exportMessages.push(status.textContent))
        .observe(status, { childList: true, characterData: true, subtree: true });
    }""")
    command(page, "export-annotations")
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('Nothing to export')"
    )
    assert not any("exported" in message for message in page.evaluate("exportMessages"))


def test_a_session_is_saved_and_opened_again(page, server, tmp_path):
    import json

    _import_more(page, server, "notes.csv", "User,Note\nalice,First\nbob,Second\n")
    page.locator("#tree [data-analysis]").filter(has_text="notes.csv").click()
    page.get_by_role("textbox", name="Filter Note", exact=True).wait_for()
    field = page.get_by_role("textbox", name="Filter User", exact=True)
    field.fill("alice")
    page.wait_for_function("state.total === 1 && rowsRequest === null")
    saved = _download(page, "session-save", tmp_path, "case.fireblade-session")
    document = json.loads(saved.read_text(encoding="utf-8"))
    assert document["format"] == "fireblade-session"
    assert document["documents"][document["active"]]["view"]["filters"][0]["value"] == "alice"

    command(page, "open-analyses")
    page.locator("[data-analysis-close]").nth(document["active"]).click()
    page.wait_for_function("state.openCase.analyses.length === 1 && rowsRequest === null")
    with page.expect_file_chooser() as chooser:
        command(page, "session-open")
    chooser.value.set_files(str(saved))
    page.wait_for_function(
        "document.getElementById('status').innerText.startsWith('Session opened: 2')"
    )
    assert field.input_value() == "alice"
    assert page.locator("#body tr[data-row]").count() == 1
    assert page.locator("#body tr[data-row]").first.get_by_text("First", exact=True).is_visible()
    assert page.locator("#tree [data-reopen]").count() == 0
    case_name = page.locator("#casecombo-label").inner_text()
    page.get_by_role("tab", name="Cases", exact=True).click()
    page.get_by_role("cell", name=case_name, exact=True).dblclick()
    page.wait_for_function(
        "state.total === 1 && rowsRequest === null && !document.querySelector('#analysis-view').hidden"
    )
    assert field.input_value() == "alice"
    assert page.locator("#pane-tabs .ptab.active").inner_text().startswith("notes.csv")


def test_the_portable_case_is_a_package_the_host_can_import_back(page, server, tmp_path):
    import zipfile

    saved = _download(page, "export-portable", tmp_path, "case.fireblade")
    assert zipfile.is_zipfile(saved)
    with zipfile.ZipFile(saved) as package:
        names = package.namelist()
    assert any(name.endswith("case.json") or "manifest" in name for name in names), names[:10]
    base, _root, _evidence = server
    answer = httpx.post(
        f"{base}/api/cases/import-package",
        files={"file": ("case.fireblade", saved.read_bytes(), "application/octet-stream")},
        timeout=60,
    )
    assert answer.status_code == 200, answer.text


# -- Timeline & correlations -------------------------------------------------------------------


def _timeline(page):
    page.click("#tab-timeline")
    page.click("#timeline-build")
    page.wait_for_function(
        "document.getElementById('timeline-view').innerText.includes('60 dated / 60 row(s)')",
        timeout=60000,
    )


def _timeline_rows(page):
    return page.locator("#timeline-rows tr").count()


def test_the_timeline_dates_every_row_of_the_analysis(page):
    _timeline(page)
    page.get_by_text("Source clocks", exact=True).click()
    field = page.get_by_label("Date column for events.csv", exact=True)
    field.wait_for(state="visible")
    assert field.is_visible()
    assert field.locator("option:checked").text_content() == "detected: Time"
    assert _timeline_rows(page) > 0
    first = page.locator("#timeline-rows tr").first.inner_text()
    assert "2026-11-01" in first and "events.csv" in first


def test_the_timeline_search_keeps_the_matching_events(page):
    _timeline(page)
    before = _timeline_rows(page)
    page.fill("#timeline-search", "carol")
    page.press("#timeline-search", "Enter")
    page.wait_for_function(
        "document.getElementById('timeline-view').innerText.includes('20 dated') "
        "|| document.getElementById('timeline-view').innerText.includes('/ 20')",
        timeout=60000,
    )
    texts = page.eval_on_selector_all("#timeline-rows tr", "els => els.map(e => e.innerText)")
    assert texts and all("carol" in text for text in texts), texts[:3]
    assert len(texts) < before


def test_the_timeline_exports_its_events(page, tmp_path):
    _timeline(page)
    with page.expect_download(timeout=30000) as download:
        page.click("#timeline-export")
    saved = tmp_path / "timeline.csv"
    download.value.save_as(str(saved))
    lines = saved.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0].startswith("Date_UTC,Analysis,Source,Source_row"), lines[0]
    assert "é" not in lines[0], "the header is English"
    assert len(lines) - 1 == ROWS, len(lines)


def test_zooming_the_timeline_narrows_the_window_and_fit_restores_it(page):
    _timeline(page)
    assert "whole extent" in page.inner_text("#timeline-view")
    page.click('[data-act="tl-zoom-in"]')
    page.wait_for_function(
        "!document.getElementById('timeline-view').innerText.includes('whole extent')"
    )
    page.click('[data-act="tl-fit"]')
    page.wait_for_function(
        "document.getElementById('timeline-view').innerText.includes('whole extent')"
    )


def test_a_timeline_row_opens_its_source_line_with_every_column(page):
    _timeline(page)
    page.locator("#timeline-rows tr").nth(3).click()
    page.click('[data-act="timeline-open-row"]')
    page.wait_for_selector("#source-row-modal.show")
    page.wait_for_function("document.getElementById('source-row-list').innerText.includes('Path')")
    text = page.inner_text("#source-row-list")
    for name in ("Time", "Host", "User", "Event", "Path", "Src"):
        assert name in text, text
    assert "C:\\Users\\" in text


# -- IOC hunting -----------------------------------------------------------------------------


def _hunt(page, text):
    command(page, "show-ioc", menu="findings")
    page.fill("#ioc-input", text)
    page.click("#ioc-scan")
    page.wait_for_function(
        "!document.getElementById('ioc-summary').innerText.includes('Nothing scanned yet')",
        timeout=60000,
    )


def test_an_indicator_hunt_finds_every_row_that_holds_it(page):
    _hunt(page, "10.0.0.2")
    summary = page.inner_text("#ioc-summary")
    assert "12" in summary, summary
    page.wait_for_selector("#ioc-rows tr")
    assert page.locator("#ioc-rows tr").count() >= 1
    assert "10.0.0.2" in page.inner_text("#ioc-view")


def test_an_indicator_that_is_nowhere_matches_nothing(page):
    _hunt(page, "203.0.113.99")
    page.wait_for_function(
        "document.getElementById('ioc-summary').innerText.includes('0 matching fields · 0 details kept')",
        timeout=30000,
    )
    assert page.locator("#ioc-rows tr[data-hit]").count() == 0


def test_the_hunt_exports_its_matches_and_its_summary(page, tmp_path):
    _hunt(page, "10.0.0.1\n10.0.0.3")
    page.wait_for_selector("#ioc-rows tr")
    with page.expect_download(timeout=30000) as matches:
        page.click('[data-act="ioc-export-matches"]')
    saved = tmp_path / "matches.csv"
    matches.value.save_as(str(saved))
    text = saved.read_text(encoding="utf-8-sig")
    assert "10.0.0.1" in text and "10.0.0.3" in text
    assert "10.0.0.2" not in text, "only what was hunted"
    with page.expect_download(timeout=30000) as summary:
        page.click('[data-act="ioc-export-summary"]')
    other = tmp_path / "summary.csv"
    summary.value.save_as(str(other))
    assert "10.0.0.1" in other.read_text(encoding="utf-8-sig")


def test_a_hunt_can_be_limited_to_the_filtered_rows(page):
    command(page, "add-filter")
    answer(page, "User")
    answer(page, "alice")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 20')")
    command(page, "show-ioc", menu="findings")
    page.fill("#ioc-input", "10.0.0.0")
    page.check("#ioc-filters")
    page.click("#ioc-scan")
    page.wait_for_function(
        "document.getElementById('ioc-summary').innerText.includes('4 details kept')"
    )
    page.uncheck("#ioc-filters")
    page.click("#ioc-scan")
    page.wait_for_function(
        "document.getElementById('ioc-summary').innerText.includes('12 details kept')"
    )


def test_the_reason_a_value_matched_is_in_english(page):
    _hunt(page, "10.0.0.4")
    page.wait_for_selector("#ioc-rows tr")
    assert "Normalised IP address" in page.inner_text("#ioc-rows")
    assert "Adresse" not in page.inner_text("#ioc-view")


def test_a_hunt_over_every_analysis_reads_them_all(page, server):
    _import_more(
        page, server, "proxy.csv", "Time,Url\n2026-11-01T10:00:00Z,http://evil.example/a\n"
    )
    command(page, "show-ioc", menu="findings")
    page.fill("#ioc-input", "evil.example\n10.0.0.1")
    page.uncheck("#ioc-all")  # the whole case is the default, as in the desktop
    page.click("#ioc-scan")
    page.wait_for_function("iocState.payload !== null", timeout=60000)
    assert page.evaluate("iocState.payload.per_analysis.length") == 1
    page.check("#ioc-all")
    page.click("#ioc-scan")
    page.wait_for_function(
        "iocState.payload && iocState.payload.per_analysis.length === 2", timeout=60000
    )
    assert page.evaluate("iocState.payload.per_analysis.every(item => item.complete)")
    assert "proxy.csv" in page.inner_text("#ioc-view")


def test_the_subdomain_option_decides_whether_a_parent_domain_matches_its_children(page, server):
    _import_more(page, server, "dns.csv", "Time,Query\n2026-11-01T10:00:00Z,mail.evil.example\n")
    page.click('.tabs .tab:text-is("Analyses")')
    page.click('#tree .node:has-text("dns.csv")')
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 1')")
    command(page, "show-ioc", menu="findings")
    page.fill("#ioc-input", "evil.example")
    page.check("#ioc-subdomains")
    page.click("#ioc-scan")
    page.wait_for_function(
        "document.getElementById('ioc-summary').innerText.includes('1 details kept')", timeout=60000
    )
    page.uncheck("#ioc-subdomains")
    page.click("#ioc-scan")
    page.wait_for_function(
        "document.getElementById('ioc-summary').innerText.includes('0 details kept')", timeout=60000
    )


def test_the_timeline_can_respect_the_filter_on_screen(page):
    command(page, "add-filter")
    answer(page, "User")
    answer(page, "alice")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 20')")
    page.click("#tab-timeline")
    page.click("#timeline-build")
    page.wait_for_function(
        "document.getElementById('timeline-view').innerText.includes('60 dated / 60 row(s)')",
        timeout=60000,
    )
    page.check("#timeline-filters")
    page.wait_for_function(
        "document.getElementById('timeline-view').innerText.includes('20 dated / 20 row(s)')",
        timeout=60000,
    )
    texts = page.eval_on_selector_all("#timeline-rows tr", "els => els.map(e => e.innerText)")
    assert texts and all("alice" in text for text in texts)


def test_the_timeline_export_follows_the_same_filter(page, tmp_path):
    command(page, "add-filter")
    answer(page, "User")
    answer(page, "bob")
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 20')")
    page.click("#tab-timeline")
    page.click("#timeline-build")
    page.wait_for_function(
        "document.getElementById('timeline-view').innerText.includes('60 dated / 60 row(s)')",
        timeout=60000,
    )
    page.check("#timeline-filters")
    page.wait_for_function(
        "document.getElementById('timeline-view').innerText.includes('20 dated / 20 row(s)')",
        timeout=60000,
    )
    with page.expect_download(timeout=30000) as download:
        page.click("#timeline-export")
    saved = tmp_path / "t.csv"
    download.value.save_as(str(saved))
    lines = saved.read_text(encoding="utf-8-sig").splitlines()
    assert len(lines) - 1 == 20, len(lines)


# -- Actions & tracking ------------------------------------------------------------------------


def _new_action(page, title, owner="us", priority="medium"):
    page.fill("#action-title", title)
    page.select_option("#action-owner", owner)
    page.select_option("#action-priority", priority)
    page.click("#action-add")
    page.wait_for_function(f"document.getElementById('action-rows').innerText.includes({title!r})")


def test_actions_are_searched_closed_hidden_and_deleted(page):
    page.click('.tabs .tab:text-is("Actions & tracking")')
    _new_action(page, "Collect the proxy logs")
    _new_action(page, "Reset the admin password", "client", "critical")
    assert page.locator("#action-rows tr[data-action]").count() == 2
    page.fill("#action-search", "proxy")
    page.press("#action-search", "Enter")
    page.wait_for_function("document.querySelectorAll('#action-rows tr[data-action]').length === 1")
    assert "proxy" in page.inner_text("#action-rows")
    page.fill("#action-search", "")
    page.press("#action-search", "Enter")
    page.wait_for_function("document.querySelectorAll('#action-rows tr[data-action]').length === 2")
    page.locator("#action-rows tr[data-action]", has_text="proxy").locator(
        "[data-action-close]"
    ).click()
    page.wait_for_function("document.querySelector('#action-rows').innerText.includes('Done')")
    page.check("#action-open-only")
    page.wait_for_function("document.querySelectorAll('#action-rows tr[data-action]').length === 1")
    assert "admin password" in page.inner_text("#action-rows")
    page.uncheck("#action-open-only")
    page.locator("#action-rows tr[data-action]", has_text="admin").click()
    page.once("dialog", lambda dialog: dialog.accept())  # "Remove … from the case?"
    page.click("#action-delete")
    page.wait_for_function("document.querySelectorAll('#action-rows tr[data-action]').length === 1")
    assert "admin password" not in page.inner_text("#action-rows")


def test_an_action_without_a_title_is_refused_with_a_reason(page):
    page.click('.tabs .tab:text-is("Actions & tracking")')
    page.click("#action-add")
    page.wait_for_function("document.getElementById('status').innerText.includes('needs a title')")
    assert page.locator("#action-rows tr[data-action]").count() == 0


def test_the_actions_leave_as_a_csv_in_english(page, tmp_path):
    page.click('.tabs .tab:text-is("Actions & tracking")')
    _new_action(page, "Image the laptop", "third_party", "high")
    with page.expect_download(timeout=30000) as download:
        page.click("#action-export")
    saved = tmp_path / "actions.csv"
    download.value.save_as(str(saved))
    text = saved.read_text(encoding="utf-8-sig")
    assert "Image the laptop" in text
    assert "Third party" in text or "third_party" in text
    for french in ("Priorité", "Responsable", "À faire", "Titre"):
        assert french not in text, text[:300]


def test_actions_csv_matches_the_scope_search_and_open_filters(server, tmp_path):
    base = server[0]
    current = make_case(server, "Current action case")
    related = make_case(server, "Related action case")
    other = make_case(server, "Separate action case")
    for case_id, client_name, titles in (
        (
            current,
            "Sample Client",
            ["Scope audit: Review current file", "Scope audit: Collect note"],
        ),
        (
            related,
            "sample client",
            ["Scope audit: Review related file", "Scope audit: Review completed file"],
        ),
        (other, "Separate Client", ["Scope audit: Review separate file"]),
    ):
        endpoint = f"{base}/api/cases/{case_id}"
        httpx.put(f"{endpoint}/client", json={"client": {"name": client_name}}).raise_for_status()
        for title in titles:
            action = httpx.post(f"{endpoint}/actions", json={"title": title})
            action.raise_for_status()
            if title == "Scope audit: Review completed file":
                action_id = action.json()["id"]
                httpx.patch(
                    f"{endpoint}/actions/{action_id}", json={"status": "done"}
                ).raise_for_status()

    with browser_page(base, "Current action case", wait_rows=False) as page:
        page.get_by_role("tab", name="Actions & tracking").click()
        action_rows = page.locator("#action-rows")
        export = page.get_by_role("button", name="Export CSV", exact=True)
        page.locator("#action-search").fill("scope audit:")
        page.locator("#action-scope").select_option("all")
        action_rows.get_by_text("Scope audit: Review separate file", exact=True).wait_for()
        with page.expect_download() as download:
            export.click()
        saved = tmp_path / "library-actions.csv"
        download.value.save_as(saved)
        with saved.open(encoding="utf-8-sig", newline="") as stream:
            library_rows = list(csv.DictReader(stream))
        assert {row["case_id"] for row in library_rows} == {current, related, other}
        assert {row["title"] for row in library_rows} == {
            "Scope audit: Review current file",
            "Scope audit: Collect note",
            "Scope audit: Review related file",
            "Scope audit: Review completed file",
            "Scope audit: Review separate file",
        }

        page.locator("#action-scope").select_option("client")
        action_rows.get_by_text("Scope audit: Review separate file", exact=True).wait_for(
            state="hidden"
        )
        page.locator("#action-search").fill("scope audit: review")
        page.locator("#action-open-only").check()
        assert action_rows.locator("td[title]").all_text_contents() == [
            "Scope audit: Review current file",
            "Scope audit: Review related file",
        ]

        with page.expect_download() as download:
            export.click()
        saved = tmp_path / "client-actions.csv"
        download.value.save_as(saved)
        with saved.open(encoding="utf-8-sig", newline="") as stream:
            client_rows = list(csv.DictReader(stream))
        assert [row["title"] for row in client_rows] == [
            "Scope audit: Review current file",
            "Scope audit: Review related file",
        ]
        assert [(row["case_id"], row["case"], row["client"]) for row in client_rows] == [
            (current, "Current action case", "Sample Client"),
            (related, "Related action case", "sample client"),
        ]


@pytest.mark.parametrize("scope", ["all", "client"])
def test_action_export_blocks_incomplete_aggregate_scope(server, scope):
    base = server[0]
    name = f"Release check {scope} open case"
    current = make_case(server, name)
    missing = make_case(server, f"Release check {scope} unavailable case")
    for case_id in (current, missing):
        endpoint = f"{base}/api/cases/{case_id}"
        httpx.put(
            f"{endpoint}/client", json={"client": {"name": "Release Client"}}
        ).raise_for_status()
        httpx.post(f"{endpoint}/actions", json={"title": "Review release notes"}).raise_for_status()

    with browser_page(base, name, wait_rows=False) as page:
        workspace_url = f"{base}/api/cases/{missing}/workspace?actions_only=true"
        page.route(workspace_url, lambda route: route.fulfill(status=503, body="Unavailable"))
        page.get_by_role("tab", name="Actions & tracking").click()
        page.locator("#action-rows").get_by_text("Review release notes", exact=True).wait_for()
        page.locator("#action-scope").select_option(scope)
        summary = page.locator("#action-summary")
        summary.filter(has_text="1 case could not be read").wait_for(timeout=5000)

        downloads = []
        page.on("download", lambda item: downloads.append(item))
        export = page.get_by_role("button", name="Export CSV", exact=True)
        export.click()
        assert "Refresh the action list before exporting" in page.locator("#status").inner_text()

        page.locator("#action-scope").select_option("case")
        summary.filter(has_text="the open case").wait_for()
        assert "could not be read" not in summary.inner_text()
        with page.expect_download() as download:
            export.click()
        assert download.value.failure() is None
        assert len(downloads) == 1


def test_cross_case_actions_modify_the_selected_portable_copy(server):
    base = server[0]
    original_name = "Action identity source case"
    original = make_case(server, original_name)
    endpoint = f"{base}/api/cases/{original}"
    action = httpx.post(f"{endpoint}/actions", json={"title": "Review copied action"})
    action_id = action.raise_for_status().json()["id"]
    httpx.post(f"{endpoint}/package", json={}, timeout=30).raise_for_status()
    archive = httpx.get(f"{endpoint}/package/download", timeout=30).raise_for_status().content
    imported = (
        httpx.post(
            f"{base}/api/cases/import-package",
            files={"file": ("action-copy.fireblade", archive, "application/octet-stream")},
            timeout=30,
        )
        .raise_for_status()
        .json()
    )
    copy_endpoint = f"{base}/api/cases/{imported['id']}"

    def actions(case_url):
        return httpx.get(f"{case_url}/workspace").raise_for_status().json()["actions"]

    assert actions(copy_endpoint)[0]["id"] == action_id
    with browser_page(base, original_name, wait_rows=False) as page:
        page.get_by_role("tab", name="Actions & tracking").click()
        page.locator("#action-scope").select_option("all")
        rows = page.locator("#action-rows tr")
        copy_row = rows.filter(has_text=imported["name"])
        copy_row.get_by_role("cell", name="Review copied action", exact=True).wait_for()

        with page.expect_response(
            lambda response: response.request.method == "PATCH"
            and response.url.endswith(f"/actions/{action_id}")
        ):
            copy_row.get_by_role("button", name="Done", exact=True).click()
        assert actions(endpoint)[0]["status"] == "todo"
        assert actions(copy_endpoint)[0]["status"] == "done"
        copy_row.get_by_role("button", name="Reopen", exact=True).wait_for()

        copy_row.get_by_role("cell", name="Review copied action", exact=True).click()
        assert page.locator("#action-rows tr.sel").count() == 1
        page.locator("#action-edit").click()
        page.locator("#ae-title").fill("Review only the imported action")
        page.locator("#ae-save").click()
        edited = copy_row.get_by_role("cell", name="Review only the imported action", exact=True)
        edited.wait_for()
        assert actions(endpoint)[0]["title"] == "Review copied action"
        assert actions(copy_endpoint)[0]["title"] == "Review only the imported action"

        edited.dblclick()
        assert page.locator("#ae-title").input_value() == "Review only the imported action"
        page.locator("#action-modal").get_by_role("button", name="Cancel", exact=True).click()
        edited.click()
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#action-delete").click()
        edited.wait_for(state="hidden")
        assert actions(copy_endpoint) == []
        assert actions(endpoint)[0]["id"] == action_id


def test_indicators_are_tracked_and_removed(page):
    page.click('.tabs .tab:text-is("Actions & tracking")')
    page.click('[data-sub="indicators"]')
    page.fill("#indicator-values", "203.0.113.7\nevil.example")
    page.fill("#indicator-label", "C2 seen in the proxy")
    page.click("#indicator-add")
    page.wait_for_function(
        "document.getElementById('indicator-rows').innerText.includes('evil.example')"
    )
    assert "203.0.113.7" in page.inner_text("#indicator-rows")
    page.locator("#indicator-rows tr", has_text="evil.example").click()
    page.click("#indicator-remove")
    page.wait_for_function(
        "!document.getElementById('indicator-rows').innerText.includes('evil.example')"
    )
    assert "203.0.113.7" in page.inner_text("#indicator-rows")


def test_a_machine_and_an_account_are_recorded(page):
    page.click('.tabs .tab:text-is("Actions & tracking")')
    page.click('[data-sub="entities"]')
    page.fill("#entity-label", "Finance laptop")
    page.fill("#entity-hostname", "FIN-LT-04")
    page.fill("#entity-ip", "10.0.0.44")
    page.click("#entity-add")
    page.wait_for_function("document.getElementById('entity-rows').innerText.includes('FIN-LT-04')")
    assert "Finance laptop" in page.inner_text("#entity-rows")


# -- Imports ---------------------------------------------------------------------------------


def _mixed_folder(page, server):
    """A folder of one readable file and two that no reader recognises, imported by path."""
    import time

    base, _root, evidence = server
    case = page.evaluate("state.openCase.id")
    folder = evidence / case / "mixed"
    folder.mkdir()
    (folder / "good.csv").write_text("A,B\n1,2\n3,4\n")
    (folder / "junk.bin").write_bytes(bytes(range(256)) * 4)
    (folder / "notes.txt").write_text("hello analyst\n")
    job = httpx.post(
        f"{base}/api/cases/{case}/import-jobs",
        data={"source": str(folder), "organization": "files"},
        timeout=30,
    ).json()["job"]
    for _ in range(120):
        if httpx.get(f"{base}/api/import-jobs/{job}").json().get("status") != "running":
            break
        time.sleep(0.25)
    page.evaluate("openCase(state.openCase.id)")
    page.click('.tabs .tab:text-is("Imports")')
    page.wait_for_function("document.getElementById('imports-rows').innerText.includes('junk.bin')")


def _import_lines(page):
    return page.eval_on_selector_all(
        "#imports-rows tr", "els => els.map(e => e.innerText.replace(/\\s+/g, ' ').trim())"
    )


def test_the_imports_table_says_which_files_were_read_and_why_one_was_not(page, server):
    _mixed_folder(page, server)
    lines = _import_lines(page)
    assert any(line.startswith("complete good.csv") for line in lines), lines
    # nothing is left unread: an opaque file is listed in the files inventory, and says so
    assert any("junk.bin" in line and "files inventory" in line for line in lines), lines
    assert any("notes.txt" in line and line.startswith("complete") for line in lines), lines


def test_the_imports_filter_by_status_and_by_text(page, server):
    _mixed_folder(page, server)
    page.select_option("#imports-status", "unsupported")
    page.wait_for_function(
        "!document.getElementById('imports-rows').innerText.includes('good.csv')"
    )
    assert _import_lines(page) == ["No collected file matches this filter."], (
        "nothing is unsupported"
    )
    page.select_option("#imports-status", "")
    page.fill("#imports-search", "notes")
    page.wait_for_function(
        "document.querySelectorAll('#imports-rows tr').length === 1 "
        "&& document.getElementById('imports-rows').innerText.includes('notes.txt')"
    )


def test_a_file_is_viewed_from_the_imports_table(page, server):
    _mixed_folder(page, server)
    page.locator("#imports-rows tr", has_text="good.csv").click()
    page.click('[data-act="import-view-file"]')
    page.wait_for_selector("#preview-modal.show, .modal.show .dialog")
    page.wait_for_function(
        "document.querySelector('.modal.show .dialog').innerText.includes('good.csv')"
    )


def test_the_list_of_imports_is_exported(page, server, tmp_path):
    _mixed_folder(page, server)
    with page.expect_download(timeout=30000) as download:
        page.click('[data-act="import-export-list"]')
    saved = tmp_path / "imports.csv"
    download.value.save_as(str(saved))
    text = saved.read_text(encoding="utf-8-sig")
    assert "good.csv" in text and "junk.bin" in text and "notes.txt" in text
    assert "Aucun lecteur" not in text, "the reasons are in English"


def test_the_imports_list_export_follows_the_active_filter(page, server, tmp_path):
    _mixed_folder(page, server)
    page.locator("#imports-rows tr", has_text="notes.txt").click()
    page.click('[data-act="import-park"]')
    page.select_option("#imports-status", "ignored")
    page.locator("#imports-rows tr", has_text="notes.txt").wait_for()
    page.fill("#imports-search", "notes.txt")

    with page.expect_download() as downloaded:
        page.click('[data-act="import-export-list"]')
    target = tmp_path / "filtered-imports.csv"
    downloaded.value.save_as(str(target))
    with target.open(encoding="utf-8-sig", newline="") as stream:
        exported = list(csv.DictReader(stream))
    assert [
        (entry["path"].replace("\\", "/").rsplit("/", 1)[-1], entry["parked"]) for entry in exported
    ] == [("notes.txt", "yes")]


def test_a_file_parked_from_the_report_leaves_the_list_and_is_found_under_parked(page, server):
    _mixed_folder(page, server)
    page.locator("#imports-rows tr", has_text="notes.txt").click()
    page.click('[data-act="import-park"]')
    page.wait_for_function(
        "!document.getElementById('imports-rows').innerText.includes('notes.txt')"
    )
    page.select_option("#imports-status", "ignored")
    page.wait_for_function(
        "document.querySelectorAll('#imports-rows tr').length === 1 "
        "&& document.getElementById('imports-rows').innerText.includes('notes.txt')"
    )


# -- Preferences, the palette, messages, history, reports ------------------------------------------


def test_the_size_preference_scales_the_interface_and_is_remembered(page):
    command(page, "preferences")
    before = page.locator(".menubar").bounding_box()["height"]
    page.select_option("#prefs-scale", "1.5")
    page.wait_for_function("getComputedStyle(document.querySelector('.app')).zoom === '1.5'")
    assert page.locator(".menubar").bounding_box()["height"] > before
    page.reload()
    page.wait_for_selector("#menubar")
    assert page.evaluate("getComputedStyle(document.querySelector('.app')).zoom") == "1.5"
    page.evaluate("localStorage.removeItem('fireblade.scale')")


def test_copied_rows_carry_the_header_when_the_preference_says_so(page):
    command(page, "preferences")
    page.check("#prefs-copy-headers")
    page.click('.modal.show [data-act="settings-close"]')
    select(page, 0)
    command(page, "copy-row")
    page.wait_for_function("document.getElementById('status').innerText.length > 0")
    lines = page.evaluate("navigator.clipboard.readText()").strip().splitlines()
    assert lines[0].split("\t") == ["Time", "Host", "User", "Event", "Path", "Src"], lines[0]
    assert len(lines) == 2 and lines[1].split("\t")[1] == "PC01", "no row number is copied"


def test_the_command_palette_finds_a_command_and_runs_it(page):
    command(page, "palette")
    page.fill("#palette-input", "import evidence")
    assert page.locator("#palette-list").get_by_role("option").count() == 1
    page.fill("#palette-input", "show")
    page.press("#palette-input", "ArrowDown")
    assert page.locator("#palette-input").get_attribute("aria-activedescendant") == "palette-item-1"
    page.press("#palette-input", "ArrowUp")
    assert page.locator("#palette-input").get_attribute("aria-activedescendant") == "palette-item-0"
    page.fill("#palette-input", "show timeline")
    items = page.eval_on_selector_all(
        "#palette-list > *", "els => els.map(e => e.innerText.trim())"
    )
    assert items and "Timeline & correlations" in items[0], items
    page.press("#palette-input", "Enter")
    page.wait_for_function("document.getElementById('timeline-view').offsetParent !== null")


def test_messages_keeps_what_the_window_said_and_clears_it(page):
    select(page, 0)
    command(page, "messages")
    assert "1 row selected" in page.inner_text(".modal.show .dialog")
    page.click("#messages-clear")
    page.wait_for_function(
        "!document.querySelector('.modal.show .dialog').innerText.includes('1 row selected')"
    )


def test_history_lists_the_revision_saved_by_the_current_case(page):
    with page.expect_response(lambda response: response.url.endswith("/save")) as saved:
        page.keyboard.press("Control+s")
    assert saved.value.ok
    revision = saved.value.json()["revision"]
    page.wait_for_function("document.getElementById('status').innerText.startsWith('Case saved')")
    command(page, "case-history")
    page.wait_for_function(
        "document.querySelector('.modal.show .dialog').innerText.includes('Case state')"
    )
    assert page.locator(f'#history-list [data-history-restore="{revision}.json"]').count() == 1


def test_a_report_is_built_in_html_with_the_title_the_analyst_gave(page, tmp_path):
    command(page, "report")
    page.fill("#report-title", "Intrusion review")
    page.click('[data-act="report-build"]')
    page.wait_for_selector("#report-result a", timeout=60000)
    href = page.get_attribute("#report-result a", "href")
    html = httpx.get(page.url.rstrip("/") + href).text
    assert "Intrusion review" in html
    for french in ("Rapport", "Synthèse", "Périmètre", "Conclusions"):
        assert french not in html, french


def test_the_help_windows_open_with_their_text(page):
    assert page.locator('[data-for="help"] [data-act="help-guide"]').count() == 0
    assert page.locator('[data-for="help"] [data-act="help-tutorial"]').count() == 0
    for act, marker in (
        ("help-ioc", ""),
        ("help-timeline", ""),
        ("help-coverage", ""),
        ("help-licenses", ""),
        ("about", "Kogarasu"),
        ("legend", ""),
        ("workspace-guide", ""),
    ):
        command(page, act)
        page.wait_for_selector(".modal.show .dialog")
        text = page.inner_text(".modal.show .dialog")
        assert len(text.strip()) > 40, (act, text)
        if marker:
            assert marker.lower() in text.lower(), (act, text[:200])
        page.keyboard.press("Escape")
        page.wait_for_selector(".modal.show", state="detached")


# -- Profiles and plugins ---------------------------------------------------------------------


@pytest.mark.skipif(
    bool(os.environ.get("FIREBLADE_TEST_IMAGE")), reason="isolates the in-process plug-in directory"
)
def test_an_installed_plugin_names_the_profile_of_the_next_file_previewed(
    page, tmp_path, monkeypatch
):
    monkeypatch.setenv("FIREBLADE_PLUGINS", str(tmp_path / "plugins"))
    plugin = tmp_path / "mine.json"
    plugin.write_text(
        '{"name": "Badge reader", "signature": ["Badge", "Door"], "timestamp": ["Seen"], '
        '"columns": ["Seen", "Badge", "Door"]}',
        encoding="utf-8",
    )
    command(page, "profiles-plugins")
    page.set_input_files("#plugin-input", str(plugin))
    page.click('[data-act="plugin-install"]')
    page.wait_for_function(
        "document.querySelector('.modal.show .dialog').innerText.includes('Badge reader')",
        timeout=15000,
    )
    page.click('.modal.show [data-act="settings-close"]')
    log = tmp_path / "badges.csv"
    log.write_text("Seen,Badge,Door\n2026-11-02T08:00:00Z,B-17,North\n", encoding="utf-8")
    pick_import_source(page, "import-file")
    page.wait_for_selector("#import-modal.show")
    page.set_input_files("#preview-input", str(log))
    page.wait_for_function(
        "document.getElementById('import-modal').innerText.includes('profile: Badge reader')",
        timeout=20000,
    )


@pytest.mark.skipif(
    bool(os.environ.get("FIREBLADE_TEST_IMAGE")), reason="isolates the in-process plug-in directory"
)
def test_a_profile_is_created_from_the_open_analysis_and_listed(page, tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBLADE_PLUGINS", str(tmp_path / "plugins"))
    command(page, "profiles-plugins")
    page.fill("#compat-name", "Event export")
    page.click('[data-act="profile-create"]')
    page.wait_for_function(
        "document.querySelector('.modal.show .dialog').innerText.includes('Event export')",
        timeout=15000,
    )


# -- Colour rules ----------------------------------------------------------------------------


def _rule(page, column, operator, value, colour="#ffcc00", target="", visual="none"):
    page.select_option("#rule-column", label=column)
    page.select_option("#rule-operator", operator)
    page.fill("#rule-value", value)
    page.evaluate(f"document.getElementById('rule-colour').value = '{colour}'")
    page.select_option("#rule-target", target)
    page.select_option("#rule-visual", visual)
    page.click('[data-act="rule-add"]')


def _painted_rows(page):
    return page.evaluate(
        "[...document.querySelectorAll('#body tr[data-row]')].filter(r => r.style.background).length"
    )


def test_a_colour_rule_paints_the_rows_it_matches_and_remove_unpaints_them(page):
    command(page, "rules")
    _rule(page, "Event", "eq", "4625")
    page.wait_for_function(
        "[...document.querySelectorAll('#body tr[data-row]')].filter(r => r.style.background).length === 20"
    )
    assert "Event equals" in page.inner_text("#rules-list")
    page.click("[data-rule-remove]")
    page.wait_for_function(
        "[...document.querySelectorAll('#body tr[data-row]')].filter(r => r.style.background).length === 0"
    )
    assert page.locator("#rules-list [data-rule-remove]").count() == 0


def test_a_rule_on_one_cell_paints_the_cell_and_not_the_row(page):
    command(page, "rules")
    _rule(page, "User", "eq", "carol", colour="#00ccff", target="cell")
    page.wait_for_function(
        "document.querySelectorAll('#body td[style*=\"background\"]').length > 0"
    )
    assert _painted_rows(page) == 0
    painted = page.eval_on_selector_all(
        "#body td[style*='background']", "els => [...new Set(els.map(e => e.innerText))]"
    )
    assert painted == ["carol"], painted


def test_a_rule_can_demand_several_conditions_at_once(page):
    command(page, "rules")
    page.select_option("#rule-column", label="User")
    page.select_option("#rule-operator", "eq")
    page.fill("#rule-value", "alice")
    page.click("#rule-add-condition")  # a second row, to be filled in
    row = page.locator("#rule-conditions [data-condition]").first
    options = row.locator("[data-cond-column] option").all_inner_texts()
    assert "__row_id" not in options and options[0] == "Time", options
    row.locator("[data-cond-column]").select_option(label="Event")
    row.locator("[data-cond-operator]").select_option("eq")
    row.locator("[data-cond-value]").fill("4625")
    page.evaluate("document.getElementById('rule-colour').value = '#ff00aa'")
    page.click('[data-act="rule-add"]')
    # alice rows are the 4624 events: alice AND 4625 matches nothing.
    page.wait_for_function(
        "document.querySelectorAll('#rules-list [data-rule-remove]').length === 1"
    )
    assert _painted_rows(page) == 0
    page.wait_for_function(
        "document.querySelectorAll('#rule-conditions [data-condition]').length === 0",
        timeout=15000,
    )  # the next rule starts clean
    page.click("[data-rule-remove]")
    page.click("#rule-add-condition")
    page.select_option("#rule-logic", "or")
    row = page.locator("#rule-conditions [data-condition]").first
    row.locator("[data-cond-column]").select_option(label="Event")
    row.locator("[data-cond-operator]").select_option("eq")
    row.locator("[data-cond-value]").fill("4625")
    page.select_option("#rule-column", label="User")
    page.select_option("#rule-operator", "eq")
    page.fill("#rule-value", "alice")
    page.click('[data-act="rule-add"]')
    # alice OR 4625: 20 + 20 rows
    page.wait_for_function(
        "[...document.querySelectorAll('#body tr[data-row]')].filter(r => r.style.background).length === 40"
    )


def test_a_condition_without_a_value_is_refused(page):
    command(page, "rules")
    page.select_option("#rule-column", label="User")
    page.select_option("#rule-operator", "eq")
    page.click('[data-act="rule-add"]')
    page.wait_for_function("document.getElementById('status').innerText.includes('a value')")
    assert page.locator("#rules-list [data-rule-remove]").count() == 0
    assert _painted_rows(page) == 0


@pytest.mark.parametrize("visual", ["bar", "scale2", "scale3", "icon"])
def test_a_visual_format_decorates_a_number_column(page, visual):
    command(page, "rules")
    page.select_option("#rule-column", label="Event")
    page.select_option("#rule-operator", "not_empty")
    page.select_option("#rule-visual", visual)
    page.select_option("#rule-bound", "auto")
    page.evaluate("document.getElementById('rule-colour').value = '#3366ff'")
    page.click('[data-act="rule-add"]')
    page.wait_for_function(
        'document.querySelectorAll(\'#body td[data-cell="3"][class*="v"], #body td .vicon\').length > 0 '
        "|| [...document.querySelectorAll('#body td[data-cell=\"3\"]')].some(e => e.getAttribute('style'))",
        timeout=15000,
    )
    styled = page.evaluate(
        "[...document.querySelectorAll('#body td[data-cell=\"3\"]')].filter(e => e.getAttribute('style') || e.querySelector('.vicon')).length"
    )
    assert styled > 0


# -- Collection coverage ---------------------------------------------------------------------


def test_the_coverage_check_runs_and_says_what_it_attested(page):
    command(page, "coverage-open")
    page.click("#coverage-run")
    page.wait_for_function(
        "document.querySelector('.modal.show .dialog').innerText.length > 400", timeout=120000
    )
    text = page.inner_text(".modal.show .dialog")
    for french in ("Vérification", "Aucun", "Erreur", "Avertissement", "impact"):
        assert french not in text, french
    assert "events.csv" in text


def test_the_coverage_report_leaves_as_json_and_as_csv(page, tmp_path):
    import json

    command(page, "coverage-open")
    dialog = page.get_by_role("dialog", name="Import verification and diagnostics")
    dialog.wait_for()
    dialog_box = dialog.bounding_box()
    right = dialog_box["x"] + dialog_box["width"]
    for label in ("Export JSON", "Export CSV"):
        button = dialog.get_by_role("button", name=label).bounding_box()
        assert button["x"] + button["width"] <= right, f"{label} is clipped by the dialog"

    page.click("#coverage-run")
    page.wait_for_function(
        "document.querySelector('.modal.show .dialog').innerText.length > 400", timeout=120000
    )
    with page.expect_download(timeout=30000) as download:
        page.click("#coverage-export-json")
    saved = tmp_path / "coverage.json"
    download.value.save_as(str(saved))
    report = json.loads(saved.read_text(encoding="utf-8"))
    assert report, "the JSON report is not empty"
    with page.expect_download(timeout=30000) as other:
        page.click("#coverage-export-csv")
    table = tmp_path / "coverage.csv"
    other.value.save_as(str(table))
    assert len(table.read_text(encoding="utf-8-sig").splitlines()) >= 2


def test_the_coverage_findings_can_be_filtered_by_severity_and_text(page):
    command(page, "coverage-open")
    page.click("#coverage-run")
    page.wait_for_function(
        "document.querySelector('.modal.show .dialog').innerText.length > 400", timeout=120000
    )
    page.wait_for_selector("#coverage-rows tr.sev-info")
    before = page.locator("#coverage-rows tr[class^='sev-']").count()
    page.select_option("#coverage-level", "error")
    assert page.locator("#coverage-rows tr.sev-info").count() == 0
    assert page.locator("#coverage-rows tr[class^='sev-']").count() < before
    page.select_option("#coverage-level", "")
    page.fill("#coverage-search", "zzzz-no-such-finding")
    assert page.locator("#coverage-rows tr[class^='sev-']").count() == 0
    assert "Nothing matches this filter." in page.inner_text("#coverage-rows")


def test_the_coverage_check_finds_no_error_in_a_readable_analysis_the_grid_has_open(page):
    """The grid holds the analysis open; the audit must not mistake that for a fault."""
    command(page, "coverage-open")
    page.click("#coverage-run")
    page.wait_for_function(
        "document.querySelector('.modal.show .dialog').innerText.includes('information')",
        timeout=120000,
    )
    text = page.inner_text(".modal.show .dialog")
    assert "Connection Error" not in text, text
    assert "Declared import: 60 rows; database read: 60" in text, text
    assert "lignes" not in text


# -- Attack graph ----------------------------------------------------------------------------


def _graph(page):
    command(page, "show-graph", menu="findings")


def _graph_nodes(page):
    return page.eval_on_selector_all("#graph-nodes > *", "els => els.map(e => e.innerText.trim())")


def test_the_graph_is_empty_until_the_case_gives_it_something_to_draw(page):
    _graph(page)
    page.wait_for_function(
        "document.getElementById('graph-summary').innerText.includes('No finding')"
    )
    assert _graph_nodes(page) == []


def test_a_free_node_joins_the_graph_and_stays_with_the_case(page):
    _graph(page)
    page.click("#graph-node")
    page.fill("#graph-node-label", "Domain controller")
    page.fill("#graph-node-tags", "T1003, lateral")
    page.click('[data-act="graph-node-save"]')
    page.wait_for_function("document.getElementById('graph-summary').innerText.includes('1 node')")
    assert any("Domain controller" in node for node in _graph_nodes(page))
    page.click('.tabs .tab:text-is("Analyses")')
    command(page, "show-graph", menu="findings")
    page.click("#graph-build")
    page.wait_for_function("document.getElementById('graph-summary').innerText.includes('1 node')")
    assert any("Domain controller" in node for node in _graph_nodes(page))


def test_a_declared_machine_and_a_tracked_indicator_are_drawn(page):
    page.click('.tabs .tab:text-is("Actions & tracking")')
    page.click('[data-sub="entities"]')
    page.fill("#entity-label", "Finance laptop")
    page.fill("#entity-hostname", "FIN-LT-04")
    page.click("#entity-add")
    page.wait_for_function("document.getElementById('entity-rows').innerText.includes('FIN-LT-04')")
    page.click('[data-sub="indicators"]')
    page.fill("#indicator-values", "203.0.113.7")
    page.click("#indicator-add")
    page.wait_for_function(
        "document.getElementById('indicator-rows').innerText.includes('203.0.113.7')"
    )
    _graph(page)
    page.click("#graph-build")
    page.wait_for_function("document.querySelectorAll('#graph-nodes > *').length >= 2")
    text = " ".join(_graph_nodes(page))
    assert "FIN-LT-04" in text or "Finance laptop" in text, text
    assert "203.0.113.7" in text, text


def test_the_graph_level_shows_only_the_kind_of_node_asked_for(page):
    page.click('.tabs .tab:text-is("Actions & tracking")')
    page.click('[data-sub="indicators"]')
    page.fill("#indicator-values", "203.0.113.7")
    page.click("#indicator-add")
    page.wait_for_function(
        "document.getElementById('indicator-rows').innerText.includes('203.0.113.7')"
    )
    page.click('[data-sub="entities"]')
    page.fill("#entity-label", "Finance laptop")
    page.fill("#entity-hostname", "FIN-LT-04")
    page.click("#entity-add")
    page.wait_for_function("document.getElementById('entity-rows').innerText.includes('FIN-LT-04')")
    _graph(page)
    page.click("#graph-build")
    page.wait_for_function("document.querySelectorAll('#graph-nodes > *').length >= 2")
    both = len(_graph_nodes(page))
    page.select_option("#graph-level", "ioc")
    page.wait_for_function(f"document.querySelectorAll('#graph-nodes > *').length < {both}")
    assert all("203.0.113.7" in node for node in _graph_nodes(page))
    page.select_option("#graph-level", "host")
    page.wait_for_function(
        "![...document.querySelectorAll('#graph-nodes > *')].some(e => e.innerText.includes('203.0.113.7'))"
    )


def test_the_graph_zooms_and_recentres(page):
    _graph(page)
    page.click("#graph-node")
    page.fill("#graph-node-label", "Gateway")
    page.click('[data-act="graph-node-save"]')
    page.wait_for_selector("#graph-nodes > *")
    box = page.locator("#graph-nodes > *").first.bounding_box()
    page.click('[data-act="graph-zoom-in"]')
    page.click('[data-act="graph-zoom-in"]')
    page.wait_for_function(
        f"document.querySelector('#graph-nodes > *').getBoundingClientRect().width > {box['width']} + 4"
    )
    page.click('[data-act="graph-zoom-out"]')
    page.click('[data-act="graph-zoom-out"]')
    page.click('[data-act="graph-recentre"]')
    page.wait_for_function(
        f"Math.abs(document.querySelector('#graph-nodes > *').getBoundingClientRect().width - {box['width']}) < 4"
    )


def test_the_graph_leaves_as_a_png(page, tmp_path):
    _graph(page)
    page.click("#graph-node")
    page.fill("#graph-node-label", "Gateway")
    page.click('[data-act="graph-node-save"]')
    page.wait_for_selector("#graph-nodes > *")
    with page.expect_download(timeout=30000) as download:
        page.click("#graph-png")
    saved = tmp_path / "graph.png"
    download.value.save_as(str(saved))
    data = saved.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 500


# -- What launched this process? --------------------------------------------------------------


def test_the_pivot_does_not_promote_a_same_name_row_to_parent(page, server):
    _import_more(
        page,
        server,
        "edr.csv",
        "Time,Image,Parent\n2026-11-01T10:00:30Z,C:\\Users\\alice\\f0.exe,cmd.exe\n",
    )
    page.click('.tabs .tab:text-is("Analyses")')
    page.click('#tree .node:has-text("events.csv")')
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 60')")
    _context(page, 0, 4, "pivot")
    page.wait_for_selector("#pivot-modal.show")
    ancestors = page.get_by_role("region", name="Ancestors")
    assert ancestors.get_by_text("Parent not established", exact=True).is_visible()
    assert not ancestors.get_by_role("button", name="Recorded launch", exact=False).count()
    evidence = page.get_by_role("complementary", name="Lineage evidence")
    assert "events.csv" in evidence.inner_text()
    assert "edr.csv" not in evidence.inner_text()
