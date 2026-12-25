"""The Host client, driven by a real browser and a real mouse.

The contract tests read app.js as text and call the API directly, which is how a menu that
no mouse could ever operate shipped: the item's click handler worked when a script called
it, and never when a hand pressed it. These tests press.

They need Playwright and its Chromium; without them the file is skipped, never failed.
"""

import httpx
import pytest
from _audit import command
from _browser import browser_page, serving  # noqa: E402

from fireblade.core.investigations import InvestigationLibrary


@pytest.fixture(scope="module")
def host(tmp_path_factory):
    root = tmp_path_factory.mktemp("browser-cases")
    InvestigationLibrary(root).create("Browser case", "driven by a test", "windows")
    with serving(root) as base:
        identifier = httpx.get(f"{base}/api/cases").json()["cases"][0]["id"]
        csv_text = "Time,Host,User,Event\n2026-11-01T10:00:00Z,PC01,alice,4624\n2026-11-01T10:05:00Z,PC01,bob,4625\n"
        sent = httpx.post(
            f"{base}/api/cases/{identifier}/upload",
            params={"organization": "files"},
            files={"file": ("events.csv", csv_text.encode(), "text/csv")},
        )
        assert sent.status_code == 200, sent.text
        yield base


@pytest.fixture()
def page(host):
    with browser_page(host, "Browser case") as opened:
        yield opened


def _press(page, selector):
    """Mouse down and mouse up on the element: what a hand does, not element.click()."""
    box = page.locator(selector).first.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.up()


def test_a_menu_command_runs_when_it_is_pressed_with_the_mouse(page):
    _press(page, '.menubar .m[data-menu="view"]')
    assert page.locator(".menu.show").count() == 1
    _press(page, '.menu.show [data-act="messages"]')
    page.wait_for_selector("#messages-modal.show")
    assert page.locator(".menu.show").count() == 0, "the menu closes once its command ran"


def test_every_menu_opens_and_lists_its_commands(page):
    names = page.eval_on_selector_all(
        ".menubar .m[data-menu]", "els => els.map(e => e.dataset.menu)"
    )
    assert len(names) >= 8
    for name in names:
        _press(page, f'.menubar .m[data-menu="{name}"]')
        assert page.locator(f'.menu[data-for="{name}"].show [data-act]').count() > 0, name
        page.mouse.click(700, 500)
        assert page.locator(".menu.show").count() == 0, name


def test_narrow_menus_fit_the_window_and_are_operable_by_keyboard(page):
    page.set_viewport_size({"width": 390, "height": 640})
    trigger = page.locator("#menubar").get_by_role("button", name="Export", exact=True)
    trigger.focus()
    page.keyboard.press("Enter")
    popup = page.locator('.menu[data-for="exporter"]')
    popup.wait_for()
    bounds = popup.bounding_box()
    assert 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= 391
    assert trigger.get_attribute("aria-expanded") == "true"
    assert popup.locator(":focus").count() == 1
    page.keyboard.press("Escape")
    assert popup.is_hidden()
    assert trigger.evaluate("el => el === document.activeElement")
    assert trigger.get_attribute("aria-expanded") == "false"


def test_narrow_workspaces_keep_their_controls_and_artifact_drawer(page):
    page.set_viewport_size({"width": 390, "height": 760})
    drawer = page.locator("#artifacts")
    toggle = page.get_by_role("button", name="Artifacts", exact=True)
    drawer.wait_for(state="hidden")
    details = page.locator("#details")
    assert details.bounding_box()["height"] < 40
    page.locator("#body tr[data-row] td[data-cell]").first.click()
    page.locator(".detail-fields").wait_for()
    assert details.bounding_box()["height"] > 40
    toggle.click()
    assert drawer.is_visible()
    close = drawer.get_by_role("button", name="Close artifacts panel")
    close.click()
    assert drawer.is_hidden()

    page.locator('[data-tab="cases"]').click()
    assert drawer.is_hidden()
    page.locator('[data-tab="timeline"]').click()
    for selector in ("#timeline-build", "#timeline-export", '[data-act="tl-isolate"]'):
        bounds = page.locator(selector).bounding_box()
        assert 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= 391
    page.locator('[data-tab="analyses"]').click()
    assert drawer.is_hidden()


