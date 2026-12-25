"""Regression contracts for the Host client's benign data, selection and view state."""

import os

import httpx
import pytest
from _audit import cell, command, pick_import_source
from _browser import browser_page, dismiss_feedback
from conftest import make_case
from playwright.sync_api import expect, sync_playwright


def _settled(page):
    page.wait_for_function("rowsRequest === null")


def test_missing_chromium_leaves_no_playwright_context(monkeypatch, tmp_path):
    from playwright.sync_api import sync_playwright

    monkeypatch.setenv("FIREBLADE_CHROMIUM", str(tmp_path / "absent-chromium"))
    with pytest.raises(pytest.skip.Exception, match="no Chromium available"):
        with browser_page("http://127.0.0.1:9", "Synthetic case"):
            pytest.fail("The browser must fail before navigation")
    with sync_playwright() as playwright:
        assert playwright.chromium.name == "chromium"


@pytest.mark.parametrize("column", [-1, 0])
def test_toggling_the_last_selection_off_leaves_no_action_targets(server, column):
    case = make_case(server, f"Deselect {column}", "Name,Value\nOne,1\nTwo,2\n")
    with browser_page(server[0], f"Deselect {column}") as page:
        _settled(page)
        target = cell(page, 0, column)
        target.click()
        target.click(modifiers=["Control"] if column == -1 else ["Control", "Alt"])
        expect(page.locator("#body tr.sel, #body td.cell-selected")).to_have_count(0)
        # Even keyboard-triggered actions must refuse to act on a deselected row.
        page.evaluate("markSelection(true)")
        marks = (
            httpx.get(f"{server[0]}/api/cases/{case}/analyses/0/bookmarks")
            .raise_for_status()
            .json()
        )
        assert marks["bookmarks"] == []
        expect(page.locator("#status")).to_contain_text("Select a row first")


def test_saving_an_action_title_preserves_its_offset_timestamps(server):
    case = make_case(server, "Action dates", "Name\nOne\n")
    api = f"{server[0]}/api/cases/{case}"
    date, due = "2026-11-21T12:34:56+01:00", "2026-12-22T09:30:15+01:00"
    httpx.post(
        api + "/actions", json={"title": "Before", "date": date, "due": due}
    ).raise_for_status()
    with browser_page(server[0], "Action dates") as page:
        page.click("#tab-actions")
        page.locator("tr[data-action]", has_text="Before").dblclick()
        page.fill("#ae-title", "Updated title")
        page.click("#ae-save")
        expect(page.locator("tr[data-action]", has_text="Updated title")).to_be_visible()
        action = httpx.get(api + "/workspace").raise_for_status().json()["actions"][0]
        assert (action["date"], action["due"]) == (date, due)


def test_importing_unsorted_layout_restores_original_order(server):
    make_case(server, "Unsorted layout", "Name,Value\nzeta,2\nalpha,1\nbeta,3\n")
    with browser_page(server[0], "Unsorted layout") as page:
        _settled(page)
        original = page.evaluate("layoutDocument()")
        assert original["sort"] is None
        page.evaluate("state.sort=0; loadRows(true)")
        _settled(page)
        assert page.evaluate("state.rows.map(row => row[1])") == ["alpha", "beta", "zeta"]
        page.evaluate(
            "(doc) => importLayout(new File([JSON.stringify(doc)], 'layout.json'))", original
        )
        assert page.evaluate("state.rows.map(row => row[1])") == ["zeta", "alpha", "beta"]
        assert page.evaluate("state.sort") is None


def test_explicitly_empty_pins_override_browser_defaults(server):
    case = make_case(server, "Empty pins", "Name,Value\nOne,1\n")
    with browser_page(server[0], "Empty pins") as page:
        _settled(page)
        page.evaluate("copyPrefs.pins=['Name']; saveCopyPrefs(); loadRows(false)")
        _settled(page)
        assert page.evaluate("[...state.pinned]") == [0]
        page.evaluate("state.pinned.clear(); saveLayoutSoon(); flushLayouts()")
        stored = (
            httpx.get(f"{server[0]}/api/cases/{case}/analyses/0/display").raise_for_status().json()
        )
        assert stored["pinned"] == [] and stored["configured"]
        page.evaluate("loadRows(false)")
        _settled(page)
        assert page.evaluate("[...state.pinned]") == []


