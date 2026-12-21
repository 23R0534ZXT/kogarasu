"""The offline browser stays on loopback while creating and investigating a case."""

import os
from pathlib import Path

import pytest
from _audit import command, pick_import_source
from _browser import dismiss_feedback, serving

playwright_api = pytest.importorskip("playwright.sync_api")
DEMO = Path(__file__).resolve().parents[2] / "examples" / "demo.csv"


def test_offline_ui_without_external_browser_requests(monkeypatch, tmp_path):
    monkeypatch.setenv("FIREBLADE_OFFLINE", "1")
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "on")
    with serving(tmp_path / "cases") as base, playwright_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(
                executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None,
            )
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"no Chromium available: {exc}")
        try:
            context = browser.new_context(viewport={"width": 1400, "height": 850})
            external = []

            def route_request(route):
                if route.request.url.startswith(base + "/"):
                    route.continue_()
                else:
                    external.append(route.request.url)
                    route.abort()

            context.route("**/*", route_request)
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "/")
            dismiss_feedback(page)
            playwright_api.expect(page.locator("#version")).to_contain_text("Offline")
            assert page.locator("#update-bar").is_hidden()
            page.click('.tabs .tab:text-is("Cases")')
            page.locator("#cases-view").get_by_role("button", name="New case…").click()
            page.fill("#case-name", "Offline test")
            page.click("#case-confirm")
            playwright_api.expect(page.locator("#casecombo-label")).to_have_text("Offline test")
            pick_import_source(page, "import-file")
            page.set_input_files("#preview-input", str(DEMO))
            playwright_api.expect(page.locator("#preview-import")).to_be_enabled()
            page.click("#preview-import")
            playwright_api.expect(page.locator("#pageinfo")).to_contain_text("/ 80", timeout=30000)
            page.fill("#search", "Interactive logon")
            page.press("#search", "Enter")
            playwright_api.expect(page.locator("#pageinfo")).to_contain_text("/ 20")
            command(page, "help-hayabusa-source")
            assert len(context.pages) == 1
            assert external == []
            assert errors == []
        finally:
            browser.close()
