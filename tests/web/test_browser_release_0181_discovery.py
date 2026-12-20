"""Reach the newer workspaces through Help from an open investigation."""

import pytest
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


@pytest.mark.parametrize(
    "feature,workspace,tab",
    [
        ("Recover deleted files", "Files & recovery", "recovery"),
        ("Run memory analysis", "Memory", "memory"),
        ("Memory symbols", "Memory", "memory"),
        ("YARA library", "Memory", "memory"),
    ],
)
def test_help_reaches_the_workspace_that_owns_newer_features(server, feature, workspace, tab):
    name = "Discovery " + feature
    make_case(server, name, "Code,Message\n001,Discovery exercise\n")
    with browser_page(server[0], name) as page:
        page.get_by_role("button", name="Help", exact=True).click()
        query = page.get_by_role("searchbox", name="Search all features")
        query.fill(feature)
        query.press("Enter")
        directory = page.get_by_role("dialog", name="Feature directory")
        card = directory.get_by_role("article").filter(
            has=page.get_by_role("heading", name=feature, exact=True)
        )
        expect(card).to_have_count(1)
        card.get_by_role("button", name="Open " + workspace, exact=True).click(timeout=1500)
        expect(directory).not_to_be_visible()
        expect(page.locator("#tab-" + tab)).to_have_attribute("aria-selected", "true")
        expect(page.locator("#tab-" + tab)).to_be_focused()
