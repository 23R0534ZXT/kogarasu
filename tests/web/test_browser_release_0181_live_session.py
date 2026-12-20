"""Saving an overview must retain the unsaved live view of its source analysis."""

import base64
import json

import pytest
from _audit import command
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


@pytest.mark.parametrize("workspace", ["search", "timeline"])
def test_overview_session_keeps_unsaved_origin_filter_and_display(server, tmp_path, workspace):
    name = "Live source session from " + workspace
    identifier = make_case(
        server,
        name,
        "Date,Host,Message\n"
        "2026-04-04T08:00:00Z,ALPHA,Needle\n"
        "2026-04-05T08:00:00Z,BETA,Other evidence\n",
    )
    with browser_page(server[0], name) as page:
        if workspace == "search":
            page.select_option("#search-scope", "case")
            page.fill("#search", "Needle")
            page.click("#search-submit")
            expect(page.locator("#global-summary")).to_contain_text("1 hit(s)")
            page.locator("#search-modal [data-act='settings-close']").click()
            page.wait_for_function("state.analysis === 0 && rowsRequest === null && state.payload")

        # These edits have never been written to a native session. Using only a
        # pre-saved session would hide a stale export from the overview.
        page.locator("#body tr[data-row='1'] [data-cell='0']").click(button="right")
        page.locator('#row-menu [data-act="pin-column"]').click()
        page.locator("#body tr[data-row='1'] [data-cell='2']").click(button="right")
        page.locator('#row-menu [data-act="hide-column"]').click()
        page.get_by_role("textbox", name="Filter Host", exact=True).fill("ALPHA")
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        assert page.evaluate("state.filters") == [
            {"column": 1, "operator": "contains", "value": "ALPHA"}
        ]
        assert page.evaluate("[...state.hidden]") == [3]
        assert page.evaluate("[...state.pinned]") == [0]

        if workspace == "search":
            page.select_option("#search-result-source", "")
        else:
            page.click("#tab-timeline")
            page.click("#timeline-native-toggle")
        page.wait_for_function("state.analysis >= 2 ** 31 && rowsRequest === null && state.payload")
        page.locator("#head input[data-filter]").first.fill("Scratch filter without a match")
        page.wait_for_function(
            "state.total === 0 && rowsRequest === null && state.filters.length === 1"
        )
        page.locator("#head .column-sort").first.click(button="right")
        page.locator('#row-menu [data-act="hide-column"]').click()

        with page.expect_download() as downloaded:
            with page.expect_response(f"{server[0]}/api/cases/{identifier}/session") as received:
                command(page, "session-save")
        response = received.value
        assert response.status == 200, response.text()
        exported = json.loads(base64.b64decode(response.json()["content"]))
        assert exported["active"] == 0
        assert len(exported["documents"]) == 1
        document = exported["documents"][0]
        assert document["view"].get("filters", []) == [
            {"column": 1, "operator": "contains", "value": "ALPHA"}
        ]
        assert document["view"].get("search", "") == ("Needle" if workspace == "search" else "")
        assert document["web_display"]["hidden"] == [3]
        assert document["web_display"]["pinned"] == [0]

        session = tmp_path / (workspace + ".fireblade-session")
        downloaded.value.save_as(str(session))
        page.click("#tab-analyses")
        with page.expect_file_chooser() as chooser:
            command(page, "session-open")
        chooser.value.set_files(str(session))
        expect(page.locator("#status")).to_contain_text("Session opened: 1 analysis(es)")
        expect(page.get_by_role("textbox", name="Filter Host", exact=True)).to_have_value("ALPHA")
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        expect(page.locator("#body")).to_contain_text("ALPHA")
        expect(page.get_by_role("button", name="Sort by Message", exact=True)).to_have_count(0)
        expect(page.locator("#head th.pinned-left .column-sort")).to_have_text("Date")
