"""New 0.18.1 report studio paths with changed settings and reviewed delivery."""

import httpx
from _browser import browser_page, dismiss_feedback
from conftest import make_case
from playwright.sync_api import expect


def _studio(page):
    page.click('[data-menu="case"]')
    page.locator('[data-for="case"] [data-act="report-drafts"]').click()
    expect(page.locator("#draft-studio-title")).to_be_visible()


def test_back_and_cancel_replace_language_and_detector_scope_without_creating_drafts(server):
    """An abandoned French review must never become the next English draft."""
    name = "0181 bilingual review cancellation"
    case = make_case(server, name, "Host,Message\nLAB,One\nLAB,Two\nLAB,Three\n")
    base = f"{server[0]}/api/cases/{case}"
    for row, verdict, description in (
        (1, "confirmed", "Verified bilingual review"),
        (2, "open", "Unresolved bilingual lead"),
        (3, "false_positive", "Rejected bilingual lead"),
    ):
        httpx.post(
            base + "/tracking/events",
            json={"analysis": 0, "row": row, "verdict": verdict, "description": description},
        ).raise_for_status()

    with browser_page(server[0], name, width=1600, height=1000) as page:
        _studio(page)
        page.click("#draft-new")
        page.fill("#draft-create-title", "French review to discard")
        page.select_option("#draft-create-language", "fr")
        page.check("#draft-create-findings")
        page.click("#draft-create-next")
        preview = page.frame_locator("#draft-create-preview")
        expect(preview.locator("html")).to_have_attribute("lang", "fr")
        expect(preview.locator("body")).to_contain_text("Verified bilingual review")
        expect(preview.locator("body")).not_to_contain_text("Unresolved bilingual lead")
        expect(page.locator("#draft-create-scope")).to_contain_text("Detector rule groups: 0")
        expect(page.locator("#draft-create-scope")).to_contain_text("False positives: 1")
        page.click("#draft-create-back")
        page.fill("#draft-create-title", "English review to discard")
        page.select_option("#draft-create-language", "en")
        page.uncheck("#draft-create-findings")
        page.click("#draft-create-next")
        expect(preview.locator("html")).to_have_attribute("lang", "en")
        expect(preview.locator("body")).to_contain_text("English review to discard")
        expect(preview.locator("body")).not_to_contain_text("French review to discard")
        expect(page.locator("#draft-create-scope")).not_to_contain_text("Detector rule groups")
        page.click("#draft-create-close")
        expect(page.locator("#draft-create-modal")).not_to_be_visible()
        assert httpx.get(base + "/report-drafts").raise_for_status().json() == {"drafts": []}

        page.click("#draft-new")
        expect(page.locator("#draft-create-title")).to_have_value("")
        expect(page.locator("#draft-create-language")).to_have_value("en")
        expect(page.locator("#draft-create-findings")).not_to_be_checked()
        page.fill("#draft-create-title", "Final English handoff")
        page.click("#draft-create-next")
        expect(preview.locator("html")).to_have_attribute("lang", "en")
        page.click("#draft-create-submit")
        expect(
            page.frame_locator("#draft-editor").locator("body[contenteditable=true]")
        ).to_be_visible()
        drafts = httpx.get(base + "/report-drafts").raise_for_status().json()["drafts"]
        assert len(drafts) == 1
        assert (drafts[0]["title"], drafts[0]["language"]) == ("Final English handoff", "en")
        saved = httpx.get(base + "/report-drafts/" + drafts[0]["id"]).raise_for_status().json()
        assert saved["scope"]["confirmed"] == 1
        assert saved["scope"]["false_positive_excluded"] == 1
        assert saved["scope"]["open_excluded"] == 1
        assert saved["scope"]["detector_summary_included"] is False
        assert "French review to discard" not in saved["body"]


def test_changed_masks_require_new_review_and_export_only_the_saved_edited_text(server):
    """Keeping a previous acknowledgement after adding a mask would permit unreviewed delivery."""
    name = "0181 changed privacy review"
    case = make_case(server, name, "Host,Message\nPRIVATE-HOST,Source record\n")
    base = f"{server[0]}/api/cases/{case}/report-drafts"
    draft = httpx.post(base, json={"title": "PRIVATE-HOST handoff"}).raise_for_status().json()
    path = base + "/" + draft["id"]
    httpx.put(
        path,
        json={
            "revision": 1,
            "title": "PRIVATE-HOST handoff",
            "body": "<h2>Assessment</h2><p>PRIVATE-HOST belongs to CASE-ZETA.</p>",
        },
    ).raise_for_status()

    with browser_page(server[0], name, width=1600, height=1000) as page:
        _studio(page)
        page.get_by_role("button", name="PRIVATE-HOST handoff", exact=True).click()
        page.uncheck("#draft-autosave")
        editor = page.frame_locator("#draft-editor").locator("body[contenteditable=true]")
        editor.get_by_text("PRIVATE-HOST belongs to CASE-ZETA.", exact=True).click()
        page.keyboard.press("End")
        page.keyboard.type(" The second analyst approved the handoff.")
        page.get_by_role("button", name="3 Review", exact=True).click()
        preview = page.frame_locator("#draft-preview-frame").locator("body")
        expect(preview).to_contain_text("The second analyst approved the handoff.")
        page.fill("#draft-redactions", "PRIVATE-HOST => Workstation A")
        page.click("#draft-export-preview")
        expect(preview).to_contain_text("Workstation A belongs to CASE-ZETA.")
        expect(preview).not_to_contain_text("PRIVATE-HOST")
        acknowledge = page.locator("#draft-review-confirm")
        acknowledge.check()
        page.fill("#draft-redactions", "PRIVATE-HOST => Workstation A\nCASE-ZETA => Case A")
        expect(acknowledge).not_to_be_checked()
        expect(acknowledge).to_be_disabled()
        page.get_by_role("button", name="Export HTML", exact=True).click()
        expect(preview).to_contain_text("Workstation A belongs to Case A.")
        expect(preview).not_to_contain_text("CASE-ZETA")
        expect(page.locator("#draft-export-result a")).to_have_count(0)
        page.get_by_role("button", name="Export HTML", exact=True).click()
        expect(page.locator("#draft-export-result")).to_contain_text("Confirm that you reviewed")
        expect(page.locator("#draft-export-result a")).to_have_count(0)
        acknowledge.check()
        page.get_by_role("button", name="Export HTML", exact=True).click()
        link = page.locator('#draft-export-result a[href$=".html"]')
        expect(link).to_be_visible()
        delivered = httpx.get(server[0] + link.get_attribute("href")).raise_for_status().text
        assert "Workstation A belongs to Case A." in delivered
        assert "The second analyst approved the handoff." in delivered
        assert "PRIVATE-HOST" not in delivered and "CASE-ZETA" not in delivered
        saved = httpx.get(path).raise_for_status().json()
        assert saved["revision"] == 3
        assert saved["title"] == "PRIVATE-HOST handoff"
        assert "PRIVATE-HOST belongs to CASE-ZETA." in saved["body"]
        assert "The second analyst approved the handoff." in saved["body"]