def test_invalid_layout_is_not_saved(server):
    case = make_case(server, "Invalid layout", "Name,Value\nOne,1\n")
    api = f"{server[0]}/api/cases/{case}/analyses/0/display"
    with browser_page(server[0], "Invalid layout") as page:
        _settled(page)
        before = httpx.get(api).raise_for_status().json()
        invalid = page.evaluate("layoutDocument()")
        invalid["hidden"] = [10000]
        page.evaluate(
            "(doc) => importLayout(new File([JSON.stringify(doc)], 'layout.json'))", invalid
        )
        assert httpx.get(api).raise_for_status().json() == before
        assert not page.locator("#status").inner_text().startswith("Layout imported")


def test_failed_layout_save_preserves_current_display(server):
    case = make_case(server, "Failed layout save", "Name,Value\nOne,1\n")
    with browser_page(server[0], "Failed layout save") as page:
        _settled(page)
        before = page.evaluate("currentDisplay()")
        wanted = page.evaluate("layoutDocument()")
        wanted["pinned"] = [0]
        # Simulate only the unavailable persistence boundary; real grid is unchanged.
        page.route(
            f"**/api/cases/{case}/analyses/0/display",
            lambda route: route.fulfill(status=503, json={"detail": "Temporary write failure"})
            if route.request.method == "POST"
            else route.continue_(),
        )
        page.evaluate(
            "(doc) => importLayout(new File([JSON.stringify(doc)], 'layout.json'))", wanted
        )
        assert page.evaluate("currentDisplay()") == before
        expect(page.locator("#status")).to_contain_text("Temporary write failure")


def test_checklist_conflict_requires_explicit_recovery(server):
    case = make_case(server, "Conflicting checklist", "Name\nOne\n")
    api = f"{server[0]}/api/cases/{case}/checklist"
    with browser_page(server[0], "Conflicting checklist") as page:
        page.click("#checklist-toggle")
        page.locator("button[data-check=prefetch]").click()
        page.fill("#artifact-review-note", "My draft")
        httpx.patch(
            api + "/prefetch", json={"status": "in_progress", "note": "Other note"}
        ).raise_for_status()
        page.click("#artifact-review-save")
        expect(page.locator("#artifact-review-result")).to_contain_text("changed elsewhere")
        # A conflicting note must not overwrite another analyst; explicit reload lets a
        # user inspect that version and retry deliberately.
        expect(page.locator("#artifact-review-save")).to_be_disabled(timeout=3000)
        expect(page.locator("#artifact-review-note")).to_have_value("My draft")
        expect(page.locator("#artifact-review-result")).to_contain_text("Other note")
        page.click("#artifact-review-reopen")
        expect(page.locator("#artifact-review-note")).to_have_value("Other note")
        page.fill("#artifact-review-note", "Merged by analyst")
        page.click("#artifact-review-save")
        expect(page.locator("#artifact-review-modal")).to_be_hidden()
        saved = next(
            item
            for item in httpx.get(api).raise_for_status().json()["checklist"]
            if item["id"] == "prefetch"
        )
        assert saved["note"] == "Merged by analyst"


def test_blocked_browser_storage_still_loads_cases_and_changes_zoom(server):
    make_case(server, "No browser storage")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None
        )
        try:
            page = browser.new_page()
            page.add_init_script(
                """Storage.prototype.getItem = () => { throw new DOMException('Storage disabled', 'SecurityError'); };
                Storage.prototype.setItem = () => { throw new DOMException('Storage disabled', 'QuotaExceededError'); };"""
            )
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(server[0])
            dismiss_feedback(page)
            # Library data must be usable even if every preference write/lookup fails.
            page.click("#tab-cases")
            expect(page.locator("#cases-body")).to_contain_text("No browser storage", timeout=3000)
            command(page, "preferences")
            page.select_option("#prefs-scale", "1.5")
            assert page.evaluate("getComputedStyle(document.querySelector('.app')).zoom") == "1.5"
            page.keyboard.press("Escape")
            command(page, "preferences")
            expect(page.locator("#prefs-scale")).to_have_value("1.5")
            assert not errors
        finally:
            browser.close()


