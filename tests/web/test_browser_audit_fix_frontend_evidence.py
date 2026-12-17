"""Stable evidence references and editor behavior with benign synthetic records."""

import httpx
from _audit import cell, command, import_more
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def test_source_window_refuses_an_index_that_now_names_another_analysis(server):
    case = make_case(server, "Source reference", "Name\nOriginal evidence\n")
    with browser_page(server[0], "Source reference") as page:
        import_more(page, server, "other.csv", "Name\nUnrelated evidence\n")
        page.wait_for_function("rowsRequest === null")
        # A normal reordering in a second client leaves the first client's displayed
        # index stale. Its source-record request should fail closed, not show the
        # unrelated file as if it were the selected row.
        assert page.evaluate("state.openCase.analyses[0].label") == "events.csv"
        httpx.post(
            f"{server[0]}/api/cases/{case}/analyses/reorder", json={"order": [1, 0]}
        ).raise_for_status()
        page.evaluate("openSourceRow(0, 1)")
        assert "Unrelated evidence" not in page.locator("#source-row-list").inner_text()
        expect(page.locator("#copy-evidence-link")).to_be_disabled()
        expect(page.locator("#source-row-grid")).to_be_disabled()


def test_loading_a_wide_row_keeps_the_formatted_display_value_and_far_fields(server):
    header = ["Timestamp", "RuleTitle", "Level", "Computer", "Channel"] + [
        f"Field{i}" for i in range(130)
    ]
    values = ["2026-11-01T09:00:00Z", "Audit observation", "high", "LAB", "App-A"] + [
        f"value-{i}" for i in range(130)
    ]
    name = "Wide formatted row"
    case = make_case(server, name, ",".join(header) + "\n" + ",".join(values) + "\n")
    httpx.post(f"{server[0]}/api/cases/{case}/analyses/0/profile", json={}).raise_for_status()
    with browser_page(server[0], name) as page:
        page.evaluate("""copyPrefs.dateFormat='custom'; copyPrefs.pattern='dd/MM/yyyy HH:mm';
          loadRows(true)""")
        page.wait_for_function("rowsRequest === null && state.payload.projection !== null")
        shown = cell(page, 0, 0).inner_text()
        assert shown == "01/11/2026 09:00"
        cell(page, 0, 0).click()
        expect(page.locator("#note-input")).to_be_visible()
        assert page.evaluate("state.rows[0][1]") == shown
        assert page.evaluate("state.rows[0][state.columns.indexOf('Field129')]") == "value-129"
        expect(page.locator("#selected-cell-content")).to_have_text(shown)


def test_report_editor_refuses_to_modify_a_merged_table_by_dom_cell_index(server):
    name = "Merged table report"
    case = make_case(server, name, "Name\nOne\n")
    drafts = f"{server[0]}/api/cases/{case}/report-drafts"
    draft = httpx.post(drafts, json={"title": "Merged heading"}).raise_for_status().json()
    body = (
        '<table><thead><tr><th colspan="2">Summary heading</th></tr></thead>'
        "<tbody><tr><td>Cell A</td><td>Cell B</td></tr></tbody></table>"
    )
    httpx.put(
        drafts + "/" + draft["id"],
        json={
            "revision": draft["revision"],
            "title": draft["title"],
            "body": body,
        },
    ).raise_for_status()
    with browser_page(server[0], name) as page:
        command(page, "report-drafts", menu="case")
        page.get_by_role("button", name="Merged heading", exact=True).click()
        page.uncheck("#draft-autosave")
        editor = page.frame_locator("#draft-editor")
        table = editor.locator("table")
        expect(table).to_be_visible()
        before = table.evaluate("table => table.outerHTML")
        editor.get_by_role("cell", name="Cell A").click()
        page.get_by_role("button", name="Delete column", exact=True).click()
        assert table.evaluate("table => table.outerHTML") == before
        expect(page.locator("#draft-status")).to_contain_text("merged", ignore_case=True)


def test_shortcuts_explain_grouped_grid_priority(page):
    command(page, "shortcuts", menu="help")
    # Keep the established keyboard gesture but make its contextual priority visible.
    expect(page.locator("#shortcuts-modal")).to_contain_text("Ctrl+K collapses groups")


def test_search_opens_a_kept_closed_record_only_after_explicit_reopen(server):
    case = make_case(server, "Search kept record", "Name\nRetained note\nOther\n")
    with browser_page(server[0], "Search kept record") as page:
        import_more(page, server, "open.csv", "Name\nOther open grid\n")
        # Closing an analysis only changes the session; its synthetic evidence is retained.
        endpoint = f"{server[0]}/api/cases/{case}/analyses/0"
        response = httpx.delete(endpoint)
        assert response.is_success, response.text
        page.evaluate("(id) => openCase(id)", case)
        command(page, "global-search")
        page.fill("#global-text", "Retained note")
        page.locator('#search-modal [data-act="global-run"]').click()
        expect(page.locator("#global-summary")).to_contain_text("1 hit(s)")
        page.keyboard.press("Escape")
        row = page.locator("#search-result-native #body tr[data-row]", has_text="Retained note")
        row.get_by_role("button", name="Open source row").click(timeout=15000)
        expect(page.locator("#source-row-list")).to_contain_text("Retained note")
        assert len(page.request.get(f"{server[0]}/api/cases/{case}").json()["analyses"]) == 1
        expect(page.locator("#source-row-grid")).to_have_text("Reopen source in Analyses")
        page.click("#source-row-grid")
        expect(page.locator("#body tr.sel")).to_contain_text("Retained note")
