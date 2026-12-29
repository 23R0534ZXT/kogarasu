"""The workspace around the grid: its pages, the row details and notes, the tree and its search,
the window of analyses (order, close, reopen), closing a case, the display settings and the
update band.

Skipped without Playwright and a Chromium; never failed for lack of them.
"""

import httpx
import pytest
from _audit import answer, command, select
from _browser import browser_page
from conftest import make_case

from fireblade.web import updates

BIG = 450


def _big_csv():
    lines = ["Id,Host"] + [f"{i},PC{i % 7}" for i in range(BIG)]
    return "\n".join(lines) + "\n"


@pytest.fixture()
def big_page(server, request):
    name = "Big " + request.node.name[:40]
    make_case(server, name, _big_csv())
    with browser_page(server[0], name) as opened:
        opened.context.grant_permissions(["clipboard-read", "clipboard-write"])
        yield opened


def _info(page):
    return page.inner_text("#pageinfo")


def test_the_grid_scrolls_both_directions_without_paging(big_page):
    page = big_page
    assert _info(page).startswith(f"1–200 / {BIG}")
    assert page.locator("#grid-scroll-mode, #prev, #next").count() == 0
    grid = page.locator("#gridbody")
    grid.evaluate("box => { box.scrollTop = box.scrollHeight; }")
    page.wait_for_function(f"state.rows.at(-1)?.[1] === '{BIG - 1}'")
    grid.evaluate("box => { box.scrollTop = 0; }")
    page.wait_for_function("state.rows[0][1] === '0'")
    assert page.locator("#body tr[data-row]").count() == 200


def test_the_pages_follow_a_sort_and_a_filter(big_page):
    page = big_page
    # A late sorted page must not replace the header while the analyst enters a filter.
    page.evaluate("""() => {
      const original = window.fetch;
      window.fetch = async (path, options) => {
        if (String(path).includes("/rows?") && new URL(path, location.href).searchParams.has("sort") && !window.releaseSortedPage) {
          window.sortedPageSignal = options?.signal;
          await new Promise(resolve => { window.releaseSortedPage = resolve; });
        }
        return original(path, options);
      };
    }""")
    page.click("#head tr:first-child th >> text=Host")
    page.wait_for_function("Boolean(window.releaseSortedPage)")
    page.fill('#head input[data-filter="1"]', "PC3")
    assert page.evaluate("window.sortedPageSignal.aborted")
    page.evaluate("window.releaseSortedPage()")
    page.wait_for_function(
        f"document.getElementById('pageinfo').innerText.includes('/ {len([i for i in range(BIG) if i % 7 == 3])}')"
    )
    hosts = page.eval_on_selector_all(
        "#body td[data-cell='1']", "els => [...new Set(els.map(e => e.innerText))]"
    )
    assert hosts == ["PC3"]


# -- row details and notes ---------------------------------------------------------------------


def test_the_details_list_the_columns_of_the_selected_row(page):
    select(page, 3)
    text = page.inner_text("#details")
    for name in ("Time", "Host", "User", "Event", "Path", "Src"):
        assert name in text, name
    assert "PC04" in text and "C:\\Users\\alice\\f3.exe" in text


def test_the_bookmark_note_is_saved_and_can_be_cleared_without_removing_the_bookmark(page):
    select(page, 1)
    page.fill("#note-input", "suspicious logon")
    page.click("#note-save")
    page.wait_for_function("document.querySelectorAll('#body .cb.marked').length === 1")
    assert page.get_attribute("#body .cb.marked", "title") == "suspicious logon"
    page.click("#note-clear")
    page.wait_for_function("document.getElementById('note-clear').disabled")
    assert page.input_value("#note-input") == ""
    assert page.locator("#body .cb.marked").count() == 1
    page.fill("#note-input", "saved with Enter")
    page.press("#note-input", "Enter")
    page.wait_for_function(
        "document.querySelector('#body .cb.marked').title === 'saved with Enter'"
    )