def test_findings_switches_workspaces_and_back_returns_to_the_previous_finding(page):
    findings = page.locator("#tab-findings")
    assert findings.get_attribute("aria-expanded") == "false"
    findings.click()
    page.get_by_role("button", name="IOC hunting", exact=True).click()
    assert page.locator("#ioc-view").is_visible()
    assert findings.get_attribute("aria-controls") == "ioc-view"
    assert findings.get_attribute("aria-expanded") == "false"
    findings.focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("End")
    assert page.get_by_role("button", name="Attack graph", exact=True).evaluate(
        "(el) => el === document.activeElement"
    )
    page.keyboard.press("Enter")
    assert page.locator("#graph-view").is_visible()
    assert page.locator("#ioc-view").is_hidden()
    assert findings.locator("#findings-label").inner_text() == "Attack graph"
    assert findings.get_attribute("aria-selected") == "true"
    page.click("#workspace-back")
    assert page.locator("#ioc-view").is_visible()
    assert page.locator("#graph-view").is_hidden()


def test_the_last_workspace_tab_is_reachable_in_a_narrow_window(page):
    page.set_viewport_size({"width": 560, "height": 580})
    toolbar = page.get_by_role("group", name="Case tools")
    import_evidence = toolbar.get_by_role("button", name="Import evidence")
    strip = page.get_by_role("tablist", name="Workspace views")
    memory_tab = strip.get_by_role("tab", name="Memory")
    analyses_tab = strip.get_by_role("tab", name="Analyses")
    findings_tab = strip.get_by_role("tab", name="Findings")
    import_evidence.focus()
    page.keyboard.press("Tab")
    assert analyses_tab.evaluate("(el) => el === document.activeElement")
    assert [tab.get_attribute("data-tab") for tab in strip.get_by_role("tab").all()] == [
        "cases",
        "imports",
        "disks",
        "recovery",
        "memory",
        "analyses",
        "timeline",
        "findings",
        "actions",
    ]
    page.keyboard.press("ArrowRight")
    assert strip.get_by_role("tab", name="Timeline & correlations").evaluate(
        "(el) => el === document.activeElement"
    )
    page.keyboard.press("End")
    assert strip.get_by_role("tab", name="Actions & tracking").evaluate(
        "(el) => el === document.activeElement"
    )
    page.keyboard.press("ArrowLeft")
    assert findings_tab.evaluate("(el) => el === document.activeElement")
    assert findings_tab.get_attribute("aria-selected") == "false"
    assert analyses_tab.get_attribute("aria-selected") == "true"
    box = findings_tab.bounding_box()
    assert 0 <= box["x"] and box["x"] + box["width"] <= 560
    page.keyboard.press("Enter")
    page.get_by_role("button", name="Attack graph", exact=True).press("Enter")
    graph_tab = strip.get_by_role("tab", name="Attack graph")
    assert graph_tab.get_attribute("aria-selected") == "true"
    graph = page.get_by_role("tabpanel", name="Attack graph")
    assert graph.is_visible()
    page.keyboard.press("Tab")
    assert graph.evaluate("(el) => el === document.activeElement")
    page.keyboard.press("Shift+Tab")
    assert graph_tab.evaluate("(el) => el === document.activeElement")
    export = graph.get_by_role("button", name="Export PNG")
    export_box = export.bounding_box()
    graph_box = graph.bounding_box()
    assert export_box["x"] + export_box["width"] <= graph_box["x"] + graph_box["width"]
    export.click(trial=True)
    page.keyboard.press("Home")
    assert strip.get_by_role("tab", name="Cases").evaluate("(el) => el === document.activeElement")
    page.keyboard.press("ArrowLeft")
    assert strip.get_by_role("tab", name="Actions & tracking").evaluate(
        "(el) => el === document.activeElement"
    )
    page.keyboard.press("Home")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    assert strip.get_by_role("tab", name="Files & recovery").evaluate(
        "(el) => el === document.activeElement"
    )
    page.keyboard.press("ArrowRight")
    assert memory_tab.evaluate("(el) => el === document.activeElement")
    page.keyboard.press("ArrowRight")
    assert analyses_tab.evaluate("(el) => el === document.activeElement")
    page.keyboard.press("Space")
    assert strip.get_by_role("tab", name="Analyses", selected=True).count() == 1
    assert page.get_by_role("tabpanel", name="Analyses").is_visible()


