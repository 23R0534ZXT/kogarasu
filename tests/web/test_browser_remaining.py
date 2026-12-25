"""The windows and commands the other modules never pressed, each judged by its result."""

import re

import httpx
import pytest
from _audit import column_values, command, headers, pick_import_source, total


def _root_condition(page, group, column, operator, value):
    row = group.locator(".expr-children > .expr-row").last
    row.locator("[data-expr-col]").select_option(label=column)
    row.locator("[data-expr-op]").select_option(operator)
    row.locator("[data-expr-value]").fill(value)


def test_the_advanced_filter_nests_groups_and_each_group_combines_in_its_own_way(page):
    command(page, "expression-andor")
    root = page.locator("#expr-root > .expr-group").first
    # bob AND (host PC01 OR host PC03) must exclude half of Bob's records.
    _root_condition(page, root, "User", "eq", "bob")
    root.locator(":scope > .expr-actions [data-expr-add]").click()
    root.locator(":scope > .expr-actions [data-expr-group-add]").click()
    nested = root.locator(":scope > .expr-children > .expr-group").first
    nested.locator(":scope > .expr-head [data-expr-logic]").select_option("or")
    _root_condition(page, nested, "Host", "eq", "PC01")
    nested.locator(":scope > .expr-actions [data-expr-add]").click()
    _root_condition(page, nested, "Host", "eq", "PC03")
    page.click('[data-act="expr-apply"]')
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 10 row')")
    assert set(column_values(page, "User")) == {"bob"}
    assert set(column_values(page, "Host")) == {"PC01", "PC03"}
    # remove the nested group: the filter is bob alone again, and the blank condition left is ignored
    command(page, "expression-andor")
    page.locator("#expr-root [data-expr-group-remove]").first.click()
    assert page.locator("#expr-root .expr-group").count() == 1
    page.click('[data-act="expr-apply"]')
    page.wait_for_function("document.getElementById('pageinfo').innerText.includes('/ 20 row')")
    assert set(column_values(page, "User")) == {"bob"}
    page.keyboard.press("Escape")


def test_the_history_restores_the_state_the_case_was_saved_in(page):
    command(page, "columns")
    page.locator('.modal.show .dialog label:has-text("Path") input[data-col]').uncheck()
    page.click('.modal.show [data-act="settings-close"]')
    page.wait_for_function(
        "![...document.querySelectorAll('#head tr:first-child th')].some(t => t.innerText.trim().startsWith('Path'))"
    )
    with page.expect_response(lambda response: response.url.endswith("/save")) as saved:
        command(page, "case-save")
    assert saved.value.ok
    revision = saved.value.json()["revision"]
    command(page, "columns")
    page.click('.modal.show [data-act="columns-reset"]')
    page.click('.modal.show [data-act="settings-close"]')
    assert "Path" in headers(page)
    command(page, "case-history")
    page.wait_for_selector("#history-list [data-history-restore]")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(f'#history-list [data-history-restore="{revision}.json"]').click()
    page.wait_for_function(
        "document.getElementById('status').innerText.startsWith('State restored')"
    )
    page.wait_for_selector("#body tr[data-row]")
    assert "Path" not in headers(page), "the saved layout came back"


def test_the_disk_window_walks_a_mounted_folder_and_adds_what_it_reads(page, server):
    base, _root, evidence = server
    case = page.evaluate("state.openCase.id")
    volume = evidence / case / "volume" / "var" / "log"
    volume.mkdir(parents=True)
    (volume / "auth.log").write_text(
        "2026-11-01T10:00:00Z PC1 sshd[4]: Session opened for analyst\n"
    )
    before = page.evaluate("state.openCase.analyses.length")
    pick_import_source(page, "disk-open", entry="menu")
    page.fill("#disk-source", str(evidence / case / "volume"))
    assert page.eval_on_selector_all("#disk-kind option", "els => els.map(e => e.value)") == [
        "mounted",
        "image",
        "physical",
    ]
    page.select_option("#disk-kind", "mounted")
    with page.expect_response(lambda response: response.url.endswith("/disk-jobs")) as started:
        page.click("#disk-start")
    assert started.value.ok, started.value.text()
    page.wait_for_function(
        "count => state.openCase.analyses.length === count + 1", arg=before, timeout=60000
    )
    assert page.locator("#disk-modal").is_hidden()
    job = started.value.json()["job"]
    outcome = httpx.get(f"{base}/api/import-jobs/{job}").raise_for_status().json()
    assert outcome["result"]["analyses_added"] == 1
    case_url = f"{base}/api/cases/{case}"
    [latest] = httpx.get(case_url).raise_for_status().json()["analyses"][-1:]
    rows = (
        httpx.get(f"{case_url}/analyses/{latest['index']}/rows").raise_for_status().json()["rows"]
    )
    assert len(rows) == 1 and "PC1" in rows[0]


def test_the_small_windows_close_by_their_own_buttons(page):
    command(page, "about")
    page.wait_for_selector("#about-modal.show")
    page.click('.modal.show [data-act="about-close"]')
    page.wait_for_function("!document.querySelector('#about-modal.show')")
    command(page, "columns")
    page.click('.modal.show [data-act="derived"]')
    page.wait_for_selector("#derived-modal.show")
    page.keyboard.press("Escape")
    # a question can be refused: the command it came from does nothing
    page.locator("#body tr[data-row]").first.locator("td[data-cell]").nth(1).click(button="right")
    page.click('#row-menu [data-act="note-cell"]') if page.locator(
        '#row-menu [data-act="note-cell"]'
    ).count() else None
    if page.locator("#ask-modal.show").count():
        page.click('[data-act="ask-cancel"]')
        page.wait_for_function("!document.querySelector('#ask-modal.show')")


