"""Feedback is reachable before opening evidence, without sending case contents."""

import os
import re
from pathlib import Path

import pytest
from conftest import make_case

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect, sync_playwright  # noqa: E402


@pytest.fixture
def feedback_browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None
        )
        try:
            yield browser
        finally:
            browser.close()


def open_start(browser, server, *, width=1400):
    context = browser.new_context(viewport={"width": width, "height": 850})
    page = context.new_page()
    page.goto(server[0] + "/")
    return context, page


def acknowledge(page):
    welcome = page.get_by_role("dialog", name="Kogarasu a besoin de vous")
    expect(welcome).to_be_visible()
    welcome.get_by_role("button", name="J'ai compris", exact=True).click()
    expect(welcome).not_to_be_visible()
    expect(page.locator("#version")).to_contain_text("Host")


def capture(page, name):
    if folder := os.environ.get("FIREBLADE_SCREENSHOTS"):
        target = Path(folder)
        target.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(target / (name + ".png")))


def test_startup_invitation_supports_keyboard_and_unblocks_the_workspace(feedback_browser, server):
    _context, page = open_start(feedback_browser, server)
    welcome = page.get_by_role("dialog", name="Kogarasu a besoin de vous")
    expect(welcome).to_be_visible(timeout=2000)
    expect(welcome).to_contain_text("Kogarasu est encore jeune")
    expect(welcome).to_contain_text("signaler un bug")
    expect(welcome).to_contain_text("proposer une amélioration")
    expect(welcome).to_contain_text("nouvelles versions")
    box = welcome.bounding_box()
    assert box and box["width"] <= 510, box
    expect(welcome.get_by_role("button", name="J'ai compris", exact=True)).to_be_focused()
    capture(page, "feedback-welcome")
    for key in ["Tab", "Tab", "Shift+Tab", "Shift+Tab"]:
        page.keyboard.press(key)
        assert welcome.evaluate("dialog => dialog.contains(document.activeElement)")
    page.keyboard.press("Escape")
    expect(welcome).not_to_be_visible()
    expect(page.locator("#feedback-button")).to_be_focused()
    expect(page.locator("#version")).to_contain_text("Host")
    expect(page.locator("#feedback-button")).to_be_enabled()
    page.get_by_role("button", name="Case", exact=True).click()
    expect(page.locator('[data-for="case"]')).to_be_visible()


def test_dismissal_survives_reload_but_a_new_session_is_invited(feedback_browser, server):
    _context, page = open_start(feedback_browser, server)
    acknowledge(page)
    page.reload()
    expect(page.locator("#version")).to_contain_text("Host")
    expect(page.get_by_role("dialog", name="Kogarasu a besoin de vous")).not_to_be_visible()
    _fresh_context, fresh_page = open_start(feedback_browser, server)
    expect(fresh_page.get_by_role("dialog", name="Kogarasu a besoin de vous")).to_be_visible()


def test_dismissal_is_shared_with_a_new_tool_tab_in_the_same_browser_session(
    feedback_browser, server
):
    context, page = open_start(feedback_browser, server)
    acknowledge(page)
    child = context.new_page()
    child.goto(server[0] + "/")
    expect(child.get_by_role("dialog", name="Kogarasu a besoin de vous")).not_to_be_visible()
    expect(child.locator("#version")).to_contain_text("Host")


@pytest.mark.parametrize("cookies_available", [True, False])
def test_blocked_session_storage_does_not_block_startup(
    feedback_browser, server, cookies_available
):
    context = feedback_browser.new_context()
    context.add_init_script(
        "Object.defineProperty(window, 'sessionStorage', {get() {"
        "throw new DOMException('Storage blocked', 'SecurityError'); }});"
    )
    if not cookies_available:
        context.add_init_script(
            "Object.defineProperty(Document.prototype, 'cookie', {get() {"
            "throw new DOMException('Cookies blocked', 'SecurityError'); }, set() {"
            "throw new DOMException('Cookies blocked', 'SecurityError'); }});"
        )
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server[0] + "/")
    acknowledge(page)
    expect(page.locator("#feedback-button")).to_be_enabled()
    assert not errors


