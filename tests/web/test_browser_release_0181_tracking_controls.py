"""New GUI crossings over tracking buttons, timeline columns and case review scope."""

import csv
from datetime import UTC, datetime, timedelta
from io import StringIO
from uuid import uuid4

import httpx
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def _csv(count=3):
    stream = StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(["Timestamp", "Computer", "Description"])
    for number in range(1, count + 1):
        stamp = datetime(2026, 7, 1, 10, tzinfo=UTC) + timedelta(minutes=number - 1)
        writer.writerow(
            [stamp.isoformat(), "WK-1" if number < 3 else "WK-10", f"Source {number:03}"]
        )
    return stream.getvalue()


def _case(server, label, content=None):
    name = label + " " + uuid4().hex[:8]
    identifier = make_case(server, name, _csv() if content is None else content)
    return name, identifier, f"{server[0]}/api/cases/{identifier}"


def _create_events(endpoint, records):
    with httpx.Client(timeout=30) as client:
        return [
            client.post(endpoint + "/tracking/events", json={"analysis": 0, **record})
            .raise_for_status()
            .json()
            for record in records
        ]


def _log(page, *, sheet=False):
    page.get_by_role("tab", name="Actions & tracking", exact=True).click()
    page.get_by_role("tab", name="Investigation log", exact=True).click()
    if sheet:
        page.locator("#tracking-sheet-view").click()
        expect(page.locator("#tracking-sheet-grid")).to_be_visible()
    else:
        page.locator("#tracking-log-view").click()
        expect(page.locator("#tracking-log-table")).to_be_visible()


def _cell(page, event, field="comment"):
    return page.locator(
        f'#tracking-sheet-grid [data-sheet-event="{event}"][data-sheet-field="{field}"]'
    )


def _event(endpoint, identifier):
    return httpx.get(endpoint + "/tracking/events/" + identifier).raise_for_status().json()


def _csv_download(page, button, target):
    with page.expect_download() as downloaded:
        page.locator(button).click()
    downloaded.value.save_as(str(target))
    with target.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _open_case(page, name, identifier):
    page.get_by_role("tab", name="Cases", exact=True).click()
    page.get_by_role("cell", name=name, exact=True).dblclick()
    expect(page.locator("#casecombo-label")).to_have_text(name)
    page.wait_for_function(
        "id => state.openCase?.id === id && rowsRequest === null && state.columnContext === gridSourceKey()",
        arg=identifier,
    )