def test_workspace_zoom_keeps_the_status_and_uses_the_available_width(page):
    page.set_viewport_size({"width": 850, "height": 700})
    command(page, "display-settings")
    page.locator("#scale").select_option("1.75")
    page.locator('#settings-modal [data-act="settings-close"]').click()
    status = page.locator(".statusbar").bounding_box()
    assert abs(status["y"] + status["height"] - 700) < 2
    assert page.locator("#artifacts").is_hidden()
    trigger = page.locator("#menubar").get_by_role("button", name="Export", exact=True)
    trigger.focus()
    page.keyboard.press("Enter")
    bounds = page.locator('.menu[data-for="exporter"]').bounding_box()
    assert 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= 851
    assert 0 <= bounds["y"] and bounds["y"] + bounds["height"] <= 701


def test_actions_subtabs_can_be_selected_by_keyboard(page):
    page.set_viewport_size({"width": 320, "height": 620})
    workspace_tab = page.get_by_role("tab", name="Actions & tracking")
    workspace_tab.focus()
    page.keyboard.press("Enter")
    workspace_panel = page.get_by_role("tabpanel", name="Actions & tracking")
    page.keyboard.press("Tab")
    assert workspace_panel.evaluate("(panel) => panel === document.activeElement")
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.textContent.trim()") == "Actions"

    strip = workspace_panel.get_by_role("tablist", name="Actions & tracking views")
    assert strip.get_by_role("tab", selected=True).inner_text() == "Actions"
    page.keyboard.press("ArrowRight")
    assert strip.get_by_role("tab", name="Indicators").evaluate(
        "(tab) => tab === document.activeElement"
    )
    assert workspace_panel.get_by_role("tabpanel", name="Actions", exact=True).is_visible()
    page.keyboard.press("Space")
    assert strip.get_by_role("tab", selected=True).inner_text() == "Indicators"
    assert workspace_panel.get_by_role("tabpanel", name="Indicators").is_visible()
    assert workspace_panel.get_by_role("tabpanel", name="Actions", exact=True).is_hidden()

    page.keyboard.press("End")
    page.keyboard.press("Enter")
    log_tab = strip.get_by_role("tab", name="Investigation log", selected=True)
    assert log_tab.is_visible()
    box = log_tab.bounding_box()
    assert 0 <= box["x"] and box["x"] + box["width"] <= 321
    assert workspace_panel.get_by_role("tabpanel", name="Investigation log").is_visible()
    page.keyboard.press("Home")
    page.keyboard.press("ArrowLeft")
    assert strip.get_by_role("tab", name="Investigation log").evaluate(
        "(tab) => tab === document.activeElement"
    )


def test_new_action_without_an_open_case_shows_a_case_prompt(page):
    command(page, "close-case")
    page.get_by_role("tab", name="Actions & tracking").click()
    page.get_by_role("textbox", name="New action title").fill("Review documentation")
    page.get_by_role("button", name="Add action", exact=True).click()

    assert page.locator("#status").inner_text() == "Open a case first"