def test_two_tabs_copy_all_sections_of_conflicted_edits_without_overwriting_the_saved_report(
    server,
):
    """Copying only the focused section would lose the rest of the analyst's recovery text."""
    name = "0181 two report editors"
    case = make_case(server, name, "Host,Message\nLAB,Source record\n")
    base = f"{server[0]}/api/cases/{case}/report-drafts"
    draft = httpx.post(base, json={"title": "Shared section handoff"}).raise_for_status().json()
    path = base + "/" + draft["id"]
    httpx.put(
        path,
        json={
            "revision": 1,
            "title": "Shared section handoff",
            "body": "<h2>Assessment</h2><p>Initial assessment.</p>"
            "<h2>Evidence</h2><p>Original evidence reference.</p>"
            "<h2>Delivery</h2><p>Keep this delivery instruction.</p>",
        },
    ).raise_for_status()

    with browser_page(server[0], name, width=1600, height=1000) as first:
        first.context.grant_permissions(["clipboard-read", "clipboard-write"])
        _studio(first)
        first.get_by_role("button", name="Shared section handoff", exact=True).click()
        first.uncheck("#draft-autosave")
        second_context = first.context.browser.new_context(viewport={"width": 1600, "height": 1000})
        second_context.grant_permissions(["clipboard-read", "clipboard-write"])
        second = second_context.new_page()
        second.on("pageerror", lambda error: first.errors.append(str(error)))
        second.goto(server[0] + "/")
        second.wait_for_selector("#menubar")
        dismiss_feedback(second)
        second.get_by_role("tab", name="Cases", exact=True).click()
        second.locator("#cases-body tr").filter(has_text=name).dblclick()
        expect(second.locator("#casecombo-label")).to_have_text(name)
        _studio(second)
        second.get_by_role("button", name="Shared section handoff", exact=True).click()
        second.uncheck("#draft-autosave")

        first.locator("#draft-outline").get_by_role("button", name="Assessment", exact=True).click()
        first_editor = first.frame_locator("#draft-editor")
        first_editor.get_by_text("Initial assessment.", exact=True).click()
        first.keyboard.press("End")
        first.keyboard.type(" Approved in the first tab.")
        first.click("#draft-save")
        expect(first.locator("#draft-status")).to_contain_text("Revision 3")

        second.locator("#draft-outline").get_by_role("button", name="Evidence", exact=True).click()
        second_editor = second.frame_locator("#draft-editor")
        second_editor.get_by_text("Original evidence reference.", exact=True).click()
        second.keyboard.press("End")
        second.keyboard.type(" Local source note from the second tab.")
        expect(
            second_editor.get_by_text("Keep this delivery instruction.", exact=True)
        ).to_be_hidden()
        second.click("#draft-save")
        expect(second.locator("#draft-copy")).to_be_visible()
        expect(second_editor.locator("body")).to_contain_text(
            "Local source note from the second tab."
        )
        second.click("#draft-copy")
        expect(second.locator("#draft-status")).to_contain_text("Your edits were copied")
        clipboard = second.evaluate("navigator.clipboard.readText()")
        assert "Initial assessment." in clipboard
        assert "Local source note from the second tab." in clipboard
        assert "Keep this delivery instruction." in clipboard
        assert "Approved in the first tab." not in clipboard
        saved = httpx.get(path).raise_for_status().json()
        assert saved["revision"] == 3
        assert "Approved in the first tab." in saved["body"]
        assert "Local source note from the second tab." not in saved["body"]
        second.click("#draft-close")
        expect(second.locator("#report-drafts-modal")).to_be_visible()
        second.once("dialog", lambda dialog: dialog.dismiss())
        second.click("#draft-reload")
        expect(second_editor.locator("body")).to_contain_text(
            "Local source note from the second tab."
        )
        second.once("dialog", lambda dialog: dialog.accept())
        second.click("#draft-reload")
        expect(second_editor.locator("body")).to_contain_text("Approved in the first tab.")
        expect(second_editor.locator("body")).not_to_contain_text(
            "Local source note from the second tab."
        )
        expect(second.locator("#draft-copy")).not_to_be_visible()
        second_context.close()