def test_toolbar_sheet_edits_keep_filtered_origins_and_refresh_export_the_saved_values(
    server, tmp_path
):
    name, case, endpoint = _case(server, "Toolbar evidence ledger")
    literal = 'Keep\n"literal" text'
    records = _create_events(
        endpoint,
        [
            {
                "row": 1,
                "description": "Review one",
                "machine": "WK-1",
                "comment": literal,
                "tags": ["Review"],
            },
            {
                "row": 2,
                "description": "Review two",
                "machine": "WK-1",
                "comment": "Second initial",
                "tags": ["Review"],
            },
            {
                "row": 3,
                "description": "Outside third",
                "machine": "WK-10",
                "comment": "Untouched outside scope",
                "kind": "connection",
                "source_ip": "192.0.2.1",
                "destination_ip": "198.51.100.2",
                "direction": "outbound",
                "tags": ["Review"],
            },
        ],
    )
    first, second, outside = [record["id"] for record in records]
    origins = {record["id"]: record["origin"] for record in records}
    source = server[2] / case / "events.csv"
    original_bytes = source.read_bytes()
    with browser_page(server[0], name, height=1050) as page:
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        # Measure the browser/OS clipboard transport independently of the app.
        expected_clipboard = page.evaluate(
            """async text => {
              await navigator.clipboard.writeText(text);
              const native = await navigator.clipboard.readText();
              await navigator.clipboard.writeText("");
              return native;
            }""",
            '"Keep\n""literal"" text"',
        )
        [[pasted_literal]] = list(
            csv.reader(StringIO(expected_clipboard, newline=""), delimiter="\t")
        )
        _log(page, sheet=True)
        page.locator("#tracking-machine-filter").fill("WK-1")
        expect(page.locator("#tracking-count")).to_have_text("1–2 of 2 observations")
        page.locator("#tracking-search").fill("Review")
        expect(page.locator("#tracking-sheet-grid tbody tr[data-event]")).to_have_count(2)
        expect(_cell(page, outside)).to_have_count(0)

        _cell(page, first).click()
        assert _event(endpoint, first)["comment"] == literal
        page.locator("#tracking-sheet-copy").click()
        expect(page.locator("#tracking-sheet-status")).to_have_text("Selected cells copied")
        assert page.evaluate("navigator.clipboard.readText()") == expected_clipboard
        assert _event(endpoint, first)["comment"] == literal
        page.evaluate("navigator.clipboard.writeText('')")
        page.locator("#tracking-sheet-cut").click()
        expect(_cell(page, first)).to_have_text("")
        assert _event(endpoint, first)["comment"] == ""
        assert page.evaluate("navigator.clipboard.readText()") == expected_clipboard
        page.locator("#tracking-sheet-paste").click()
        expect(_cell(page, first)).to_have_text(pasted_literal)
        assert _event(endpoint, first)["comment"] == pasted_literal
        _cell(page, second).click()
        page.locator("#tracking-sheet-paste").click()
        expect(_cell(page, second)).to_have_text(pasted_literal)
        assert _event(endpoint, second)["comment"] == pasted_literal

        page.locator("#tracking-sheet-details").click()
        dialog = page.get_by_role("dialog", name="Tag observation", exact=True)
        expect(dialog.locator("#tracking-origin")).to_contain_text("row 2")
        expect(dialog.locator("#track-description")).to_have_value("Review two")
        dialog.locator("#track-comment").fill("Second detailed correction")
        dialog.get_by_role("button", name="Save observation", exact=True).click()
        expect(dialog).to_be_hidden()
        expect(_cell(page, second)).to_have_text("Second detailed correction")

        _cell(page, first).click()
        _cell(page, second).click(modifiers=["Shift"])
        page.locator("#tracking-sheet-fill").click()
        expect(_cell(page, second)).to_have_text(pasted_literal)
        assert _event(endpoint, second)["comment"] == pasted_literal
        _cell(page, second).click()
        page.locator("#tracking-sheet-clear").click()
        expect(_cell(page, second)).to_have_text("")
        assert _event(endpoint, second)["comment"] == ""
        assert _event(endpoint, outside)["comment"] == "Untouched outside scope"

        layout = httpx.get(endpoint + "/tracking/sheet").raise_for_status().json()
        httpx.patch(
            endpoint + "/tracking/sheet",
            json={
                "expected_layout": layout["revision"],
                "cells": [
                    {
                        "id": first,
                        "field": "comment",
                        "value": "Externally refreshed 00042",
                        "expected": pasted_literal,
                    }
                ],
            },
        ).raise_for_status()
        page.locator("#tracking-sheet-refresh").click()
        expect(_cell(page, first)).to_have_text("Externally refreshed 00042")
        exported = _csv_download(page, "#tracking-sheet-export", tmp_path / "filtered-ledger.csv")
        assert [
            (row["Description"], row["Impacted machine"], row["Comments"]) for row in exported
        ] == [
            ("Review one", "WK-1", "Externally refreshed 00042"),
            ("Review two", "WK-1", ""),
        ]
        assert [
            "row 1" in exported[0]["Information source"],
            "row 2" in exported[1]["Information source"],
        ] == [True, True]

        page.locator("#tracking-search").fill("Outside")
        expect(page.locator("#tracking-count")).to_have_text("0 observations")
        page.locator("#tracking-clear").click()
        expect(page.locator("#tracking-machine-filter")).to_have_value("")
        expect(page.locator("#tracking-search")).to_have_value("")
        expect(page.locator("#tracking-count")).to_have_text("1–3 of 3 observations")
        page.locator("#tracking-log-view").click()
        network = page.locator("#tracking-network-panel")
        network.locator("summary").click()
        expect(network).not_to_have_attribute("open", "")
        network.locator("summary").click()
        expect(page.locator("#tracking-network")).to_contain_text(
            "192.0.2.1 → 198.51.100.2 (outbound)"
        )
        page.locator("#tracking-sequences-panel > summary").click()
        expect(page.locator("#tracking-sequences .observation-sequence")).to_have_count(2)
        expect(page.locator("#tracking-sequences")).to_contain_text("Review one")
        expect(page.locator("#tracking-sequences")).to_contain_text("Outside third")
        page.locator("#tracking-graph").click()
        expect(page.locator("#graph-view")).to_be_visible()
        expect(page.locator("#graph-scope")).to_have_value("tagged")
        expect(page.locator("#graph-nodes")).to_contain_text("Review one")
        expect(page.locator("#graph-nodes")).to_contain_text("Outside third")
        assert not page.failed, page.failed
    assert source.read_bytes() == original_bytes
    assert {record["id"]: _event(endpoint, record["id"])["origin"] for record in records} == origins


