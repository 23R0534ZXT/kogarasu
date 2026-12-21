"""Direct feedback, language, startup and uncertain-delivery browser contracts."""

import os
import re

import pytest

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


def open_page(browser, server):
    context = browser.new_context(viewport={"width": 1100, "height": 800})
    context.route("https://github.com/**", lambda route: route.abort())
    page = context.new_page()
    page.goto(server[0] + "/")
    return context, page


def acknowledge(page):
    page.locator('#feedback-intro [data-act="feedback-close"]').click()
    expect(page.locator("#version")).to_contain_text("Host")


def available(page, *, offline=False):
    page.route(
        "**/api/feedback/status",
        lambda route: route.fulfill(
            json={"available": not offline, "configured": True, "offline": offline}
        ),
    )


def test_startup_feedback_invitation_is_in_english(feedback_browser, server):
    _context, page = open_page(feedback_browser, server)
    welcome = page.locator("#feedback-intro")
    expect(welcome).to_be_visible()
    expect(welcome).to_contain_text("Kogarasu is still young")
    expect(welcome).to_contain_text("report a bug")
    expect(welcome).to_contain_text("suggest an improvement")
    expect(welcome).to_contain_text("new releases")
    expect(welcome.locator('[data-act="feedback-close"]')).to_have_text("Got it")
    assert welcome.get_attribute("lang") == "en"


def test_feedback_opens_an_in_app_form_without_a_new_tab(feedback_browser, server):
    context, page = open_page(feedback_browser, server)
    available(page)
    acknowledge(page)
    page.locator("#feedback-button").click()
    dialog = page.get_by_role("dialog", name="Send feedback", exact=True)
    expect(dialog).to_be_visible(timeout=2500)
    expect(dialog.get_by_label("Your message", exact=True)).to_be_focused()
    expect(dialog.get_by_role("button", name="Send", exact=True)).to_be_disabled()
    assert len(context.pages) == 1


def open_form(browser, server, *, offline=False):
    context, page = open_page(browser, server)
    available(page, offline=offline)
    acknowledge(page)
    page.locator("#feedback-button").click()
    expect(page.locator("#feedback-modal")).to_be_visible()
    return context, page


def test_sending_transmits_only_the_visible_fields_and_confirms_receipt(feedback_browser, server):
    context, page = open_form(feedback_browser, server)
    sent = []

    def receive(route):
        sent.append(route.request.post_data_json)
        route.fulfill(status=201, json={"id": "b" * 32, "received": True})

    page.route("**/api/feedback", receive)
    page.locator("#feedback-kind").select_option("suggestion")
    page.get_by_label("Your message", exact=True).fill("Un retour de test 🐦")
    page.get_by_label("Reply email (optional)", exact=True).fill("reader@example.test")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator("#feedback-result")).to_contain_text("Your feedback was received")
    expect(page.get_by_label("Your message", exact=True)).to_have_value("")
    assert len(sent) == 1 and len(context.pages) == 1
    assert set(sent[0]) == {"kind", "message", "contact", "submission_id"}
    assert sent[0]["message"] == "Un retour de test 🐦"
    assert sent[0]["kind"] == "suggestion"
    assert sent[0]["contact"] == "reader@example.test"
    assert re.fullmatch(r"[0-9a-f]{32}", sent[0]["submission_id"])


def test_failure_retains_the_draft_and_explicit_retry_reuses_its_id(feedback_browser, server):
    _context, page = open_form(feedback_browser, server)
    sent = []

    def receive(route):
        sent.append(route.request.post_data_json)
        if len(sent) == 1:
            route.fulfill(
                status=503, json={"detail": "Delivery is not confirmed. Your text is kept."}
            )
        else:
            route.fulfill(status=200, json={"id": "b" * 32, "received": True})

    page.route("**/api/feedback", receive)
    page.get_by_label("Your message", exact=True).fill("Please keep this draft")
    send = page.get_by_role("button", name="Send", exact=True)
    send.click()
    expect(page.locator("#feedback-result")).to_contain_text("not confirmed")
    expect(page.get_by_label("Your message", exact=True)).to_have_value("Please keep this draft")
    expect(send).to_be_enabled()
    assert len(sent) == 1
    send.click()
    expect(page.locator("#feedback-result")).to_contain_text("was received")
    assert len(sent) == 2
    assert sent[0] == sent[1]


def test_editing_after_a_failed_delivery_starts_a_new_submission(feedback_browser, server):
    _context, page = open_form(feedback_browser, server)
    sent = []

    def receive(route):
        sent.append(route.request.post_data_json)
        route.fulfill(status=503, json={"detail": "Delivery is not confirmed. Your text is kept."})

    page.route("**/api/feedback", receive)
    field = page.get_by_label("Your message", exact=True)
    field.fill("First draft")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator("#feedback-result")).to_contain_text("not confirmed")
    field.fill("A revised draft")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator("#feedback-result")).to_contain_text("not confirmed")
    assert len(sent) == 2
    assert sent[0]["submission_id"] != sent[1]["submission_id"]
    assert sent[1]["message"] == "A revised draft"


