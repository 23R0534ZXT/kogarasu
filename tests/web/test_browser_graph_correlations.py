"""Explore relationships in the Host and follow their exact source evidence."""

import json

import httpx
import pytest
from _audit import command
from conftest import make_case

EVENTS = """Timestamp,Host,Account,SourceIP,DestinationIP,Message
2026-10-12T10:00:00Z,WK-01,alice,192.0.2.10,198.51.100.10,Connection record
2026-10-12T10:04:00Z,WK-01,alice,,,Process record
2026-10-12T10:20:00Z,WK-01,alice,,,Later activity
2026-10-12T10:02:00Z,WK-02,bob,192.0.2.50,,Unrelated host
2026-10-12T10:03:00Z,WK-03,charlie,,,False positive observation
"""


@pytest.fixture
def correlation_page(server, request):
    from _browser import browser_page

    base, _, _ = server
    title = f"Correlation graph {request.node.name[:40]}"
    identifier = make_case(server, title, EVENTS)
    for row in range(1, 6):
        response = httpx.post(
            f"{base}/api/cases/{identifier}/analyses/0/row-mark",
            json={
                "row": row,
                "code": "FP" if row == 5 else "H",
                "label": "False positive" if row == 5 else "High",
            },
        )
        response.raise_for_status()
    with browser_page(base, title) as page:
        command(page, "show-graph", menu="findings")
        page.locator("#graph-scope").select_option("correlations", timeout=2500)
        yield page


def test_correlations_focus_a_host_and_reveal_exact_evidence(correlation_page):
    from playwright.sync_api import expect

    page = correlation_page
    index = page.get_by_role("region", name="Entities")
    index.get_by_role("searchbox", name="Find an entity").fill("wk-01")
    index.get_by_role("button", name="WK-01", exact=False).click()
    observed = page.get_by_role("region", name="Observed relationships")
    candidates = page.get_by_role("region", name="Timeline candidates")
    expect(observed.get_by_role("button", name="WK-01", exact=True).first).to_be_visible()
    expect(observed.get_by_role("button", name="WK-02", exact=True)).to_have_count(0)
    expect(candidates.get_by_role("button", name="Same-host sequence")).to_have_count(2)
    evidence = page.get_by_role("complementary", name="Correlation evidence")
    expect(evidence.get_by_role("heading", name="WK-01", exact=True)).to_be_visible()
    page.get_by_role("button", name="Clear focus").click()
    expect(observed.get_by_role("button", name="WK-02", exact=True).first).to_be_visible()
    observed.get_by_role("button", name="Account on host").first.click()
    expect(evidence.get_by_text("Connection record", exact=True)).to_be_visible()
    with page.expect_response("**/tracking/source?*") as resolved:
        evidence.get_by_role("button", name="Open source row 2", exact=True).click()
    assert resolved.value.json()["reference"]["line"] == 2
    expect(page.locator("#body tr[data-row='2']")).to_be_focused()
    expect(page.locator("#body tr[data-row='2']")).to_contain_text("Process record")


def test_window_and_confidence_keep_timeline_candidates_distinct(correlation_page):
    from playwright.sync_api import expect

    page = correlation_page
    observed = page.get_by_role("region", name="Observed relationships")
    candidates = page.get_by_role("region", name="Timeline candidates")
    expect(observed.get_by_role("button", name="Account on host")).to_have_count(2)
    expect(candidates.get_by_role("button", name="Same-host sequence")).to_have_count(2)

    page.get_by_label("Time window").select_option("5")
    expect(candidates.get_by_role("button", name="Same-host sequence")).to_have_count(1)
    confidence = page.get_by_role("combobox", name="Confidence")
    confidence.select_option("candidate")
    expect(observed).to_have_count(0)
    expect(candidates.get_by_role("button", name="Same-host sequence")).to_have_count(1)
    candidates.get_by_role("button", name="Same-host sequence").click()
    evidence = page.get_by_role("complementary", name="Correlation evidence")
    expect(evidence.get_by_text("Timeline candidate", exact=True)).to_be_visible()
    expect(evidence.get_by_text("Connection record", exact=True)).to_be_visible()
    expect(evidence.get_by_text("Process record", exact=True)).to_be_visible()

    with page.expect_download() as downloaded:
        page.get_by_role("button", name="Export JSON").click()
    export = json.loads(downloaded.value.path().read_text())
    assert export["minutes"] == 5
    assert [edge["relation"] for edge in export["edges"]] == ["same_host_sequence"]
    assert {node["label"] for node in export["nodes"]} == {"Connection record", "Process record"}

    confidence.select_option("")
    positive = observed.get_by_role("button", name="WK-03", exact=True)
    expect(positive).to_have_count(0)
    page.get_by_label("Include false positives").check()
    expect(positive).to_have_count(2)
    page.locator("#graph-scope").select_option("tagged")
    expect(page.get_by_role("heading", name="Tagged rows")).to_be_visible()
    expect(candidates).to_be_hidden()
    page.locator("#graph-scope").select_option("attack")
    expect(page.get_by_role("heading", name="Attack graph")).to_be_visible()


def test_first_relationship_exposes_its_basis_and_next_action(correlation_page):
    from playwright.sync_api import expect

    page = correlation_page
    evidence = page.get_by_role("complementary", name="Correlation evidence")
    expect(evidence.get_by_text("Observed", exact=True)).to_be_visible(timeout=2500)
    expect(
        evidence.get_by_role("button", name="Open source row", exact=False).first
    ).to_be_visible()
    page.get_by_role("combobox", name="Confidence").select_option("candidate")
    expect(evidence.get_by_text("Timeline candidate", exact=True)).to_be_visible()
    expect(evidence.get_by_text("Compare both source rows", exact=False)).to_be_visible()
    expect(evidence.get_by_role("button", name="Open source row", exact=False)).to_have_count(2)


def test_empty_correlations_lead_back_to_the_grid_to_mark_evidence(page):
    from playwright.sync_api import expect

    command(page, "show-graph", menu="findings")
    page.get_by_label("Graph scope").select_option("correlations")
    go = page.get_by_role("button", name="Choose a row in Analyses")
    expect(go).to_be_visible(timeout=2500)
    go.click()
    expect(page.locator("#analysis-view")).to_be_visible()
    expect(page.locator("#body tr[data-row]").first).to_be_visible()