def test_log_and_sheet_pagers_keep_the_exact_machine_search_scope(server):
    name, _case_id, endpoint = _case(server, "Paged exact machine ledger", _csv(102))
    records = _create_events(
        endpoint,
        [
            {
                "row": number,
                "description": f"Review {number:03}",
                "machine": "BULK" if number <= 100 else "WK-1" if number == 101 else "WK-10",
                "tags": ["Paged"],
            }
            for number in range(1, 103)
        ],
    )
    with browser_page(server[0], name, height=1000) as page:
        _log(page)
        expect(page.locator("#tracking-count")).to_have_text("1–100 of 102 observations")
        expect(page.locator("#tracking-rows tr")).to_have_count(100)
        expect(page.locator("#tracking-rows [data-edit-observation]").first).to_have_text(
            "Review 001"
        )
        expect(page.locator("#tracking-rows [data-edit-observation]").last).to_have_text(
            "Review 100"
        )
        page.locator("#tracking-next").click()
        expect(page.locator("#tracking-count")).to_have_text("101–102 of 102 observations")
        expect(page.locator("#tracking-rows [data-edit-observation]")).to_have_text(
            ["Review 101", "Review 102"]
        )
        expect(page.locator("#tracking-next")).to_be_disabled()
        page.locator("#tracking-sheet-view").click()
        expect(page.locator("#tracking-sheet-grid tbody tr[data-event]")).to_have_count(2)
        expect(_cell(page, records[100]["id"], "description")).to_have_text("Review 101")
        page.locator("#tracking-prev").click()
        expect(page.locator("#tracking-sheet-grid tbody tr[data-event]")).to_have_count(100)
        expect(page.locator("#tracking-count")).to_have_text("1–100 of 102 observations")
        page.locator("#tracking-machine-filter").fill("wk-1")
        expect(page.locator("#tracking-count")).to_have_text("1–1 of 1 observations")
        expect(_cell(page, records[100]["id"], "description")).to_have_text("Review 101")
        expect(_cell(page, records[101]["id"], "description")).to_have_count(0)
        page.locator("#tracking-search").fill("Review 102")
        expect(page.locator("#tracking-count")).to_have_text("0 observations")
        page.locator("#tracking-clear").click()
        expect(page.locator("#tracking-count")).to_have_text("1–100 of 102 observations")
        expect(page.locator("#tracking-prev")).to_be_disabled()
        expect(page.locator("#tracking-next")).to_be_enabled()
        assert not page.failed, page.failed
    assert len(httpx.get(endpoint + "/tracking").json()["events"]) == 102