def test_investigation_log_commands_prompt_for_a_case(page):
    command(page, "close-case")
    for name in (
        "Hypotheses…",
        "Incident intake…",
        "Follow-up XLSX",
        "Investigation report (Word)",
    ):
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("tab", name="Actions & tracking").click()
        page.get_by_role("tab", name="Investigation log", exact=True).click()
        assert page.locator("#status").inner_text() != "Open a case first"
        page.get_by_role("button", name=name, exact=True).click()
        assert page.locator("#status").inner_text() == "Open a case first", name


def test_actions_group_by_the_displayed_status_and_owner(page):
    page.get_by_role("tab", name="Actions & tracking").click()
    actions = page.get_by_role("tabpanel", name="Actions", exact=True)
    actions.get_by_role("textbox", name="New action title").fill("Review documentation")
    actions.get_by_label("Action owner").select_option("client")
    actions.get_by_role("button", name="Add action", exact=True).click()
    actions.get_by_role("cell", name="Review documentation").wait_for()
    group = actions.get_by_role("button", name="Group…", exact=True)

    group.click()
    dialog = page.locator("#table-group-modal")
    dialog.get_by_label("Status", exact=True).check()
    dialog.get_by_role("button", name="Apply grouping", exact=True).click()
    assert actions.get_by_role("button", name="▸ Status · To do (1)", exact=True).is_visible()

    group.click()
    dialog.get_by_label("Status", exact=True).uncheck()
    dialog.get_by_label("Owner", exact=True).check()
    dialog.get_by_role("button", name="Apply grouping", exact=True).click()
    assert actions.get_by_role("button", name="▸ Owner · Client (1)", exact=True).is_visible()


def test_dark_rows_and_errors_keep_readable_contrast(page):
    command(page, "display-settings")
    page.locator("#palette-theme").select_option("dark")
    page.locator('#settings-modal [data-act="settings-close"]').click()
    layout = page.locator("#import-layout")
    assert layout.evaluate("node => getComputedStyle(node).colorScheme") == "dark"
    page.evaluate("say('Analysis file missing', true)")
    _press(page, '.menubar .m[data-menu="view"]')
    _press(page, '.menu.show [data-act="messages"]')
    page.locator("#messages-modal.show").wait_for()
    ratios = page.evaluate(r"""() => {
      const luminance = (color) => color.match(/\d+/g).slice(0, 3).map(Number)
        .map(value => value / 255).map(value => value <= .04045
          ? value / 12.92 : ((value + .055) / 1.055) ** 2.4)
        .reduce((total, value, index) => total + value * [.2126, .7152, .0722][index], 0);
      return ['#status', '#body .rowid', '#messages-list .message.bad .when',
              '#messages-list .message.bad span:last-child'].map(selector => {
        const element = document.querySelector(selector);
        const foreground = luminance(getComputedStyle(element).color);
        let surface = element;
        let background = getComputedStyle(surface).backgroundColor;
        while (background === 'rgba(0, 0, 0, 0)' && surface.parentElement) {
          surface = surface.parentElement;
          background = getComputedStyle(surface).backgroundColor;
        }
        const base = luminance(background);
        return (Math.max(foreground, base) + .05) / (Math.min(foreground, base) + .05);
      });
    }""")
    assert all(ratio >= 4.5 for ratio in ratios), ratios


def test_a_narrow_toolbar_keeps_case_controls_and_contextual_layout(page):
    toolbar = page.locator(".toolbar")
    for width in (1100, 800, 680, 391):
        page.set_viewport_size({"width": width, "height": 580})
        assert toolbar.evaluate("el => el.scrollWidth === el.clientWidth")
        for control in ("#workspace-back", "#casecombo", '[data-act="import-evidence"]'):
            button = toolbar.locator(control)
            assert button.is_visible()
            assert button.bounding_box()["x"] + button.bounding_box()["width"] <= width
        assert page.locator("#analysis-bar #import-layout").is_visible()
    assert toolbar.get_by_role("button").count() == 3
    page.click("#tab-imports")
    assert page.locator("#import-layout").is_hidden()
    command(page, "analysis-layout")
    assert page.locator("#import-layout").evaluate("(el) => el === document.activeElement")
    command(page, "display-settings")
    assert page.locator("#settings-modal").is_visible()