def test_a_note_on_one_cell_is_added_edited_and_removed(page):
    select(page, 2)
    page.locator('[data-cellnote="1"]').click()
    answer(page, "check this host")
    page.wait_for_selector("#details .cellnote")
    assert page.inner_text("#details .cellnote") == "check this host"
    assert page.locator("#body td.noted").count() == 1, "the cell carries a mark in the grid"
    page.locator('[data-cellnote="1"]').click()
    assert page.input_value("#ask-input") == "check this host", "editing starts from the note"
    page.fill("#ask-input", "")
    page.click('[data-act="ask-ok"]')
    page.wait_for_function("document.querySelectorAll('#details .cellnote').length === 0")
    assert page.locator("#body td.noted").count() == 0


def test_the_details_button_hides_and_shows_the_panel(page):
    assert page.is_visible("#details")
    page.click("#details-toggle")
    page.wait_for_function("document.querySelector('#details').offsetParent === null")
    page.click("#details-toggle")
    page.wait_for_function("document.querySelector('#details').offsetParent !== null")


def test_grid_menu_opens_grid_preferences(page):
    page.click("#grid-tools")
    menu = page.locator('.menu.show[data-for="grid"]')
    menu.get_by_role("button", name="Grid preferences…").click()
    assert page.locator("#columns-modal.show").is_visible()


# -- the tree and the analyses ------------------------------------------------------------------


def _three(page, server):
    import time

    base, _root, evidence = server
    case = page.evaluate("state.openCase.id")
    for name, text in (
        ("alpha.csv", "A,B\n1,2\n"),
        ("beta.csv", "A,B\n3,4\n5,6\n"),
    ):
        path = evidence / case / name
        path.write_text(text)
        job = httpx.post(
            f"{base}/api/cases/{case}/import-jobs",
            data={"source": str(path), "organization": "files"},
            timeout=60,
        ).json()["job"]
        for _ in range(120):
            if httpx.get(f"{base}/api/import-jobs/{job}").json().get("status") != "running":
                break
            time.sleep(0.2)
    page.evaluate("openCase(state.openCase.id)")
    page.wait_for_function("document.querySelectorAll('#tree .node.child').length === 3")


def _nodes(page):
    return page.eval_on_selector_all(
        "#tree .node.child:not(.closed)", "els => els.map(e => e.innerText.trim())"
    )


def test_the_tree_search_narrows_the_analyses_by_name(page, server):
    _three(page, server)
    page.fill("#tree-search", "bet")
    page.wait_for_function("document.querySelectorAll('#tree .node.child').length === 1")
    assert _nodes(page) == ["beta.csv"]
    page.fill("#tree-search", "zzz")
    page.wait_for_function(
        "document.getElementById('tree').innerText.includes('No analysis matches')"
    )
    page.fill("#tree-search", "")
    page.wait_for_function("document.querySelectorAll('#tree .node.child').length === 3")


def test_the_window_of_analyses_opens_one_reorders_and_saves_the_order(page, server):
    _three(page, server)
    before = _nodes(page)
    command(page, "open-analyses")
    page.wait_for_selector("#analyses-modal.show")
    page.wait_for_function(
        "document.querySelectorAll('#analyses-list [data-analysis-line]').length === 3"
    )
    assert page.locator("#analyses-list [data-analysis-line]").count() == 3
    page.locator("[data-analysis-up]").nth(2).click()  # beta.csv moves above alpha.csv
    page.wait_for_function("document.getElementById('status').innerText.includes('Order changed')")
    page.click("#analyses-save")
    page.wait_for_function("document.getElementById('status').innerText.startsWith('Order saved')")
    after = _nodes(page)
    assert after != before and sorted(after) == sorted(before)
    command(page, "open-analyses")
    page.wait_for_function(
        "document.querySelectorAll('#analyses-list [data-analysis-line]').length === 3"
    )
    wanted = page.locator("#analyses-list .analysis-name").nth(2).inner_text()
    page.locator("[data-analysis-open]").nth(2).click()
    page.wait_for_function("document.getElementById('status').innerText.includes('opened')")
    assert page.evaluate("currentAnalysis().label") == wanted