def test_overdue_queue_export_and_compromised_entity_filter_keep_case_scope(server, tmp_path):
    name, _case_id, endpoint = _case(server, "Action queue boundaries")
    other_name, other_id, other_endpoint = _case(server, "Other action queue")
    for title, status, owner, due in (
        ("Future client", "todo", "client", "2099-01-01"),
        ("Closed old", "done", "us", "2000-01-01"),
        ("Cancelled old", "cancelled", "us", "2000-01-01"),
        ("Old vendor", "waiting_us", "vendor", "2000-01-01"),
    ):
        httpx.post(
            endpoint + "/actions",
            json={"title": title, "status": status, "owner": owner, "due": due},
        ).raise_for_status()
    httpx.post(
        other_endpoint + "/actions",
        json={"title": "Remote overdue", "due": "2000-01-01", "owner": "us"},
    ).raise_for_status()
    for label, hostname, tags in (
        ("Endpoint one", "WK-1", ["compromised"]),
        ("Endpoint ten", "WK-10", []),
    ):
        httpx.post(
            endpoint + "/entities",
            json={"kind": "machine", "label": label, "hostname": hostname, "tags": tags},
        ).raise_for_status()
    with browser_page(server[0], name, height=1000) as page:
        page.get_by_role("tab", name="Actions & tracking", exact=True).click()
        page.get_by_role("tab", name="Actions", exact=True).click()
        page.locator("#action-new-details").click()
        page.locator("#ae-title").fill("Review WK-1 logs")
        page.locator("#ae-owner").select_option("us")
        page.locator("#ae-priority").select_option("critical")
        page.locator("#ae-type").select_option("analysis")
        page.locator("#ae-due").fill("2000-01-01")
        page.locator("#ae-machine").fill("WK-1")
        page.locator("#ae-reference").fill("00042")
        page.locator("#ae-detail").fill("Line one\nLine two")
        page.locator("#ae-save").click()
        expect(page.locator("#action-rows tr[data-action]")).to_have_count(5)
        page.locator("#action-overdue").check()
        expect(page.locator("#action-rows tr[data-action] .action-name")).to_have_text(
            ["Review WK-1 logs", "Old vendor"]
        )
        page.locator("#action-filter-owner").select_option("us")
        expect(page.locator("#action-rows tr[data-action] .action-name")).to_have_text(
            ["Review WK-1 logs"]
        )
        exported = _csv_download(page, "#action-export", tmp_path / "overdue-actions.csv")
        assert [
            (row["title"], row["machine"], row["reference"], row["detail"], row["due"])
            for row in exported
        ] == [("Review WK-1 logs", "WK-1", "00042", "Line one\nLine two", "2000-01-01")]
        page.locator("#action-rows [data-action-close]").click()
        expect(page.locator("#action-rows")).to_contain_text("No matching actions")
        page.locator("#action-filter-owner").select_option("")
        expect(page.locator("#action-rows tr[data-action] .action-name")).to_have_text(
            ["Old vendor"]
        )
        page.locator("#action-clear").click()
        expect(page.locator("#action-rows tr[data-action]")).to_have_count(5)
        page.get_by_role("tab", name="Machines & accounts", exact=True).click()
        page.locator("#entity-compromised-only").check()
        expect(page.locator("#entity-rows tr")).to_have_count(1)
        expect(page.locator("#entity-rows")).to_contain_text("Endpoint one")
        expect(page.locator("#entity-rows")).not_to_contain_text("Endpoint ten")
        page.locator("#entity-search").fill("Endpoint ten")
        expect(page.locator("#entity-rows")).to_contain_text("No matching")
        page.locator("#entity-compromised-only").uncheck()
        expect(page.locator("#entity-rows")).to_contain_text("Endpoint ten")
        _open_case(page, other_name, other_id)
        page.get_by_role("tab", name="Actions & tracking", exact=True).click()
        page.get_by_role("tab", name="Actions", exact=True).click()
        page.locator("#action-overdue").check()
        expect(page.locator("#action-rows tr[data-action] .action-name")).to_have_text(
            ["Remote overdue"]
        )
        page.locator('#sub-actions [data-act="tracking-open"]').click()
        expect(page.locator("#subtab-tracking")).to_have_attribute("aria-selected", "true")
        expect(page.locator("#tracking-count")).to_have_text("0 observations")
        assert not page.failed, page.failed
    stored = httpx.get(endpoint + "/workspace").json()["actions"]
    assert next(item for item in stored if item["title"] == "Review WK-1 logs")["status"] == "done"
    assert [
        item["title"] for item in httpx.get(other_endpoint + "/workspace").json()["actions"]
    ] == ["Remote overdue"]