def test_the_case_indicator_opens_the_case_list_by_keyboard(page):
    button = page.get_by_role("button", name="Open case list")
    button.focus()
    page.keyboard.press("Enter")
    assert page.locator("#cases-view").is_visible()
    assert page.locator("#cases-body").get_by_text("Browser case", exact=True).is_visible()


def test_row_details_scroll_without_covering_cell_note_buttons(page):
    page.locator("#body tr[data-row] td[data-cell]").first.click()
    fields = page.locator(".detail-fields")
    editor = page.get_by_role("textbox", name="Bookmark note")
    assert editor.is_visible()
    last_note = fields.get_by_role("button", name="Add cell note for Event")
    last_note.click()
    assert page.locator("#ask-modal").is_visible()
    assert editor.is_visible()


def test_a_dialog_is_moved_by_its_title_and_resized_from_its_corner(page):
    page.evaluate("document.getElementById('settings-modal').classList.add('show')")
    dialog = page.locator("#settings-modal .dialog")
    page.wait_for_function("document.querySelector('#settings-modal .dialog').dataset.free === '1'")
    start = dialog.bounding_box()
    title = page.locator("#settings-modal .dialog h3").bounding_box()
    page.mouse.move(title["x"] + 20, title["y"] + 8)
    page.mouse.down()
    page.mouse.move(title["x"] - 160, title["y"] + 90, steps=5)
    page.mouse.up()
    moved = dialog.bounding_box()
    assert moved["x"] < start["x"] - 100 and moved["y"] > start["y"] + 60
    page.mouse.move(moved["x"] + moved["width"] - 4, moved["y"] + moved["height"] - 4)
    page.mouse.down()
    page.mouse.move(moved["x"] + moved["width"] + 90, moved["y"] + moved["height"] + 60, steps=5)
    page.mouse.up()
    resized = dialog.bounding_box()
    assert resized["width"] > moved["width"] + 50 and resized["height"] > moved["height"] + 30


def test_wide_dialog_resizes_and_restores_inside_a_narrow_viewport(page):
    _press(page, '.menubar .m[data-menu="filters"]')
    page.locator('.menu.show [data-act="global-search"]').click()
    dialog = page.locator("#search-modal .dialog")
    page.wait_for_function("document.querySelector('#search-modal .dialog').dataset.free")
    assert dialog.bounding_box()["width"] >= 760
    search = dialog.get_by_role("button", name="Search", exact=True)
    search.click()

    page.set_viewport_size({"width": 390, "height": 480})
    for reopen in (False, True):
        if reopen:
            _press(page, '.menubar .m[data-menu="filters"]')
            page.locator('.menu.show [data-act="global-search"]').click()
            page.wait_for_function("document.querySelector('#search-modal .dialog').dataset.free")
        page.wait_for_function("""() => {
          const rect = document.querySelector('#search-modal .dialog').getBoundingClientRect();
          return rect.width > 0 && rect.left >= 0 && rect.top >= 0
            && rect.right <= innerWidth && rect.bottom <= innerHeight;
        }""")
        box = dialog.bounding_box()
        assert 0 <= box["x"] <= box["x"] + box["width"] <= 390
        assert 0 <= box["y"] <= box["y"] + box["height"] <= 480
        dialog.get_by_role("textbox", name="Text").fill("alice")
        search.click()
        dialog.get_by_role("button", name="Close", exact=True).click()
        assert not dialog.is_visible()