def test_workspace_moves_analysis_down_and_retains_order(page, server):
    _three(page, server)
    before = _nodes(page)
    command(page, "open-analyses")
    page.wait_for_selector("#analyses-modal.show")
    page.wait_for_function(
        "document.querySelectorAll('#analyses-list [data-analysis-line]').length === 3"
    )
    assert page.locator("[data-analysis-down]").count() == 3
    page.locator("[data-analysis-down]").first.click()
    page.click("#analyses-save")
    page.wait_for_function("document.getElementById('status').innerText.startsWith('Order saved')")
    assert _nodes(page) == [before[1], before[0], before[2]]


def test_workspace_docks_panels_and_shows_the_actual_timeline_next_to_the_grid(page):
    command(page, "display-settings")
    assert page.locator("#workspace-details").count() == 1
    page.select_option("#workspace-details", "left")
    page.select_option("#workspace-tree", "top")
    page.select_option("#workspace-timeline", "right")
    page.click("#settings-modal [data-act=settings-close]")
    grid = page.locator("#gridbody").bounding_box()
    assert page.locator("#details").bounding_box()["x"] < grid["x"]
    assert page.locator("#artifacts").bounding_box()["y"] < grid["y"]
    assert page.locator("#timeline-view").bounding_box()["x"] >= grid["x"] + grid["width"] - 1
    page.click("#details-toggle")
    page.reload()
    assert page.get_attribute("#details-toggle", "aria-expanded") == "false"
    command(page, "display-settings")
    assert page.input_value("#workspace-timeline") == "right"
    assert page.input_value("#workspace-details") == "hidden"


def test_workspace_gallery_applies_a_named_palette_across_reload(page):
    command(page, "display-settings")
    assert page.locator("#palette-theme option").count() >= 22
    page.select_option("#palette-theme", "ocean-night")
    base = "getComputedStyle(document.documentElement).getPropertyValue('--base').trim()"
    assert page.evaluate(base) == "#0c222b"
    page.reload()
    page.wait_for_function("document.documentElement.dataset.theme === 'dark'")
    assert page.evaluate(base) == "#0c222b"


def test_workspace_profile_and_grid_commands_report_the_outcome(page):
    for action, expected in (
        ("profile-apply", "profile"),
        ("reload-analysis", "reloaded"),
        ("stop-query", "no query"),
    ):
        command(page, action)
        page.wait_for_function(
            "text => !document.querySelector('#command-result').hidden && "
            "document.querySelector('#command-result').innerText.toLowerCase().includes(text)",
            arg=expected,
        )


def test_workspace_rule_preview_identifies_target_and_condition(page):
    command(page, "rules")
    page.fill("#rule-value", "PC01")
    page.select_option("#rule-target", "cell")
    assert page.locator("#rule-preview").is_visible()
    preview = page.inner_text("#rule-preview")
    assert "cell" in preview.lower() and "PC01" in preview