def test_timeline_new_column_commands_export_the_selected_source_and_open_its_observation(
    server, tmp_path
):
    content = (
        "Timestamp,Description,Computer\n"
        "2026-07-01T10:00:00Z,Zulu source 00001,WK-1\n"
        "2026-07-02T10:00:00Z,Alpha source 00002,WK-1\n"
        "2026-07-02T11:00:00Z,Beta source 00003,WK-10\n"
    )
    name, case, endpoint = _case(server, "Timeline log bridge", content)
    for row, note in ((1, "Middle stamp"), (2, "Alpha stamp"), (3, "Zulu stamp")):
        httpx.post(
            endpoint + "/analyses/0/bookmark", json={"row_id": row, "note": note}
        ).raise_for_status()
    [record] = _create_events(
        endpoint,
        [
            {
                "row": 2,
                "description": "Linked timeline seed",
                "machine": "WK-1",
                "comment": "Only second row",
                "tags": ["Bridge"],
            }
        ],
    )
    with browser_page(server[0], name, height=1000) as page:
        page.get_by_role("tab", name="Timeline & correlations", exact=True).click()
        rows = page.locator("#timeline-rows tr[data-tl-row]")
        expect(rows).to_have_count(3, timeout=30000)
        for field, expected in (
            ("summary", [2, 3, 1]),
            ("row", [1, 2, 3]),
            ("row", [3, 2, 1]),
            ("note", [2, 1, 3]),
        ):
            page.locator(f'[data-timeline-sort="{field}"]').click()
            page.wait_for_function(
                "wanted => JSON.stringify([...document.querySelectorAll('#timeline-rows tr[data-tl-row]')].map(row => Number(row.dataset.tlRow))) === JSON.stringify(wanted)",
                arg=expected,
            )
        for field, value, count in (
            ("date", "2026-07-02", 2),
            ("row", "2", 1),
            ("note", "Middle", 0),
            ("note", "Alpha", 1),
        ):
            control = page.locator(f'[data-timeline-column="{field}"]')
            control.fill(value)
            control.press("Enter")
            expect(rows).to_have_count(count)
        expect(rows).to_contain_text("Alpha source 00002")
        expect(rows).to_contain_text("Alpha stamp")
        exported = _csv_download(page, "#timeline-export", tmp_path / "timeline-column-bridge.csv")
        assert len(exported) == 1
        assert "Alpha source 00002" in " ".join(exported[0].values())
        assert "Alpha stamp" in " ".join(exported[0].values())
        assert "Zulu source 00001" not in " ".join(exported[0].values())
        page.locator('#timeline-view [data-act="tracking-open"]').click()
        expect(page.locator("#tracking-count")).to_have_text("1–1 of 1 observations")
        page.locator("#tracking-rows [data-edit-observation]").click()
        modal = page.get_by_role("dialog", name="Tag observation", exact=True)
        expect(modal.locator("#tracking-origin")).to_contain_text("row 2")
        expect(modal.locator("#track-description")).to_have_value("Linked timeline seed")
        with page.expect_response(
            endpoint + f"/tracking/events/{record['id']}/context"
        ) as refreshed:
            page.locator("#tracking-refresh-context").click()
        assert refreshed.value.ok, refreshed.value.text()
        expect(page.locator("#tracking-refresh-context")).to_be_enabled()
        expect(modal.locator("#track-description")).to_have_value("Linked timeline seed")
        modal.get_by_role("button", name="Cancel", exact=True).click()
        with page.expect_popup() as opened:
            page.locator("#tracking-rows a").click()
        source_page = opened.value
        expect(source_page.locator("#source-row-modal")).to_be_visible(timeout=20000)
        expect(source_page.locator("#source-row-list")).to_contain_text("Alpha source 00002")
        expect(source_page.locator("#source-row-list")).not_to_contain_text("Zulu source 00001")
        source_page.close()
        assert not page.failed, page.failed
    assert _event(endpoint, record["id"])["origin"] == record["origin"]
    assert (server[2] / case / "events.csv").read_text() == content