def test_the_splitters_resize_the_tree_and_the_details_and_reset_on_double_click(page):
    tree = page.locator("#artifacts")
    before = tree.bounding_box()["width"]
    bar = page.locator(".splitter.vsplit").bounding_box()
    page.mouse.move(bar["x"] + 2, bar["y"] + 150)
    page.mouse.down()
    page.mouse.move(bar["x"] - 140, bar["y"] + 150, steps=5)
    page.mouse.up()
    assert tree.bounding_box()["width"] > before + 100
    page.locator(".splitter.vsplit").dblclick()
    assert abs(tree.bounding_box()["width"] - before) < 2


def test_splitters_follow_the_tree_on_the_left_and_details_above_the_grid(page):
    page.evaluate(
        "copyPrefs.tree = 'left'; applyTreePosition(); "
        "copyPrefs.details = 'top'; applyDetailsPosition()"
    )
    tree = page.locator("#artifacts")
    details = page.locator("#details")
    bar = page.locator(".splitter.vsplit").bounding_box()
    row_bar = page.locator(".splitter.hsplit").bounding_box()
    grid = page.locator("#analysis-view > .gridwrap").bounding_box()
    tree_bounds = tree.bounding_box()
    details_bounds = details.bounding_box()
    assert tree_bounds["x"] + tree_bounds["width"] <= bar["x"] < grid["x"]
    assert details_bounds["y"] + details_bounds["height"] <= row_bar["y"] < grid["y"]
    page.mouse.move(bar["x"] + 2, bar["y"] + 100)
    page.mouse.down()
    page.mouse.move(bar["x"] + 42, bar["y"] + 100, steps=5)
    page.mouse.up()
    assert tree.bounding_box()["width"] > tree_bounds["width"] + 30
    page.mouse.move(row_bar["x"] + 300, row_bar["y"] + 2)
    page.mouse.down()
    page.mouse.move(row_bar["x"] + 300, row_bar["y"] + 42, steps=5)
    page.mouse.up()
    assert details.bounding_box()["height"] > details_bounds["height"] + 30