def test_workspace_splitters_follow_top_tree_and_left_details(page):
    command(page, "display-settings")
    page.select_option("#workspace-details", "left")
    page.select_option("#workspace-tree", "top")
    page.click("#settings-modal [data-act=settings-close]")
    for selector, panel, size, dx, dy in (
        (".vsplit", "#artifacts", "height", 0, 40),
        (".hsplit", "#details", "width", 40, 0),
    ):
        bar = page.locator(selector).bounding_box()
        before = page.locator(panel).bounding_box()[size]
        x, y = bar["x"] + bar["width"] / 2, bar["y"] + bar["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + dx, y + dy, steps=4)
        page.mouse.up()
        assert page.locator(panel).bounding_box()[size] >= before + 30


def test_workspace_undocks_timeline_when_case_closes(page):
    command(page, "display-settings")
    page.select_option("#workspace-timeline", "right")
    page.click("#settings-modal [data-act=settings-close]")
    command(page, "close-case")
    page.wait_for_function(
        "document.querySelector('#casecombo-label').innerText === 'No case open'"
    )
    assert page.locator("#analysis-view").is_visible()
    assert page.locator("#timeline-view").is_hidden()


def test_fitted_rows_hold_the_visible_record_while_replacing_the_scroll_window(server):
    name = "Fitted window"
    sentence = "The event contains a long path and command line. " * 120
    records = [f"{i},{sentence if i in (20, 195) else 'short'}" for i in range(1, 551)]
    make_case(server, name, "Id,Text\n" + "\n".join(records) + "\n")
    with browser_page(server[0], name) as page:
        command(page, "row-height")
        page.check("#rowheight-fit")
        page.click('[data-act="rowheight-apply"]')
        row = page.locator('#body tr[data-row="195"]')
        assert row.bounding_box()["height"] > 800
        before = row.evaluate("""row => {
            const box = document.getElementById("gridbody");
            box.scrollTop += row.getBoundingClientRect().top - box.getBoundingClientRect().top + 500;
            return row.getBoundingClientRect().top;
        }""")
        page.wait_for_function("state.offset > 0 && rowsRequest === null")
        assert row.count() == 1
        assert abs(row.evaluate("row => row.getBoundingClientRect().top") - before) <= 2


def test_workspace_tracking_has_named_filters_investigation_and_export_groups(page):
    page.click("#tab-actions")
    page.click("#subtab-tracking")
    for label, button in (("Review evidence", "#hypotheses-open"), ("Export", "#tracking-xlsx")):
        group = page.get_by_role("group", name=label, exact=True)
        assert group.locator(button).is_visible()


def test_a_closed_analysis_is_kept_in_the_case_and_opens_again(page, server):
    _three(page, server)
    command(page, "open-analyses")
    page.locator("[data-analysis-close]").nth(2).click()
    page.wait_for_function("document.getElementById('status').innerText.includes('closed')")
    page.wait_for_function(
        "document.querySelectorAll('#tree .node.child:not(.closed)').length === 2"
    )
    assert "Closed (kept in the case)" in page.inner_text("#tree")
    closed = page.locator("#tree .node.closed").first
    name = closed.inner_text().strip()
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.url.endswith("/reopen")
    ) as reopened:
        closed.click()
    assert reopened.value.ok, reopened.value.text()
    page.wait_for_function("document.getElementById('status').innerText.includes('opened again')")
    page.wait_for_function(
        "document.querySelectorAll('#tree .node.child:not(.closed)').length === 3"
    )
    assert name in _nodes(page)


def test_a_long_analysis_name_does_not_cover_its_close_button(server):
    base = server[0]
    name = "Close analysis in a narrow workspace"
    identifier = make_case(server, name, "Id,Host\n1,PC01\n")
    filename = "moderately-long-source-events.csv"
    uploaded = httpx.post(
        f"{base}/api/cases/{identifier}/upload",
        params={"organization": "files"},
        files={"file": (filename, b"Id,Host\n2,PC02\n", "text/csv")},
    )
    uploaded.raise_for_status()
    with browser_page(base, name) as page:
        page.locator("#tree .node").get_by_text(filename, exact=True).click()
        page.locator("#pane-tabs .ptab.active").get_by_text(filename, exact=True).wait_for()
        page.set_viewport_size({"width": 500, "height": 700})
        button = page.get_by_role("button", name="Close analysis", exact=True)
        assert button.count() == 1
        assert button.evaluate("""el => {
            const box = el.getBoundingClientRect();
            return el.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
        }""")
        with page.expect_response(lambda response: response.request.method == "DELETE") as closed:
            button.click()
        assert closed.value.ok
        page.locator("#pane-tabs .ptab.active").get_by_text("events.csv", exact=True).wait_for()


def test_closing_the_case_leaves_no_case_open(page):
    command(page, "close-case")
    page.wait_for_function(
        "document.getElementById('casecombo-label').innerText === 'No case open'"
    )
    assert page.locator("#body tr[data-row]").count() == 0
    assert page.locator("#artifacts").is_hidden()
    page.locator("#grid-empty").get_by_role("button", name="Open case library").click()
    assert page.get_by_role("tabpanel", name="Cases").is_visible()


