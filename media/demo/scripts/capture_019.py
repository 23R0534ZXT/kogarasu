"""Record the reproducible demo.csv investigation on a new loopback Host."""

import os
import tempfile

from capture_walkthrough import DEMO, REPO, button, choose_file, menu, temporary_host
from playwright.sync_api import expect, sync_playwright

OUT = DEMO / "out" / "019"
NOTE = "Check the shift roster for alice."
FINDING = "WS-LAB-01 recorded an interactive logon for alice at 09:00:00 on 29 October 2026."


def record(page):
    def shot(name):
        page.mouse.move(1, 1)
        page.screenshot(path=OUT / f"{name}.png", animations="disabled", caret="hide")
        print(name, flush=True)

    page.locator('#feedback-intro [data-act="feedback-close"]').click()
    menu(page, "case", "new-case")
    page.fill("#case-name", "WS-LAB-01")
    page.fill("#case-description", "Who signed in at 09:00?")
    page.select_option("#case-environment", "windows")
    shot("case")
    page.click("#case-confirm")
    expect(page.locator("#casecombo-label")).to_have_text("WS-LAB-01")
    choose_file(page, REPO / "examples" / "demo.csv")
    shot("preview")
    page.click("#preview-import")
    expect(page.locator("#pageinfo")).to_contain_text("/ 80", timeout=30000)
    page.locator("#search").focus()
    expect(page.locator("#import-directory-window")).to_be_hidden()
    shot("grid")
    page.fill("#search", "Interactive logon")
    page.press("#search", "Enter")
    expect(page.locator("#pageinfo")).to_contain_text("/ 20")
    row = page.locator("#body tr[data-row]").first
    row.get_by_text("alice", exact=True).click()
    expect(row).to_contain_text("4624")
    if not page.locator("#details").is_visible():
        page.click("#details-toggle")
    expect(page.locator("#details")).to_contain_text("alice")
    shot("search")
    note = row.get_by_role("button", name="Edit row note")
    note.click()
    page.get_by_role("textbox", name="Bookmark note", exact=True).fill(NOTE)
    shot("note")
    button(page, "Save note").click()
    expect(note).to_have_text(NOTE)
    button(page, "Bookmarks").click()
    marked = (
        page.get_by_role("dialog", name="Case bookmarks").get_by_role("row").filter(has_text=NOTE)
    )
    expect(marked).to_be_visible()
    shot("bookmark")
    marked.get_by_role("button", name="Open in analysis").click()
    expect(page.locator("#body tr.sel").first).to_contain_text("alice")
    page.locator("#body tr.sel").first.get_by_text("alice", exact=True).click(button="right")
    page.locator('#row-menu [data-act="track-row"]').click()
    page.fill("#track-description", FINDING)
    page.select_option("#track-verdict", "confirmed")
    shot("confirm")
    page.locator('#tracking-form button[type="submit"]').click()
    page.locator("#tracking-modal.show").wait_for(state="hidden")
    page.click("#tab-timeline")
    page.click("#timeline-build")
    expect(page.locator("#timeline-rows tr[data-tl-row]").first).to_be_visible(timeout=30000)
    page.wait_for_function("!timelineState.loading")
    page.locator("#import-progress-modal").wait_for(state="hidden")
    shot("timeline")
    page.click("#tab-actions")
    page.click('[data-sub="actions"]')
    page.locator("#sub-actions").get_by_role("button", name="Client report drafts").click()
    page.click("#draft-new")
    page.fill("#draft-create-title", "WS-LAB-01 | Sign-in review")
    page.click("#draft-create-next")
    page.click("#draft-create-submit")
    editor = page.frame_locator("#draft-editor").locator("body[contenteditable]")
    editor.wait_for()
    expect(editor).to_contain_text(FINDING)
    editor.get_by_text(FINDING, exact=False).last.scroll_into_view_if_needed()
    shot("draft")
    page.click("#draft-open-export")
    page.check("#draft-review-confirm")
    button(page, "Export HTML").click()
    link = page.locator('#draft-export-result a[href$=".html"]')
    expect(link).to_be_visible()
    exported = page.request.get(link.get_attribute("href"))
    assert exported.ok and FINDING in exported.text()
    shot("export")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory() as root,
        temporary_host(root) as host,
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch(executable_path=os.environ.get("FIREBLADE_CHROMIUM"))
        page = browser.new_page(
            viewport={"width": 1440, "height": 810}, device_scale_factor=1.5, base_url=host
        )
        page.set_default_timeout(20000)
        page.goto(host)
        try:
            record(page)
        except Exception:
            page.screenshot(path=OUT / "error.png")
            raise
        finally:
            browser.close()
