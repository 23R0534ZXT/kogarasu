"""Exercise both feature directories with the same keyboard and search vocabulary."""

import os
import subprocess
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from _browser import dismiss_feedback

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect, sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def browser():
    with sync_playwright() as context:
        try:
            chromium = context.chromium.launch(
                executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None
            )
        except Exception as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        yield chromium
        chromium.close()


def search(directory, query, term):
    box = directory.get_by_role("searchbox", name="Search features")
    box.fill(query)
    expect(directory.get_by_role("heading", name=term, exact=False).first).to_be_visible(
        timeout=5000
    )


def test_help_search_works_before_a_case_is_open_and_returns_keyboard_focus(browser, server):
    page = browser.new_page()
    page.goto(server[0])
    dismiss_feedback(page)
    page.get_by_role("button", name="Help", exact=True).click()
    start = page.get_by_role("searchbox", name="Search all features")
    expect(start).to_be_visible(timeout=2000)
    start.fill("signet")
    start.press("Enter")
    dialog = page.get_by_role("dialog", name="Feature directory")
    expect(dialog.get_by_role("searchbox", name="Search features")).to_be_focused()
    expect(dialog.get_by_role("heading", name="Case bookmarks", exact=True)).to_be_visible()
    search(dialog, "raccourci", "Keyboard shortcuts")
    dialog.get_by_role("combobox", name="Group by").select_option("purpose")
    search(dialog, "BitLocker", "BitLocker recovery key")
    search(dialog, "empreinte", "SHA-256")
    dialog.get_by_role("searchbox").fill("not-a-real-capability-xyz")
    expect(dialog.get_by_text("No matching features", exact=False)).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("button", name="Help", exact=True)).to_be_focused()


def test_public_directory_at_project_prefix_filters_and_reflows(browser, tmp_path):
    public = tmp_path / "kogarasu"
    built = subprocess.run(
        [sys.executable, "-m", "scripts.presentation.site", str(public)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert built.returncode == 0, built.stderr
    handler = partial(SimpleHTTPRequestHandler, directory=tmp_path)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as site:
        thread = Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(f"http://127.0.0.1:{site.server_port}/kogarasu/")
            film = page.get_by_role("region", name="From logon to evidence")
            expect(film.get_by_role("link", name="Watch the film")).to_have_attribute(
                "href", "demo/"
            )
            with page.expect_download() as downloaded:
                film.get_by_role("link", name="Download demo.csv").click()
            assert downloaded.value.suggested_filename == "demo.csv"
            assert downloaded.value.path().read_bytes() == (ROOT / "examples/demo.csv").read_bytes()
            gallery = page.get_by_role("group", name="Workspace screenshots")
            full_size = page.get_by_role("link", name="Open full-size workspace screenshot")
            caption_link = page.get_by_role("link", name="Full size", exact=True)
            for name, filename in (
                ("Timeline", "timeline.webp"),
                ("Process lineage", "lineage.webp"),
                ("Analyses", "analyses.webp"),
                ("My graphs", "my-graphs-network.webp"),
                ("Report studio", "report-studio.webp"),
            ):
                choice = gallery.get_by_role("button", name=name, exact=True)
                choice.click()
                expect(choice).to_have_attribute("aria-pressed", "true")
                image = full_size.get_by_role("img")
                assert image.evaluate(
                    "async image => { await image.decode(); return image.naturalWidth > 0; }"
                )
                expect(full_size).to_have_attribute("href", f"site-assets/{filename}")
                expect(caption_link).to_have_attribute("href", f"site-assets/{filename}")
                assert full_size.get_attribute("href") == image.get_attribute("src")
            page.get_by_role("link", name="Explore features").click()
            assert page.url.endswith("/kogarasu/#features")
            directory = page.get_by_role("region", name="Feature directory")
            expect(directory.get_by_role("searchbox")).to_be_focused()
            search(directory, "signet", "Case bookmarks")
            directory.get_by_label("Group by").select_option("purpose")
            search(directory, "empreinte", "SHA-256")
            search(directory, "drag to hide", "Hide and restore grid columns")
            search(directory, "OpenDocument", "Client report drafts")
            page.set_viewport_size({"width": 390, "height": 844})
            mobile_view = gallery.get_by_role("button", name="Report studio", exact=True)
            mobile_view.click()
            expect(full_size).to_have_attribute("href", "site-assets/report-studio.webp")
            search(directory, "masquer une colonne", "Hide and restore grid columns")
            search(directory, "éditeur de rapport", "Client report drafts")
            search(directory, "raccourci", "Keyboard shortcuts")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            images = page.locator("main img")
            assert images.count() and images.first.evaluate(
                "(image) => image.complete && image.naturalWidth > 0"
            )
        finally:
            site.shutdown()
            thread.join()


def test_keyboard_help_navigates_to_the_search_box_and_an_available_command(browser, server):
    page = browser.new_page()
    page.goto(server[0])
    dismiss_feedback(page)
    help_button = page.get_by_role("button", name="Help", exact=True)
    help_button.focus()
    help_button.press("Enter")
    quick = page.get_by_role("searchbox", name="Search all features")
    expect(quick).to_be_focused(timeout=1800)
    quick.fill("raccourci")
    quick.press("Enter")
    directory = page.get_by_role("dialog", name="Feature directory")
    directory.get_by_role("button", name="Open Keyboard shortcuts").click()
    shortcuts = page.get_by_role("dialog", name="Keyboard shortcuts")
    expect(shortcuts).to_be_visible()
    expect(shortcuts.locator(":focus")).to_have_count(1)
    page.keyboard.press("Escape")
    help_button.click()
    quick.fill("signet")
    quick.press("Enter")
    card = directory.get_by_role("article").filter(
        has=page.get_by_role("heading", name="Case bookmarks", exact=True)
    )
    card.get_by_role("button", name="Open case library").click()
    expect(page.get_by_role("tab", name="Cases", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )


def test_help_opens_case_information_for_the_selected_case_then_the_open_case(browser, server):
    from conftest import make_case

    identifier = make_case(server, "Directory review")
    page = browser.new_page()
    page.goto(server[0])
    dismiss_feedback(page)
    page.get_by_role("tab", name="Cases", exact=True).click()
    row = page.locator(f'tr[data-case="{identifier}"]')
    row.click()
    for opened in (False, True):
        if opened:
            row.dblclick()
            expect(page.locator("#casecombo-label")).to_have_text("Directory review")
        page.get_by_role("button", name="Help", exact=True).click()
        quick = page.get_by_role("searchbox", name="Search all features")
        quick.fill("informations du dossier")
        quick.press("Enter")
        help_dialog = page.get_by_role("dialog", name="Feature directory")
        action = help_dialog.get_by_role("button", name="Open Case information", exact=True)
        expect(action).to_be_visible(timeout=2000)
        with page.expect_response(f"{server[0]}/api/cases/{identifier}/information") as response:
            action.click()
        assert response.value.ok
        panel = page.locator("#case-information-modal")
        expect(panel.get_by_label("Analyst")).to_be_focused()
        panel.get_by_role("button", name="Close", exact=True).click()