def test_the_case_menu_closes_the_case(page):
    command(page, "close-case")
    page.wait_for_function(
        "document.getElementById('casecombo-label').innerText === 'No case open'"
    )


# -- display settings --------------------------------------------------------------------------


def test_the_display_settings_change_the_density_and_the_palette(page):
    command(page, "display-settings")
    page.wait_for_selector("#settings-modal.show")
    assert page.locator("#row-height").count() == 0, (
        "the row height has one window: View > Row height"
    )
    background = lambda: page.evaluate("getComputedStyle(document.body).backgroundColor")  # noqa: E731
    light = background()
    page.select_option("#palette-theme", "dark")
    page.wait_for_function(f"getComputedStyle(document.body).backgroundColor !== {light!r}")
    page.select_option("#palette-theme", "custom")
    page.wait_for_selector("#palette-colours", state="visible")
    page.eval_on_selector(
        '[data-colour="window"]',
        "e => { e.value = '#223344'; e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); }",
    )
    page.wait_for_function("getComputedStyle(document.body).backgroundColor === 'rgb(34, 51, 68)'")
    page.click("#palette-reset")
    page.wait_for_function("getComputedStyle(document.body).backgroundColor !== 'rgb(34, 51, 68)'")
    page.select_option("#palette-theme", "light")
    page.wait_for_function(f"getComputedStyle(document.body).backgroundColor === {light!r}")
    page.select_option("#scale", "1.25")
    page.wait_for_function("getComputedStyle(document.querySelector('.app')).zoom === '1.25'")
    page.select_option("#scale", "1")


# -- the update band ---------------------------------------------------------------------------


def _with_update(page, available=True):
    commands = updates.command("host", "9.9.9")
    page.route(
        "**/api/version",
        lambda route: route.fulfill(
            json={
                "available": available,
                "latest": "9.9.9",
                "current": "0.8.3",
                "command": commands,
                "note": updates.guidance("host"),
                "url": "https://example.test/releases/9.9.9",
            }
        ),
    )
    page.evaluate("localStorage.removeItem('fb-update-dismissed')")
    page.reload()
    page.wait_for_selector("#menubar")
    return commands[0]


def test_the_update_band_names_the_version_and_gives_the_command(page):
    expected_command = _with_update(page)
    page.wait_for_selector("#update-bar", state="visible")
    assert "9.9.9" in page.inner_text("#update-text") and "0.8.3" in page.inner_text("#update-text")
    assert page.inner_text("#update-command") == expected_command
    assert "Press Enter" in page.get_attribute("#update-command", "title")
    banner = page.locator("#update-bar")
    copy = page.locator("#update-copy")
    assert banner.bounding_box()["height"] <= copy.bounding_box()["height"] + 8
    page.set_viewport_size({"width": 390, "height": 760})
    assert banner.bounding_box()["height"] < 150
    copy.click()
    page.wait_for_function("document.getElementById('status').innerText.includes('copied')")
    assert page.evaluate("navigator.clipboard.readText()") == expected_command


def test_the_update_link_opens_the_release_and_dismiss_hides_the_band_for_that_version(page):
    _with_update(page)
    page.wait_for_selector("#update-bar", state="visible")
    page.evaluate(
        "(() => { window.__opened = []; window.open = (url) => { window.__opened.push(url); }; })()"
    )
    page.click("#update-link")
    assert page.evaluate("window.__opened") == ["https://example.test/releases/9.9.9"]
    page.click("#update-dismiss")
    page.wait_for_selector("#update-bar", state="hidden")
    page.reload()
    page.wait_for_selector("#menubar")
    page.wait_for_timeout(800)
    assert not page.is_visible("#update-bar"), "a dismissed version stays dismissed"


def test_no_band_when_there_is_nothing_newer(page):
    _with_update(page, available=False)
    page.wait_for_timeout(800)
    assert not page.is_visible("#update-bar")