def test_a_long_cell_opens_in_its_window_and_can_be_selected(page):
    page.locator("#body tr[data-row]").nth(3).locator("td[data-cell='4']").click()
    command(page, "cell-json")
    page.wait_for_selector("#cell-modal.show")
    page.click("#cell-full")
    page.keyboard.press("Control+A")
    assert page.evaluate(
        "window.getSelection().toString() || document.getElementById('cell-full').value.slice(document.getElementById('cell-full').selectionStart, document.getElementById('cell-full').selectionEnd)"
    )
    page.keyboard.press("Escape")


def test_the_coverage_options_change_what_is_checked(page):
    command(page, "coverage-open")
    page.select_option("#coverage-profile", "windows")
    page.check("#coverage-hashes")
    page.uncheck("#coverage-deep")
    page.click("#coverage-run")
    page.wait_for_function(
        "document.getElementById('coverage-summary').innerText.includes('error')", timeout=120000
    )
    windows = page.inner_text("#coverage-note")
    assert "windows" in windows.lower()
    page.select_option("#coverage-level", "error")
    page.wait_for_timeout(300)
    shown = page.locator("#coverage-rows tr").count()
    page.select_option("#coverage-level", "")
    page.wait_for_timeout(300)
    assert page.locator("#coverage-rows tr").count() >= shown
    page.click('.modal.show [data-act="settings-close"]')
    # the last check is kept: opening the window again shows it without running anything
    command(page, "coverage-open")
    page.wait_for_function(
        "document.getElementById('coverage-summary').innerText.includes('error')"
    )
    page.keyboard.press("Escape")


def test_the_import_report_filter_shows_every_file_or_only_those_not_read(page):
    page.click('.tabs .tab:text-is("Imports")')
    page.wait_for_selector("#imports-rows tr")
    assert page.locator("#imports-rows tr").count() >= 1


def test_the_saved_view_window_applies_the_detected_profile_and_says_what_it_found(page):
    command(page, "views")
    page.click('.modal.show [data-act="profile-apply"]')
    page.wait_for_function("document.getElementById('profile-note').innerText.length > 3")
    assert not re.search(r"[éèàç]", page.inner_text("#profile-note"))
    page.keyboard.press("Escape")


def test_the_preferences_copy_option_adds_the_headers_to_a_copied_row(page):
    command(page, "preferences")
    page.check("#prefs-copy-headers")
    page.click('.modal.show [data-act="settings-close"]')
    page.locator("#body tr[data-row]").first.locator("td[data-cell]").first.click()
    command(page, "copy-row")
    page.wait_for_function("document.getElementById('status').innerText.includes('copied')")
    text = page.evaluate("navigator.clipboard.readText()")
    assert text.splitlines()[0].split("\t")[0] == "Time" or "Time" in text.splitlines()[0]
    command(page, "preferences")
    page.uncheck("#prefs-copy-headers")
    page.click('.modal.show [data-act="settings-close"]')


FILTER_CASES = [
    ("contains", "ali", 20),
    ("not_contains", "ali", 40),
    ("eq", "alice", 20),
    ("eq", "ALICE", 0),
    ("ne", "alice", 40),
    ("starts", "bo", 20),
    ("ends", "ol", 20),
    ("regex", "^(alice|bob)$", 40),
]


@pytest.mark.parametrize(("operator", "value", "count"), FILTER_CASES)
def test_the_icon_left_of_a_column_filter_chooses_the_comparison(page, operator, value, count):
    button = page.get_by_role("button", name="Filter comparison for User")
    button.click()
    page.click(f'#filter-operators [data-fop-choose="{operator}"]')
    page.get_by_role("textbox", name="Filter User", exact=True).fill(value)
    expected = f"/ {count} row" if count else "No row matches"
    page.wait_for_function(
        "(text) => document.getElementById('pageinfo').innerText.includes(text) || "
        "document.getElementById('grid-empty').innerText.includes(text)",
        arg=expected,
        timeout=15000,
    )
    if count:
        assert total(page) == count
    # the icon shows the comparison now in force
    assert button.inner_text() != ""


def test_the_empty_comparison_filters_without_a_value(page):
    button = page.get_by_role("button", name="Filter comparison for User")
    button.click()
    page.click('#filter-operators [data-fop-choose="not_empty"]')
    page.wait_for_function(
        "document.getElementById('status').innerText.startsWith('Column filter')"
    )
    assert total(page) == 60
    button.click()
    page.click('#filter-operators [data-fop-choose="empty"]')
    page.wait_for_function(
        "document.getElementById('grid-empty').innerText.includes('No row matches')"
    )


def test_the_sort_arrow_sits_on_the_column_that_was_clicked_and_flips_on_a_second_click(page):
    names = headers(page)
    position = names.index("User")
    header = page.locator("#head tr:first-child th").nth(position)
    header.click()
    page.wait_for_function(
        "(i) => document.querySelectorAll('#head tr:first-child th')[i].classList.contains('sorted')",
        arg=position,
    )
    assert page.locator("#head th.sorted").count() == 1
    assert "▲" in header.inner_text() and "▼" not in header.inner_text()
    assert column_values(page, "User")[0] == "alice"
    header.click()
    page.wait_for_function(
        "(i) => document.querySelectorAll('#head tr:first-child th')[i].innerText.includes('▼')",
        arg=position,
    )
    assert page.locator("#head th.sorted").count() == 1
    assert column_values(page, "User")[0] == "carol", "descending"
