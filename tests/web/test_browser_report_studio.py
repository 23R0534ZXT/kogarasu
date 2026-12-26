"""Report preparation, review and editable Writer handoff through the Host UI."""

import io
import shutil
import zipfile

import httpx
import pytest
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def open_studio(page):
    page.click('[data-menu="case"]')
    page.locator('[data-for="case"] [data-act="report-drafts"]').click(timeout=3000)


def create_reviewed_draft(page, title):
    page.click("#draft-new")
    page.fill("#draft-create-title", title)
    page.fill("#draft-create-analyst", "Demo analyst")
    page.get_by_role("button", name="Review case data").click()
    preview = page.locator("#draft-create-review")
    expect(preview).to_be_visible()
    expect(preview.get_by_text("Analyses", exact=True)).to_be_visible()
    expect(page.frame_locator("#draft-create-preview").locator("body")).to_contain_text(title)
    page.click("#draft-create-submit")
    expect(
        page.frame_locator("#draft-editor").locator("body[contenteditable=true]")
    ).to_be_visible()


def test_prepare_review_edit_and_export_steps_use_the_case_snapshot(server):
    title = "Writer report studio"
    name = "Report studio exercise"
    case = make_case(server, name, "Host,Record\nLAB,One\n")
    with browser_page(server[0], name, width=1600, height=1000) as page:
        open_studio(page)
        page.keyboard.press("Tab")
        expect(page.locator("#draft-close")).to_be_focused()
        page.keyboard.press("Shift+Tab")
        expect(
            page.get_by_role("dialog", name="Client report studio").locator(":focus")
        ).to_have_count(1)
        create_reviewed_draft(page, title)
        expect(page.locator("#draft-studio-title")).to_have_text("Client report studio")
        expect(page.locator("#draft-review-metrics")).to_contain_text("1")
        expect(
            page.locator("#draft-list").get_by_role("button", name=title, exact=True)
        ).to_be_visible()
        page.get_by_role("button", name="3 Review", exact=True).click()
        expect(page.frame_locator("#draft-preview-frame").locator("body")).to_contain_text(title)
        preview_box = page.locator(".draft-delivery-preview").bounding_box()
        options_box = page.locator(".draft-delivery-options").bounding_box()
        assert options_box["x"] >= preview_box["x"] + preview_box["width"]
        page.get_by_role("button", name="Export HTML").click()
        link = page.locator('#draft-export-result a[href$=".html"]')
        expect(link).to_be_visible()
        assert title in httpx.get(server[0] + link.get_attribute("href")).raise_for_status().text
        assert (
            len(page.request.get(f"{server[0]}/api/cases/{case}/report-drafts").json()["drafts"])
            == 1
        )


@pytest.mark.skipif(
    not (shutil.which("soffice") or shutil.which("libreoffice")), reason="Writer unavailable"
)
def test_writer_handoff_creates_a_separate_reviewed_copy(server):
    name = "Writer roundtrip"
    case = make_case(server, name, "Host,Record\nLAB,One\n")
    with browser_page(server[0], name, width=1600, height=1000) as page:
        open_studio(page)
        create_reviewed_draft(page, "Writer source")
        page.get_by_role("button", name="4 Deliver", exact=True).click()
        page.get_by_role("button", name="Export ODT", exact=True).click()
        link = page.locator('#draft-export-result a[href$=".odt"]')
        expect(link).to_be_visible(timeout=60000)
        original = httpx.get(server[0] + link.get_attribute("href")).raise_for_status().content
        with zipfile.ZipFile(io.BytesIO(original)) as source:
            assert source.read("mimetype") == b"application/vnd.oasis.opendocument.text"
            edited = io.BytesIO()
            with zipfile.ZipFile(edited, "w") as target:
                for member in source.infolist():
                    data = source.read(member)
                    if member.filename == "content.xml":
                        data = data.replace(b"Writer source", b"Writer revised")
                    target.writestr(member, data)
        page.click("#draft-export-close")
        page.get_by_role("button", name="Import revised ODT", exact=True).click()
        page.get_by_label("OpenDocument").set_input_files(
            {
                "name": "writer-revised.odt",
                "mimeType": "application/vnd.oasis.opendocument.text",
                "buffer": edited.getvalue(),
            }
        )
        page.get_by_label("New draft title").fill("Writer revised copy")
        page.get_by_role("button", name="Import as new draft", exact=True).click()
        expect(
            page.locator("#draft-list").get_by_role(
                "button", name="Writer revised copy", exact=True
            )
        ).to_be_visible(timeout=40000)
        expect(page.frame_locator("#draft-editor").locator("body")).to_contain_text(
            "Writer revised"
        )
        drafts = page.request.get(f"{server[0]}/api/cases/{case}/report-drafts").json()["drafts"]
        assert {draft["title"] for draft in drafts} == {"Writer source", "Writer revised copy"}