def test_every_dialog_a_menu_opens_keeps_its_buttons_on_screen(page):
    """Each available dialog opens, fills and fits; never execute its submit action.

    Use explicit command/destination pairs so a slow read cannot be silently skipped.
    Do not run menu actions that immediately write, export, remove or start work.
    The ordinary CSV fixture has no detector-specific EVTX links or existing
    bookmark notes to replace. The add-note dialog still checks the same editor.
    """
    page.set_viewport_size({"width": 1400, "height": 760})
    dialogs = [
        ("case", "new-case", "case-modal"),
        ("case", "import-evidence", "import-source-modal"),
        ("case", "case-autosave", "help-modal"),
        ("case", "case-information", "case-information-modal"),
        ("case", "case-history", "history-modal"),
        ("case", "resume-investigation", "resume-investigation-modal"),
        ("case", "report", "report-modal"),
        ("case", "report-drafts", "report-drafts-modal"),
        ("detection", "detrules-open", "detrules-modal"),
        ("exporter", "report", "report-modal"),
        ("edit", "track-row", "tracking-modal"),
        ("edit", "note-selection", "ask-modal"),
        ("view", "summaries", "summaries-modal"),
        ("view", "row-height", "rowheight-modal"),
        ("view", "sort-priority", "sort-modal"),
        ("view", "open-analyses", "analyses-modal"),
        ("view", "messages", "messages-modal"),
        ("view", "preferences", "prefs-modal"),
        ("view", "display-settings", "settings-modal"),
        ("view", "workspace-guide", "help-modal"),
        ("view", "profiles-plugins", "compat-modal"),
        ("view", "legend", "help-modal"),
        ("filters", "expression-text", "ask-modal"),
        ("filters", "expression-andor", "expression-modal"),
        ("filters", "add-filter", "ask-modal"),
        ("filters", "global-search", "search-modal"),
        ("analysis", "group-column", "group-modal"),
        ("analysis", "columns", "columns-modal"),
        ("analysis", "views", "views-modal"),
        ("analysis", "rules", "rules-modal"),
        ("analysis", "derived", "derived-modal"),
        ("analysis", "derived-check", "derived-check-modal"),
        ("analysis", "cell-json", "cell-modal"),
        ("analysis", "integrity", "integrity-modal"),
        ("analysis", "highlight-text", "ask-modal"),
        ("analysis", "coverage-open", "coverage-modal"),
        ("analysis", "date-filter", "date-modal"),
        ("help", "feature-directory", "feature-dialog"),
        ("help", "palette", "palette-modal"),
        ("help", "shortcuts", "shortcuts-modal"),
        ("help", "help-coverage", "help-modal"),
        ("help", "help-ioc", "help-modal"),
        ("help", "help-timeline", "help-modal"),
        ("help", "help-licenses", "help-modal"),
        ("help", "about", "about-modal"),
    ]
    # Wait for contents that are read after opening, not a fixed millisecond
    # delay and not merely a visible (possibly still empty) progress frame.
    ready = {
        "case-information-modal": "document.querySelector('#case-info-save:enabled')",
        "history-modal": "!document.querySelector('#history-list').innerText.startsWith('Reading')",
        "resume-investigation-modal": "['resume-observations', 'resume-files'].every(id => document.getElementById(id).innerText !== 'Loading…')",
        "report-drafts-modal": "document.querySelector('#draft-status').innerText !== 'Loading drafts…'",
        "detrules-modal": "document.querySelector('#detrules-summary').innerText.trim() !== ''",
        "analyses-modal": "document.querySelector('#analyses-list [data-analysis-line]')",
        "prefs-modal": "document.querySelector('#prefs-runtime label') && document.querySelector('#prefs-profiles label') && document.querySelector('#prefs-query-threads').value !== ''",
        "compat-modal": "document.querySelector('#compat-where').innerText.startsWith('Presentation plugins folder:')",
        "integrity-modal": "document.querySelector('#integrity-body .integrity-table')",
        "coverage-modal": "!document.querySelector('#coverage-note').innerText.startsWith('Reading')",
        "feature-dialog": "document.querySelector('#feature-dialog .fd-group')",
    }
    seen = set()
    for menu, action, target in dialogs:
        if menu == "edit" or action == "cell-json":
            page.locator("#body tr[data-row] td[data-cell]").first.click()
        page.locator(f'.menubar .m[data-menu="{menu}"]').click()
        popup = page.locator(f'.menu[data-for="{menu}"].show')
        popup.wait_for()
        if action == "note-selection":
            assert popup.locator('[data-act="note-replace"]').is_hidden()
        popup.locator(f'[data-act="{action}"]').click()
        native = target == "feature-dialog"
        shown = page.locator(f"#{target}" + ("[open]" if native else ".show"))
        shown.wait_for()
        if target in ready:
            try:
                page.wait_for_function(ready[target])
            except Exception as error:
                raise AssertionError(
                    f"{action} did not finish reading: {shown.inner_text()[:800]} | "
                    + page.inner_text("#status")
                ) from error
        page.evaluate(
            "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
        )
        dialog = shown if native else shown.locator(".dialog").first
        geometry = dialog.evaluate(
            """dialog => {
                const rect = element => {
                    const {left, top, right, bottom} = element.getBoundingClientRect();
                    return {left, top, right, bottom};
                };
                return {
                    bounds: rect(dialog),
                    buttons: [...dialog.querySelectorAll(
                        ".foot button, button.close, #draft-close, .draft-document-bar button, .fd-titlebar button"
                    )].filter(button => button.getClientRects().length && getComputedStyle(button).visibility !== "hidden")
                      .map(button => [button.innerText || button.getAttribute("aria-label"), rect(button)])
                };
            }"""
        )
        bounds = geometry["bounds"]
        assert bounds["left"] >= -1 and bounds["top"] >= -1, (action, geometry)
        assert bounds["right"] <= 1401 and bounds["bottom"] <= 761, (action, geometry)
        assert geometry["buttons"], (action, "no visible dialog controls")
        for label, button in geometry["buttons"]:
            assert button["left"] >= -1 and button["top"] >= -1, (action, label, button)
            assert button["right"] <= 1401 and button["bottom"] <= 761, (action, label, button)
        seen.add((menu, action, target))
        # Real keyboard dismissal, including ask-cancellation and native dialogs.
        # Do not remove CSS classes behind the application's back.
        page.keyboard.press("Escape")
        shown.wait_for(state="hidden")
        page.locator(".modal.show").wait_for(state="hidden")
        page.locator(".menu.show").wait_for(state="hidden")
    assert seen == set(dialogs)
    assert len(seen) == len(dialogs) >= 25