def test_checklist_status_buttons_and_area_scope_do_not_write_other_case_reviews(server):
    content = (
        "EventID,Channel,Image,CommandLine,EventRecordID\n"
        "1,Microsoft-Windows-Sysmon/Operational,boundary-review.exe,boundary-review /test,201\n"
        "3,Microsoft-Windows-Sysmon/Operational,other.exe,other /network,202\n"
    )
    name, case, endpoint = _case(server, "Checklist state scope", content)
    other_name, other_id, other_endpoint = _case(server, "Checklist untouched scope", content)
    before_other = httpx.get(other_endpoint + "/checklist").raise_for_status().json()
    # Section-jump controls appear in the single-column checklist below 800 px.
    with browser_page(server[0], name, width=760, height=1000) as page:
        page.locator("#checklist-toggle").click()
        checklist = page.locator("#artifact-checklist")
        page.locator("#checklist-jump-reviews").click()
        expect(page.locator("#checklist-search")).to_be_focused()
        page.locator("#checklist-search").fill("Prefetch")
        review = page.locator("#artifact-review-modal")
        for state, note in (
            ("in_progress", "Triage source row 1"),
            ("unavailable", "Acquisition temporarily offline"),
            ("not_applicable", "No relevant Prefetch source"),
            ("pending", "Recheck when collection arrives"),
        ):
            page.locator('#checklist-states [data-state=""]').click()
            checklist.get_by_role("button", name="Prefetch", exact=True).click()
            review.get_by_label("Review status", exact=True).select_option(state)
            review.get_by_label("Evidence or notes", exact=True).fill(note)
            review.get_by_role("button", name="Save review", exact=True).click()
            expect(review).to_be_hidden()
            button = page.locator(f'#checklist-states [data-state="{state}"]')
            button.click()
            expect(button).to_have_attribute("aria-pressed", "true")
            expected_labels = (
                ["Prefetch", "Shimcache and registry", "BAM and DAM"]
                if state == "pending"
                else ["Prefetch"]
            )
            expect(checklist.locator(".artifact-check .checklist-item-title")).to_have_text(
                expected_labels
            )
            for status in checklist.locator(".artifact-check .review-state").all():
                expect(status).to_have_attribute("data-state", state)
            target = checklist.locator(".artifact-check").filter(
                has=page.get_by_role("button", name="Prefetch", exact=True)
            )
            expect(target).to_contain_text(note)
            saved = next(
                item
                for item in httpx.get(endpoint + "/checklist").json()["checklist"]
                if item["id"] == "prefetch"
            )
            assert (saved["status"], saved["note"]) == (state, note)
        page.locator('#checklist-states [data-state="in_progress"]').click()
        expect(checklist.locator(".artifact-check")).to_have_count(0)
        page.locator('#checklist-states [data-state=""]').click()
        expect(checklist.locator(".artifact-check .checklist-item-title")).to_have_text(
            ["Prefetch", "Shimcache and registry", "BAM and DAM"]
        )
        manual_before_area = httpx.get(endpoint + "/checklist").json()
        page.locator("#checklist-jump-areas").click()
        expect(page.locator("#checklist-area-search")).to_be_focused()
        page.locator("#checklist-area-artifact").select_option("prefetch")
        expect(page.locator("#checklist-evidence-areas button")).to_have_text(["Execution"])
        checklist.get_by_role("button", name="Execution", exact=True).click()
        evidence = page.get_by_role("dialog", name="Execution evidence", exact=True)
        expect(evidence.locator("#checklist-evidence-candidates")).to_contain_text(
            "boundary-review.exe"
        )
        expect(evidence.locator("#checklist-evidence-status")).to_contain_text("1 candidate record")
        evidence.get_by_role("button", name="Close", exact=True).click()
        page.locator("#checklist-area-artifact").select_option("")
        expect(page.locator("#checklist-evidence-areas button")).to_have_count(16)
        assert httpx.get(endpoint + "/checklist").json() == manual_before_area
        page.locator("#checklist-toggle").click()
        expect(checklist).to_be_hidden()
        _open_case(page, other_name, other_id)
        page.locator("#checklist-toggle").click()
        expect(page.locator("#checklist-area-artifact")).to_have_value("")
        expect(page.locator('#checklist-states [data-state=""]')).to_have_attribute(
            "aria-pressed", "true"
        )
        page.locator("#checklist-search").fill("Prefetch")
        for state in ("in_progress", "unavailable", "not_applicable"):
            page.locator(f'#checklist-states [data-state="{state}"]').click()
            expect(checklist.locator(".artifact-check")).to_have_count(0)
        page.locator('#checklist-states [data-state="pending"]').click()
        expect(checklist.locator(".artifact-check .checklist-item-title")).to_have_text(
            ["Prefetch", "Shimcache and registry", "BAM and DAM"]
        )
        expect(checklist.locator("#artifact-checks")).not_to_contain_text(
            "Recheck when collection arrives"
        )
        assert not page.failed, page.failed
    assert httpx.get(other_endpoint + "/checklist").json() == before_other
    saved = next(
        item
        for item in httpx.get(endpoint + "/checklist").json()["checklist"]
        if item["id"] == "prefetch"
    )
    assert (saved["status"], saved["note"]) == ("pending", "Recheck when collection arrives")
