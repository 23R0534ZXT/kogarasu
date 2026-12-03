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
        page.click("#draft-create-next")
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


def test_sections_edit_legacy_tables_and_export_every_section_with_evidence(server):
    """Focusing a section must never replace a report with just its visible text."""
    from playwright.sync_api import expect

    base = server[0]
    name = "Section review"
    case = make_case(server, name, "Host,Record\nLAB,One\n")
    drafts = f"{base}/api/cases/{case}/report-drafts"
    start = httpx.post(drafts, json={"title": "Field report"}).raise_for_status().json()
    path = drafts + "/" + start["id"]
    last_row = "<tr><td>logs.csv · row 800</td></tr>"
    body = (
        '<h2 data-section-en="assessment">Assessment</h2><p>First assessment</p>'
        "<h2>Evidence</h2><table><thead><tr><th>Evidence source</th></tr></thead><tbody>"
        + "".join(f"<tr><td>logs.csv · row {i}</td></tr>" for i in range(1, 800))
        + last_row
        + "</tbody></table><h2>Handoff</h2><p>Final note</p>"
    )
    httpx.put(
        path, json={"revision": start["revision"], "title": start["title"], "body": body}
    ).raise_for_status()
    with browser_page(base, name) as page:
        page.get_by_role("tab", name="Actions & tracking").click()
        entry = page.locator("#sub-actions").get_by_role("button", name="Client report drafts")
        expect(entry).to_be_visible(timeout=2500)
        entry.click()
        page.get_by_role("button", name="Field report", exact=True).click()
        page.uncheck("#draft-autosave")
        outline = page.locator("#draft-outline")
        editor = page.frame_locator("#draft-editor")
        outline.get_by_role("button", name="Assessment", exact=True).click()
        expect(editor.get_by_text("Final note", exact=True)).to_be_hidden()
        editor.get_by_text("First assessment", exact=True).click()
        page.keyboard.press("End")
        page.keyboard.type(" revised")
        outline.get_by_role("button", name="Evidence", exact=True).click()
        cell = editor.get_by_role("cell", name="logs.csv · row 800", exact=True)
        cell.click()
        page.get_by_role("button", name="Add row", exact=True).click()
        expect(editor.locator("tbody tr")).to_have_count(801)
        page.keyboard.type("Evidence log · row 801")
        expect(editor.get_by_role("cell", name="Evidence log · row 801", exact=True)).to_be_visible(
            timeout=2000
        )
        outline.get_by_role("button", name="Handoff", exact=True).click()
        editor.get_by_text("Final note", exact=True).click()
        page.keyboard.press("End")
        page.keyboard.type(" edited")
        page.fill("#draft-title", " ")
        page.click("#draft-save")
        expect(page.locator("#draft-title")).to_have_attribute("aria-invalid", "true")
        assert httpx.get(path).json()["revision"] == start["revision"] + 1
        page.fill("#draft-title", "Final review")
        page.click("#draft-preview")
        preview = page.frame_locator("#draft-preview-frame")
        for text in ("First assessment revised", "Evidence log · row 801", "Final note edited"):
            expect(preview.get_by_text(text, exact=True)).to_be_visible()
        page.get_by_role("button", name="Export HTML").click()
        link = page.locator('#draft-export-result a[href$=".html"]')
        link.wait_for()
        markup = httpx.get(base + link.get_attribute("href")).raise_for_status().text
        assert 'data-section-en="assessment"' in markup
        assert last_row in markup and "Evidence log · row 801" in markup
        assert "First assessment revised" in markup and "Final note edited" in markup


def test_new_report_section_supports_table_entry_and_reopens_from_the_case(server):
    from playwright.sync_api import expect

    base = server[0]
    name = "Author a client report"
    make_case(server, name, "Host,Record\nLAB,One\n")
    with browser_page(base, name) as page:
        page.click('[data-menu="case"]')
        page.locator('[data-for="case"] [data-act="report-drafts"]').click()
        page.click("#draft-new")
        page.fill("#draft-create-title", "Client handoff")
        page.click("#draft-create-next")
        page.click("#draft-create-submit")
        page.uncheck("#draft-autosave")
        page.get_by_role("button", name="Add section…").click()
        page.locator("#ask-input").fill("Follow-up evidence")
        page.locator("#ask-input").press("Enter")
        editor = page.frame_locator("#draft-editor")
        page.keyboard.type("Verification notes")
        page.keyboard.press("Enter")
        page.click("#draft-insert-table")
        page.fill("#draft-table-rows", "2")
        page.fill("#draft-table-columns", "2")
        page.get_by_role("button", name="Insert table", exact=True).click()
        page.keyboard.type("Reference")
        expect(editor.get_by_role("columnheader", name="Reference", exact=True)).to_be_visible(
            timeout=2000
        )
        page.keyboard.press("Tab")
        page.keyboard.type("Result")
        page.keyboard.press("Tab")
        page.keyboard.type("journal export · row 12")
        page.get_by_role("button", name="Add column", exact=True).click()
        page.keyboard.type("Confirmed")
        expect(editor.get_by_role("cell", name="Confirmed", exact=True)).to_be_visible()
        page.click("#draft-close")
        page.click('[data-menu="case"]')
        page.locator('[data-for="case"] [data-act="report-drafts"]').click()
        page.get_by_role("button", name="Client handoff", exact=True).click()
        page.get_by_role("searchbox", name="Find a report section").fill("follow-up")
        outline = page.locator("#draft-outline")
        expect(outline.get_by_role("button")).to_have_count(1)
        outline.get_by_role("button", name="Follow-up evidence").click()
        expect(editor.get_by_text("Verification notes", exact=True)).to_be_visible()
        expect(editor.get_by_role("columnheader", name="Result", exact=True)).to_be_visible()
        expect(
            editor.get_by_role("cell", name="journal export · row 12", exact=True)
        ).to_be_visible()
        expect(editor.get_by_role("cell", name="Confirmed", exact=True)).to_be_visible()
        page.set_viewport_size({"width": 390, "height": 740})
        expect(page.locator("#draft-editor")).to_be_visible()
        assert page.locator("#draft-editor").bounding_box()["width"] > 330
        page.get_by_role("button", name="Drafts and sections", exact=True).click()
        page.get_by_role("button", name="Full document", exact=True).click()
        expect(editor.get_by_text("Executive summary", exact=True).last).to_be_visible()