@pytest.mark.parametrize("literal", [False, True])
def test_rule_value_bars_distinguish_empty_and_literal_text(server, literal):
    name = f"Rule blank values {literal}"
    make_case(server, name, "Name,Label\nBlank,\nLiteral,(empty)\nPlain,Present\n")
    with browser_page(server[0], name) as page:
        command(page, "rules")
        page.select_option("#rule-column", "1")
        page.select_option("#rule-operator", "eq")
        # The literal spelling and the absence of a value must be separately labelled.
        label = '"(empty)"' if literal else "(empty)"
        bars = page.locator(".value-bar").filter(has=page.get_by_text(label, exact=True))
        expect(bars).to_have_count(1, timeout=3000)
        bars.click()
        page.locator("#rules-modal button[data-act=rule-add]").click()
        expect(page.locator("#status")).to_contain_text("Colour rule applied")
        assert page.evaluate("Object.keys(state.styles)") == (["2"] if literal else ["1"])


def test_absent_coverage_clears_prior_report_and_disables_export(server):
    make_case(server, "No coverage", "Name\nOne\n")
    with browser_page(server[0], "No coverage") as page:
        page.evaluate("""showCoverage({report:{counts:{warning:1},
          created:'2026-11-01T00:00:00Z',expected_profile:'synthetic',
          findings:[{stage:'Old synthetic report',severity:'warning',label:'Old label',
          reason:'Old text',impact:'Old impact',action:'Review'}]}})""")
        page.evaluate("openCoverage()")
        expect(page.locator("#coverage-note")).to_contain_text("No check kept yet")
        # Filtering must never bring the old in-memory presentation back.
        page.locator("#coverage-search").fill("Old synthetic", force=True)
        assert "Old label" not in page.locator("#coverage-rows").inner_text()
        expect(page.locator("#coverage-export-json")).to_be_disabled()


def test_two_workbook_previews_keep_independent_sheet_choices(server, tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    case = make_case(server, "Independent workbook sheets")
    paths = []
    for name, sheets in (
        ("first.xlsx", ["Overview A", "Details A"]),
        ("second.xlsx", ["Overview B", "Details B"]),
    ):
        workbook = openpyxl.Workbook()
        workbook.active.title = sheets[0]
        workbook.active.append(["Label"])
        workbook.active.append([sheets[0]])
        chosen = workbook.create_sheet(sheets[1])
        chosen.append(["Label"])
        chosen.append([sheets[1]])
        dest = tmp_path / name
        workbook.save(dest)
        paths.append(str(dest))
    with browser_page(server[0], "Independent workbook sheets", wait_rows=False) as page:
        pick_import_source(page, "import-file")
        page.set_input_files("#preview-input", paths)
        expect(page.locator(".preview-card")).to_have_count(2, timeout=15000)
        first = page.locator(".preview-sheet-row").filter(has_text="first.xlsx")
        second = page.locator(".preview-sheet-row").filter(has_text="second.xlsx")
        # Each workbook has an independently named selector and its own preview.
        expect(page.locator(".preview-sheet-row")).to_have_count(2, timeout=3000)
        first.locator("select").select_option("Details A")
        expect(
            page.locator(".preview-card").filter(has_text="first.xlsx").locator(".preview-sample")
        ).to_contain_text("Details A")
        second.locator("select").select_option("Details B")
        expect(
            page.locator(".preview-card").filter(has_text="second.xlsx").locator(".preview-sample")
        ).to_contain_text("Details B")
        page.click("#preview-import")
        expect(page.locator("#status")).to_contain_text("2 file(s) imported", timeout=60000)
        detail = httpx.get(f"{server[0]}/api/cases/{case}").raise_for_status().json()
        assert sorted(item["label"] for item in detail["analyses"]) == [
            "first.xlsx — Details A",
            "second.xlsx — Details B",
        ]
