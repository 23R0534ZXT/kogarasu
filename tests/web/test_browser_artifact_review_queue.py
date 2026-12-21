"""The analyst's review queue and its links to original records."""

import re

from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def _panel(page):
    page.click("#checklist-toggle")
    panel = page.locator("#artifact-checklist")
    # Opening refreshes the cards; wait before focusing a button it can replace.
    status = panel.locator("#checklist-load-status")
    expect(status).not_to_contain_text("Reading case reviews")
    expect(status).not_to_contain_text("Close and reopen to retry.")
    return panel


def test_prioritized_review_queue_saves_and_resumes_with_combined_filters(server):
    name = "Check artifact follow-ups"
    case = make_case(server, name, "Item\nOne\n")
    base = f"{server[0]}/api/cases/{case}"
    with browser_page(server[0], name) as page:
        # The overlay includes the actual case families in addition to guide
        # checks; families that implement a guide check share that check's id.
        checklist = page.request.get(base + "/checklist").json()
        total = len({item["id"] for item in checklist["checklist"] + checklist["families"]})
        assert total > len(checklist["checklist"]), "the imported CSV adds a case family"
        panel = _panel(page)
        review = page.locator("#artifact-review-modal")
        for label, status, note, flagged in (
            ("Prefetch", "unavailable", "Acquisition omits this folder", False),
            ("Amcache", "in_progress", "Correlate inventory with signed acquisition #19", True),
            ("Windows event logs", "reviewed", "Read Security log", False),
        ):
            panel.get_by_role("button", name=label, exact=True).click()
            review.get_by_label("Review status").select_option(status)
            review.get_by_label("Evidence or notes").fill(note)
            review.get_by_label("Flag for follow-up").set_checked(flagged, timeout=2500)
            review.get_by_role("button", name="Save review", exact=True).click()
            expect(review).to_be_hidden()
        expect(panel.locator("summary")).to_contain_text(f"1 of {total} reviewed")
        states = panel.get_by_role("group", name="Review status filters")
        expect(states.get_by_role("button", name=re.compile("Unavailable"))).to_contain_text("1")
        panel.get_by_label("Platform", exact=True).select_option("Windows")
        panel.get_by_label("Follow-up only").check()
        results = panel.locator("#artifact-checks")
        expect(results.locator("[data-check]")).to_have_count(1)
        search = panel.get_by_role("searchbox", name="Search artifact reviews")
        search.fill("SIGNED ACQUISITION")
        expect(results.get_by_role("button", name="Amcache", exact=True)).to_be_visible()
        states.get_by_role("button", name=re.compile("Reviewed")).click()
        expect(results.locator("[data-check]")).to_have_count(0)
        expect(panel.locator("#case-artifact-families [data-check]")).to_have_count(0)
        expect(panel.get_by_role("button", name="Next review")).to_be_disabled()
        panel.get_by_role("button", name="Reset review filters").click()
        expect(results.locator("[data-check]").first).to_have_text("Amcache")
        panel.get_by_role("button", name="Next review").press("Enter")
        expect(review.get_by_role("heading")).to_contain_text("Amcache")
        expect(review.get_by_label("Flag for follow-up")).to_be_checked()
        review.get_by_label("Review status").select_option("reviewed")
        review.get_by_label("Flag for follow-up").uncheck()
        review.get_by_role("button", name="Save and next").click()
        # After the flagged review is complete, the actual imported artifact
        # family takes precedence over the generic acquisition guide.
        expect(review.get_by_role("heading")).to_contain_text("Exports CSV")
        review.get_by_role("button", name="Cancel").click()
        expect(panel.locator("summary")).to_contain_text(f"2 of {total} reviewed")
        case_data = page.request.get(base + "/workspace").json()
        saved = next(item for item in case_data["checklist"] if item["id"] == "amcache")
        assert not saved["follow_up"] and saved["status"] == "reviewed"
        assert saved["note"] == "Correlate inventory with signed acquisition #19"


def test_artifact_links_filter_areas_and_open_a_matching_source_on_narrow_screen(server):
    name = "Related artifact source rows"
    case = make_case(
        server,
        name,
        "EventID,Channel,Image\n3,Unrelated,decoy.exe\n"
        "1,Microsoft-Windows-Sysmon/Operational,example.exe\n",
    )
    with browser_page(server[0], name, width=390, height=800) as page:
        baseline = page.request.get(f"{server[0]}/api/cases/{case}/workspace").json()["checklist"]
        panel = _panel(page)
        area = panel.get_by_role("region", name="Evidence by investigation area")
        panel.get_by_role("button", name="Evidence areas for Prefetch").press("Enter", timeout=2500)
        expect(area.get_by_label("Areas related to")).to_have_value("prefetch")
        expect(area.get_by_role("button", name="Execution", exact=True)).to_be_focused()
        expect(area.get_by_role("button", name="Impact", exact=True)).to_have_count(0)
        area.get_by_role("searchbox", name="Find an investigation area").fill("no matching area")
        expect(area).to_contain_text("No investigation areas match")
        area.get_by_role("button", name="Reset area filters").click()
        expect(area.get_by_role("button", name="Impact", exact=True)).to_be_visible()
        area.get_by_role("searchbox", name="Find an investigation area").fill("execution")
        area.get_by_role("button", name="Execution", exact=True).press("Enter")
        dialog = page.get_by_role("dialog", name="Execution evidence")
        dialog.get_by_role("button", name="Open source row").click()
        selected = page.locator("#body tr.sel")
        expect(selected).to_have_attribute("data-row", "2")
        expect(selected).to_contain_text("example.exe")
        checks = page.request.get(f"{server[0]}/api/cases/{case}/workspace").json()["checklist"]
        assert checks == baseline
        page.click("#checklist-toggle")
        assert panel.evaluate("e => e.scrollWidth <= e.clientWidth + 1")


