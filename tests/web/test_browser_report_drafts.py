"""Editing in the Host saves an exportable case-local client report draft."""

import httpx
from _browser import browser_page
from conftest import make_case


def test_draft_keeps_rich_edits_after_reopening_and_exports_them(server):
    base = server[0]
    name = "Editorial exercise"
    make_case(server, name, "Host,Record\nLAB,One\n")
    with browser_page(base, name) as page:
        page.click('[data-menu="case"]')
        page.locator('[data-for="case"] [data-act="report-drafts"]').click(timeout=3000)
        page.click("#draft-new")
        page.fill("#draft-create-title", "Exercise report")
        page.click("#draft-create-submit")
        page.uncheck("#draft-autosave")
        editor = page.frame_locator("#draft-editor").locator("body[contenteditable]")
        editor.wait_for()
        editor.press("Control+End")
        editor.press("Enter")
        editor.press("Control+b")
        page.keyboard.type("Reviewed synthetic finding")
        editor.press("Shift+Home")
        page.select_option("#draft-font-size", "6")
        page.click("#draft-save")
        page.locator("#draft-status").get_by_text("Saved", exact=False).wait_for()
        page.click("#draft-close")

        page.click('[data-menu="case"]')
        page.locator('[data-for="case"] [data-act="report-drafts"]').click()
        page.locator("#draft-list").get_by_role("button", name="Exercise report").click()
        retained = editor.get_by_text("Reviewed synthetic finding", exact=True)
        retained.wait_for()
        assert retained.evaluate("node => getComputedStyle(node).fontSize") == "32px"
        page.click("#draft-open-export")
        page.get_by_role("button", name="Export HTML").click()
        link = page.locator('#draft-export-result a[href$=".html"]')
        link.wait_for()
        html = httpx.get(base + link.get_attribute("href")).raise_for_status().text
        assert "Reviewed synthetic finding" in html
        assert "font-weight: bold" in html or "<strong>Reviewed synthetic finding</strong>" in html
        assert "font-size: 24pt" in html


def test_autosave_and_revision_conflict_keep_unsaved_text_in_the_editor(server):
    base = server[0]
    name = "Editorial revision exercise"
    case = make_case(server, name, "Host,Record\nLAB,One\n")
    drafts = f"{base}/api/cases/{case}/report-drafts"
    start = httpx.post(drafts, json={"title": "Shared draft"}).raise_for_status().json()
    draft = drafts + "/" + start["id"]
    with browser_page(base, name) as page:
        page.click('[data-menu="case"]')
        page.locator('[data-for="case"] [data-act="report-drafts"]').click()
        page.locator("#draft-list").get_by_role("button", name="Shared draft").click()
        editor = page.frame_locator("#draft-editor").locator("body[contenteditable=true]")
        editor.press("Control+End")
        editor.press("Enter")
        with page.expect_response(
            lambda response: response.url == draft and response.request.method == "PUT"
        ):
            page.keyboard.type("Autosave kept this text")
        saved = httpx.get(draft).raise_for_status().json()
        assert "Autosave kept this text" in saved["body"]

        page.uncheck("#draft-autosave")
        editor.press("Control+End")
        editor.press("Enter")
        page.keyboard.type("Unsaved local text")
        httpx.put(
            draft,
            json={
                "revision": saved["revision"],
                "title": saved["title"],
                "body": saved["body"] + "<p>Text saved in another session</p>",
            },
        ).raise_for_status()
        page.click("#draft-save")
        page.locator("#draft-reload").wait_for()
        editor.get_by_text("Unsaved local text").wait_for()
        page.once("dialog", lambda dialog: dialog.accept())
        page.click("#draft-reload")
        editor.get_by_text("Text saved in another session").wait_for()
        assert editor.get_by_text("Unsaved local text").count() == 0