def test_every_shortcut_a_menu_announces_is_wired(page):
    """Each shortcut announced in the menu or source chooser must open its destination."""
    hints = page.eval_on_selector_all(
        ".menu .item .key, #import-source-modal [data-act] .key",
        "els => els.map(e => [e.closest('[data-act]').dataset.act, e.textContent.trim()])",
    )
    announced = {act: keys for act, keys in hints}
    # What each combination opens, by the command it is announced beside.
    expected = {
        "import-file": ("Control+o", '#import-modal.show #import-title:text-is("Import a file")'),
        "import-folder": (
            "Control+Shift+I",
            '#import-modal.show #import-title:text-is("Parse a folder")',
        ),
        "global-search": ("Control+f", "#search-modal.show"),
        "palette": ("Control+k", "#palette-modal.show"),
    }
    for act, (combination, result) in expected.items():
        assert announced[act].lower() == combination.replace("Control", "Ctrl").lower()
        page.keyboard.press(combination)
        page.wait_for_selector(result, timeout=5000)
        page.keyboard.press("Escape")
        page.wait_for_selector(".modal.show", state="detached", timeout=5000)

    command(page, "group-column", menu="grid")
    page.locator("#group-levels").get_by_role("checkbox", name="Host", exact=True).check()
    page.locator('#group-modal [data-act="group-apply"]').click()
    toggle = page.locator("#body .group-toggle").first
    toggle.focus()
    for act, combination, expanded in (
        ("expand-groups", "Ctrl+M", "true"),
        ("collapse-groups", "Ctrl+K", "false"),
    ):
        assert announced[act] == f"{combination} in grid"
        page.keyboard.press(combination.replace("Ctrl", "Control"))
        page.wait_for_selector(f'#body .group-toggle[aria-expanded="{expanded}"]')

    # Nothing is announced that no handler owns.
    assert set(announced) <= set(expected) | {
        "export-csv",
        "copy-row",
        "mark-selection",
        "case-save",
        "expand-groups",
        "collapse-groups",
    }, announced


def test_no_menu_offers_the_same_command_twice_or_under_two_names(page):
    for name in page.eval_on_selector_all(".menubar .m", "els => els.map(e => e.dataset.menu)"):
        items = page.eval_on_selector_all(
            f'.menu[data-for="{name}"] .item',
            "els => els.map(e => [e.dataset.act, e.textContent.replace(/Ctrl.*$/, '').trim()])",
        )
        acts = [act for act, _ in items]
        assert len(acts) == len(set(acts)), (name, [a for a in acts if acts.count(a) > 1])
        labels = [label for _, label in items]
        assert len(labels) == len(set(labels)), (name, labels)


def test_detection_menu_opens_the_detection_rules_not_the_colour_rules(page):
    box = page.locator('.menubar .m[data-menu="detection"]').bounding_box()
    page.mouse.move(box["x"] + 5, box["y"] + 5)
    page.mouse.down()
    page.mouse.up()
    item = page.locator('.menu.show [data-act="detrules-open"]').bounding_box()
    page.mouse.move(item["x"] + 8, item["y"] + 5)
    page.mouse.down()
    page.mouse.up()
    page.wait_for_selector("#detrules-modal.show", timeout=10000)
    assert page.locator("#rules-modal.show").count() == 0, "not the colour-rule editor"