def test_save_and_next_advances_past_earlier_open_follow_ups(server):
    name = "Continue through flagged artifacts"
    case = make_case(server, name, "Item\nOne\n")
    with browser_page(server[0], name) as page:
        for key in ("prefetch", "amcache", "shimcache"):
            result = page.request.patch(
                f"{server[0]}/api/cases/{case}/checklist/{key}", data={"follow_up": True}
            )
            assert result.ok
        panel = _panel(page)
        panel.get_by_label("Follow-up only").check()
        panel.get_by_role("button", name="Next review").click()
        review = page.locator("#artifact-review-modal")
        for label in ("Prefetch", "Amcache"):
            expect(review.get_by_role("heading")).to_contain_text(label)
            review.get_by_role("button", name="Save and next").click()
        expect(review.get_by_role("heading")).to_contain_text(
            "Shimcache and registry", timeout=2500
        )


def test_investigation_area_filters_loaded_findings_and_opens_exact_candidate(server):
    name = "Review matching case records"
    make_case(
        server,
        name,
        "EventID,Channel,Image,RuleTitle,Level,MitreTactics,RuleID\n"
        "1,Microsoft-Windows-Sysmon/Operational,first.exe,,,,\n"
        "1,Microsoft-Windows-Sysmon/Operational,second.exe,,,,\n"
        "7045,Security,,Example detection,high,Exec,test-rule\n",
    )
    with browser_page(server[0], name) as page:
        panel = _panel(page)
        panel.get_by_role("button", name="Execution", exact=True).click()
        dialog = page.get_by_role("dialog", name="Execution evidence")
        expect(dialog.get_by_role("status")).to_contain_text("1 finding · 2 candidate records")
        kind = dialog.get_by_label("Record type", exact=True)
        kind.select_option("findings", timeout=2500)
        expect(dialog.get_by_role("article")).to_have_count(1)
        expect(dialog.get_by_role("article")).to_contain_text("Example detection")
        kind.select_option("candidates")
        search = dialog.get_by_role("searchbox", name="Search loaded records")
        search.fill("missing from this page")
        expect(dialog.get_by_role("status")).to_contain_text("0 of 3 loaded records match")
        expect(dialog.get_by_role("article")).to_have_count(0)
        search.fill("SECOND.EXE")
        expect(dialog.get_by_role("article")).to_have_count(1)
        expect(dialog.get_by_role("article")).to_contain_text("line 2")
        dialog.get_by_role("button", name="Open source row").click()
        expect(page.locator("#body tr.sel")).to_have_attribute("data-row", "2")
        expect(page.locator("#body tr.sel")).to_contain_text("second.exe")


def test_checklist_is_a_global_overlay_and_does_not_change_workspace(server):
    name = "Pinned review across workspaces"
    make_case(server, name, "Item\nOne\n")
    with browser_page(server[0], name) as page:
        trigger = page.get_by_role("button", name=re.compile("^Investigation checklist"))
        expect(trigger).to_be_visible()
        expect(page.locator("#tab-analyses")).to_have_attribute("aria-selected", "true")
        trigger.click()
        panel = page.locator("#artifact-checklist")
        expect(panel).to_be_visible()
        assert panel.evaluate("e => !e.closest('#actions-view')")
        expect(panel.get_by_role("button", name="Evidence integrity", exact=True)).to_be_visible()
        expect(page.locator("#tab-analyses")).to_have_attribute("aria-selected", "true")
        page.click("#tab-imports")
        expect(panel).to_be_hidden()
        expect(trigger).to_be_visible()
        expect(page.locator("#tab-imports")).to_have_attribute("aria-selected", "true")
        trigger.click()
        expect(panel).to_be_visible()
        panel.get_by_role("button", name="Evidence integrity", exact=True).click()
        review = page.locator("#artifact-review-modal")
        review.get_by_label("Review status").select_option("reviewed")
        review.get_by_role("button", name="Save review", exact=True).click()
        expect(trigger).to_contain_text("1/")
        expect(page.locator("#tab-imports")).to_have_attribute("aria-selected", "true")
        trigger.click()
        expect(panel).to_be_hidden()
        expect(trigger).to_have_attribute("aria-expanded", "false")
