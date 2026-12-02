"""Edit archive content descriptions from the case library."""

import hashlib
import io
import zipfile

import httpx
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def test_archive_receipt_in_case_library(server):
    identifier = make_case(server, "Case information review")
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("events.csv", "Host,Details\nworkstation,Training\n")
    blob = payload.getvalue()
    httpx.post(
        f"{server[0]}/api/cases/{identifier}/upload",
        files={"file": ("sample.zip", blob)},
        timeout=30,
    ).raise_for_status()
    with browser_page(server[0], "Case information review") as page:
        page.click("#tab-cases")
        page.locator(f'#cases-body [data-case="{identifier}"]').click()
        entry = page.locator('#cases-view [data-act="case-information"]')
        entry.click()
        panel = page.get_by_role("dialog", name="Case information — Case information review")
        expect(panel.get_by_text(hashlib.sha256(blob).hexdigest())).to_be_visible()
        expect(panel.get_by_text("sample.zip")).to_be_visible()
        panel.get_by_label("Analyst").fill("Alex")
        panel.get_by_label("Archive contents").fill("Sample records reviewed by Alex.")
        panel.get_by_role("button", name="Save case information").click()
        expect(panel.get_by_role("status")).to_have_text("Case information saved.")
        panel.get_by_role("button", name="Close").click()
        entry.click()
        expect(panel.get_by_label("Analyst")).to_have_value("Alex")
        expect(panel.get_by_label("Archive contents")).to_have_value(
            "Sample records reviewed by Alex."
        )