@pytest.mark.parametrize("width", [1400, 760, 700, 640, 390])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_feedback_stays_beside_checklist_visible_and_legible(
    feedback_browser, server, width, theme
):
    _context, page = open_start(feedback_browser, server, width=width)
    welcome = page.get_by_role("dialog", name="Kogarasu a besoin de vous")
    expect(welcome).to_be_visible()
    box = welcome.bounding_box()
    assert box and box["width"] <= min(width - 16, 510), box
    acknowledge(page)
    page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
    page.locator("#checklist-badge").evaluate("badge => { badge.textContent = '12/40'; }")
    feedback = page.get_by_role("button", name="Feedback", exact=True)
    expect(feedback).to_be_visible()
    button = feedback.bounding_box()
    checklist = page.locator("#checklist-toggle").bounding_box()
    assert button and checklist
    assert button["x"] >= checklist["x"] + checklist["width"] - 1
    assert abs(button["y"] + button["height"] / 2 - checklist["y"] - checklist["height"] / 2) <= 3
    assert 0 <= button["x"] and button["x"] + button["width"] <= width
    assert button["y"] < 95 and button["height"] >= 24
    style = feedback.evaluate(
        "button => {const css = getComputedStyle(button); return {"
        "background: css.backgroundColor, text: css.color, weight: css.fontWeight,"
        "radius: css.borderTopLeftRadius, relief: css.boxShadow};}"
    )
    assert int(style["weight"]) >= 700
    assert float(style["radius"].removesuffix("px")) <= 3
    assert style["relief"] != "none"

    def luminance(rgb):
        values = [int(n) / 255 for n in re.findall(r"\d+", rgb)[:3]]
        values = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in values]
        return sum(a * b for a, b in zip(values, [0.2126, 0.7152, 0.0722], strict=True))

    lighter, darker = sorted(
        [luminance(style["background"]), luminance(style["text"])], reverse=True
    )
    assert (lighter + 0.05) / (darker + 0.05) >= 7
    capture(page, f"feedback-{theme}-{width}")


def test_backdrop_click_cannot_move_keyboard_focus_out_of_the_invitation(feedback_browser, server):
    _context, page = open_start(feedback_browser, server)
    welcome = page.get_by_role("dialog", name="Kogarasu a besoin de vous")
    expect(welcome).to_be_visible()
    page.mouse.click(10, 10)
    page.keyboard.press("Shift+Tab")
    assert welcome.evaluate("dialog => dialog.contains(document.activeElement)")
    page.mouse.click(10, 10)
    page.keyboard.press("Tab")
    assert welcome.evaluate("dialog => dialog.contains(document.activeElement)")


def test_french_invitation_declares_its_language_to_assistive_technology(feedback_browser, server):
    _context, page = open_start(feedback_browser, server)
    welcome = page.get_by_role("dialog", name="Kogarasu a besoin de vous")
    expect(welcome).to_be_visible()
    assert welcome.evaluate("dialog => dialog.closest('[lang]').lang") == "fr"


def test_feedback_in_the_invitation_also_resumes_startup(feedback_browser, server):
    context, page = open_start(feedback_browser, server)
    context.route(
        "https://github.com/**",
        lambda route: route.fulfill(status=200, content_type="text/html", body="Feedback"),
    )
    welcome = page.get_by_role("dialog", name="Kogarasu a besoin de vous")
    with page.expect_popup() as opened:
        welcome.get_by_role("button", name="Feedback", exact=True).click()
    popup = opened.value
    popup.wait_for_load_state()
    assert popup.url == "https://github.com/23R0534ZXT/kogarasu/issues/new"
    expect(welcome).not_to_be_visible()
    expect(page.locator("#version")).to_contain_text("Host")


def test_feedback_opens_github_without_case_data_or_an_opener(feedback_browser, server):
    name = "Private investigation feedback must not transmit"
    make_case(server, name, "Secret,Path\nPrivate value,C:/evidence/secret.csv\n")
    context, page = open_start(feedback_browser, server)
    acknowledge(page)
    page.locator("#tab-cases").click()
    page.get_by_role("row").filter(has_text=name).locator("td").first.dblclick()
    expect(page.locator("#casecombo-label")).to_contain_text(name)
    requests = []

    def receive(route):
        requests.append({"url": route.request.url, "headers": route.request.headers})
        route.fulfill(status=200, content_type="text/html", body="<title>Feedback</title>")

    context.route("https://github.com/**", receive)
    with page.expect_popup() as opened:
        page.get_by_role("button", name="Feedback", exact=True).click()
    popup = opened.value
    popup.wait_for_load_state()
    assert popup.url == "https://github.com/23R0534ZXT/kogarasu/issues/new"
    assert popup.evaluate("window.opener === null")
    assert len(requests) == 1
    assert requests[0]["url"] == popup.url
    assert "referer" not in requests[0]["headers"]
    expect(page.locator("#casecombo-label")).to_contain_text(name)