def test_sending_freezes_fields_and_prevents_duplicate_clicks(feedback_browser, server):
    _context, page = open_form(feedback_browser, server)
    pending = []
    page.route("**/api/feedback", lambda route: pending.append(route))
    page.get_by_label("Your message", exact=True).fill("One message only")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.get_by_role("button", name="Sending…", exact=True)).to_be_disabled()
    expect(page.get_by_label("Your message", exact=True)).to_be_disabled()
    page.locator("#feedback-send").evaluate("button => button.click()")
    assert len(pending) == 1
    pending[0].fulfill(status=201, json={"id": "b" * 32, "received": True})
    expect(page.locator("#feedback-result")).to_contain_text("was received")
    expect(page.get_by_label("Your message", exact=True)).to_be_enabled()


def test_late_receipt_does_not_clear_a_replaced_draft(feedback_browser, server):
    _context, page = open_form(feedback_browser, server)
    pending = []
    page.route("**/api/feedback", lambda route: pending.append(route))
    field = page.get_by_label("Your message", exact=True)
    field.fill("Submitted snapshot")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(field).to_be_disabled()
    field.evaluate("field => { field.value = 'Replacement draft'; }")
    assert len(pending) == 1
    pending[0].fulfill(status=201, json={"id": "b" * 32, "received": True})
    expect(page.locator("#feedback-result")).to_contain_text("Your edits have been kept")
    expect(field).to_have_value("Replacement draft")


def test_offline_form_keeps_text_without_posting(feedback_browser, server):
    _context, page = open_form(feedback_browser, server, offline=True)
    sent = []
    page.on(
        "request",
        lambda request: sent.append(request)
        if request.method == "POST" and request.url.endswith("/api/feedback")
        else None,
    )
    page.get_by_label("Your message", exact=True).fill("Offline draft to copy later")
    expect(page.locator("#feedback-result")).to_contain_text("Offline mode")
    expect(page.get_by_role("button", name="Send", exact=True)).to_be_disabled()
    page.get_by_role("button", name="Close", exact=True).click()
    page.locator("#feedback-button").click()
    expect(page.get_by_label("Your message", exact=True)).to_have_value(
        "Offline draft to copy later"
    )
    assert not sent


def test_welcome_feedback_survives_startup_and_keyboard_dismissal(feedback_browser, server):
    context = feedback_browser.new_context(viewport={"width": 1100, "height": 800})
    pending_health = []
    context.route("**/health", lambda route: pending_health.append(route))
    page = context.new_page()
    available(page)
    page.goto(server[0] + "/")
    with page.expect_request("**/health"):
        page.locator('#feedback-intro [data-act="feedback-open"]').click()
    dialog = page.get_by_role("dialog", name="Send feedback", exact=True)
    expect(dialog).to_be_visible()
    page.get_by_label("Your message", exact=True).fill("Typed before startup finished")
    assert len(pending_health) == 1
    pending_health[0].fulfill(json={"status": "ok", "version": "0.18.1", "offline": False})
    expect(page.locator("#version")).to_contain_text("Host")
    expect(dialog).to_be_visible()
    expect(page.get_by_label("Your message", exact=True)).to_have_value(
        "Typed before startup finished"
    )

    for key in ("Tab", "Shift+Tab"):
        page.keyboard.press(key)
        assert dialog.evaluate("dialog => dialog.contains(document.activeElement)")
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    page.locator("#feedback-button").click()
    expect(page.get_by_label("Your message", exact=True)).to_have_value(
        "Typed before startup finished"
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", [390, 760])
def test_feedback_form_and_errors_fit_both_palettes(feedback_browser, server, theme, width):
    _context, page = open_form(feedback_browser, server)
    page.set_viewport_size({"width": width, "height": 700})
    page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
    page.route(
        "**/api/feedback",
        lambda route: route.fulfill(
            status=503, json={"detail": "Delivery is not confirmed. Your text is kept."}
        ),
    )
    page.get_by_label("Your message", exact=True).fill("A visible feedback error")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator("#feedback-result")).to_contain_text("not confirmed")
    box = page.get_by_role("dialog", name="Send feedback", exact=True).bounding_box()
    assert box and 0 <= box["x"] and box["x"] + box["width"] <= width
    assert 0 <= box["y"] and box["y"] + box["height"] <= 700
    colors = page.locator("#feedback-result").evaluate(
        "node => ({text: getComputedStyle(node).color, background: getComputedStyle(document.documentElement).getPropertyValue('--window').trim()})"
    )

    def lightness(color):
        if color.startswith("#"):
            values = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        else:
            values = [int(value) / 255 for value in re.findall(r"\d+", color)[:3]]
        linear = [
            value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
            for value in values
        ]
        return sum(a * b for a, b in zip(linear, [0.2126, 0.7152, 0.0722], strict=True))

    a, b = sorted([lightness(colors["text"]), lightness(colors["background"])])
    assert (b + 0.05) / (a + 0.05) >= 4.5
    if folder := os.environ.get("FIREBLADE_SCREENSHOTS"):
        from pathlib import Path

        path = Path(folder)
        path.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(path / f"feedback-form-{theme}-{width}.png"))