def test_review_explains_which_case_records_leave_the_investigation(server):
    name = "Curated client report exercise"
    case = make_case(server, name, "Host,Record\nLAB,Reviewed\nLAB,Open\nLAB,Benign\n")
    base = f"{server[0]}/api/cases/{case}"
    for row, verdict, description in (
        (1, "confirmed", "Verified workstation observation"),
        (2, "open", "Internal unresolved lead"),
        (3, "false_positive", "Excluded false positive"),
    ):
        httpx.post(
            base + "/tracking/events",
            json={"analysis": 0, "row": row, "verdict": verdict, "description": description},
        ).raise_for_status()
    with browser_page(server[0], name, width=1600, height=1000) as page:
        open_studio(page)
        page.click("#draft-new")
        expect(page.locator("#draft-create-findings")).not_to_be_checked()
        page.get_by_role("button", name="Review case data").click()
        scope = page.locator("#draft-create-scope")
        expect(scope).to_contain_text("Cited observations: 1")
        expect(scope).to_contain_text("Unresolved / unsourced: 1")
        expect(scope).to_contain_text("False positives: 1")
        preview = page.frame_locator("#draft-create-preview").locator("body")
        expect(preview).to_contain_text("Verified workstation observation")
        expect(preview).not_to_contain_text("Internal unresolved lead")
        expect(preview).not_to_contain_text("Excluded false positive")
        page.click("#draft-create-submit")
        expect(page.locator("#draft-review-metrics")).to_contain_text("Cited observations")
        page.get_by_role("button", name="3 Review", exact=True).click()
        acknowledge = page.locator("#draft-review-confirm")
        expect(acknowledge).to_be_enabled()
        expect(acknowledge).not_to_be_checked()
        acknowledge.check()
        expect(acknowledge).to_be_checked()
        page.fill("#draft-redactions", "LAB")
        expect(acknowledge).to_be_disabled()
        expect(acknowledge).not_to_be_checked()


def test_report_studio_at_narrow_viewport_keeps_actions_reachable(server):
    name = "Compact report studio"
    make_case(server, name, "Host,Record\nLAB,One\n")
    with browser_page(server[0], name, width=390, height=844) as page:
        open_studio(page)
        create_reviewed_draft(page, "Compact handoff")
        expect(page.locator("#draft-review-toggle")).to_be_visible()
        page.click("#draft-review-toggle")
        expect(page.get_by_role("button", name="Export editable copy", exact=True)).to_be_visible()
        page.get_by_role("button", name="4 Deliver", exact=True).click()
        expect(page.frame_locator("#draft-preview-frame").locator("body")).to_contain_text(
            "Compact handoff"
        )
        page.get_by_role("button", name="Export HTML", exact=True).click()
        expect(page.locator('#draft-export-result a[href$=".html"]')).to_be_visible()
        page.click("#draft-export-close")
        expect(page.locator("#draft-studio-title")).to_be_visible()


def test_editor_reorders_complete_sections_without_losing_hidden_content(server):
    name = "Report outline exercise"
    case = make_case(server, name, "Host,Record\nLAB,One\n")
    base = f"{server[0]}/api/cases/{case}/report-drafts"
    draft = httpx.post(base, json={"title": "Structured report"}).raise_for_status().json()
    path = base + "/" + draft["id"]
    httpx.put(
        path,
        json={
            "revision": draft["revision"],
            "title": draft["title"],
            "body": "<h2>First</h2><p>First body</p><h2>Second</h2><p>Second body</p>"
            "<h3>Nested</h3><p>Nested body</p><h2>Third</h2><p>Third body</p>",
        },
    ).raise_for_status()
    with browser_page(server[0], name, width=1600, height=1000) as page:
        open_studio(page)
        page.get_by_role("button", name="Structured report", exact=True).click()
        page.uncheck("#draft-autosave")
        outline = page.locator("#draft-outline")
        outline.get_by_role("button", name="Second", exact=True).click()
        page.click("#draft-section-up")
        expect(outline.locator("button")).to_have_text(["Second", "Nested", "First", "Third"])
        editor = page.frame_locator("#draft-editor")
        expect(editor.get_by_text("Nested body", exact=True)).to_be_visible()
        expect(editor.get_by_text("First body", exact=True)).to_be_hidden()
        page.click("#draft-section-down")
        expect(outline.locator("button")).to_have_text(["First", "Second", "Nested", "Third"])
        page.click("#draft-section-down")
        expect(outline.locator("button")).to_have_text(["First", "Third", "Second", "Nested"])
        editor.get_by_text("Nested body", exact=True).click()
        page.keyboard.press("End")
        page.click("#draft-page-break")
        expect(editor.locator(".page-break")).to_have_count(1)
        page.click("#draft-save")
        expect(page.locator("#draft-status")).to_contain_text("Saved")
        markup = httpx.get(path).raise_for_status().json()["body"]
        assert markup.index("First body") < markup.index("Third body") < markup.index("Second body")
        assert markup.index("Second body") < markup.index("Nested body")
        assert 'class="page-break"' in markup
