"""The Hayabusa findings tab, control by control, on a case that holds one alert analysis.

The detection engine itself is not run here (it needs the Hayabusa binary: the image-based tests
do that); the alerts it writes are. Each finding is one rule on one host, its alerts are rows of
the alert analysis, and Show / Mark must act on exactly those rows.

Skipped without Playwright and a Chromium; never failed for lack of them.
"""

import math
import time

import httpx
import pytest
from _audit import command, status
from conftest import make_case

HEADER = "Timestamp,RuleTitle,Level,Computer,Channel,EventID,MitreTactics,MitreTags,Details\n"
ALERTS = [
    (
        "2026-11-02T10:00:00Z",
        "Suspicious Logon",
        "high",
        "PC-1",
        "Security",
        "4624",
        "Credential Access",
        "T1003",
    ),
    (
        "2026-11-02T10:05:00Z",
        "Suspicious Logon",
        "high",
        "PC-2",
        "Security",
        "4624",
        "Credential Access",
        "T1003",
    ),
    (
        "2026-11-02T10:06:00Z",
        "Suspicious Logon",
        "high",
        "PC-2",
        "Security",
        "4624",
        "Credential Access",
        "T1003",
    ),
    (
        "2026-11-02T11:00:00Z",
        "LSASS access",
        "critical",
        "PC-1",
        "Security",
        "4656",
        "Credential Access",
        "T1003.001",
    ),
    (
        "2026-11-03T09:00:00Z",
        "Service installed",
        "medium",
        "PC-3",
        "System",
        "7045",
        "Persistence",
        "T1543.003",
    ),
    (
        "2026-11-03T09:30:00Z",
        "Clock changed",
        "low",
        "PC-3",
        "Security",
        "4616",
        "Defense Evasion",
        "T1070.006",
    ),
]
GROUPS = 5  # Suspicious Logon on PC-2 is one finding of two alerts


def _alerts_text():
    lines = [HEADER.rstrip("\n")]
    for stamp, rule, level, computer, channel, event, tactic, technique in ALERTS:
        lines.append(
            f"{stamp},{rule},{level},{computer},{channel},{event},{tactic},{technique},details"
        )
    return "\n".join(lines) + "\n"


@pytest.fixture()
def findings(server, request):
    """A case whose only analysis is a Hayabusa alert file, open on the findings tab."""
    from _browser import browser_page

    base, _root, evidence = server
    name = "Findings " + request.node.name[:40]
    identifier = make_case(server, name)
    source = evidence / identifier / "Alertes Hayabusa.csv"
    source.write_text(_alerts_text(), encoding="utf-8-sig")
    job = httpx.post(
        f"{base}/api/cases/{identifier}/import-jobs",
        data={"source": str(source), "organization": "files"},
        timeout=60,
    ).json()["job"]
    for _ in range(240):
        if httpx.get(f"{base}/api/import-jobs/{job}").json().get("status") != "running":
            break
        time.sleep(0.2)
    with browser_page(base, name, wait_rows=False) as page:
        command(page, "show-hayabusa", menu="findings")
        page.wait_for_function(
            "document.querySelectorAll('#hayabusa-rows tr button[data-want=show]').length > 0",
            timeout=30000,
        )
        page.identifier = identifier
        page.base = base
        yield page


def _rows(page):
    return page.locator("#hayabusa-rows tr")


def test_large_findings_table_pages_rows_but_searches_and_groups_all(server):
    from _browser import browser_page
    from playwright.sync_api import expect

    size = 260
    name = "Large findings"
    lines = [
        f"2026-11-02T10:00:00Z,Rule {i:03d},high,PC-{i:03d},Security,4624,Access,T1003,Details"
        for i in range(size)
    ]
    make_case(server, name, HEADER + "\n".join(lines) + "\n")
    with browser_page(server[0], name) as page:
        command(page, "show-hayabusa", menu="findings")
        expect(page.locator("#finding-summary")).to_contain_text("260 finding(s)")
        rows = _rows(page)
        assert 0 < rows.count() < size
        assert rows.filter(has_text="Rule 259").count() == 0
        page.get_by_role("button", name="Next findings page").click()
        expect(rows.first).not_to_contain_text("Rule 000")
        page.fill("#finding-search", "Rule 259")
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text("PC-259")
        page.fill("#finding-search", "")
        page.click("#finding-table-group")
        page.locator("#table-group-levels input[value='1']").check()
        page.click("#table-group-apply")
        group = page.locator("#hayabusa-rows button").filter(has_text="Severity · high (260)")
        group.click()
        assert 0 < rows.count() < size
        expect(page.locator("#finding-summary")).to_contain_text("260 finding(s)")


def test_the_table_lists_one_finding_per_rule_and_host_with_its_counts(findings):
    page = findings
    assert _rows(page).count() == GROUPS
    summary = page.inner_text("#finding-summary")
    assert f"{GROUPS} finding(s), {len(ALERTS)} alert(s)" in summary, summary
    first = _rows(page).nth(0).inner_text()
    assert "Suspicious Logon" in first or "LSASS" in first
    counts = page.inner_text("#finding-counts")
    assert "critical 1" in counts and "high 2" in counts, counts
    assert "medium 1" in counts and "low 1" in counts, counts
    assert f"showing {GROUPS} of {GROUPS}" in counts
    for width in (1400, 390):
        page.set_viewport_size({"width": width, "height": 844})
        clipped = page.locator("#finding-table thead th").evaluate_all(
            "cells => cells.filter(c => c.scrollWidth > c.clientWidth + 1).map(c => c.innerText)"
        )
        assert not clipped, (width, clipped)


def test_the_filter_reads_the_rule_the_host_and_the_event_ids(findings):
    page = findings
    seen = {}
    for text in ("lsass", "pc-3", "4624", "persistence", "zzz"):
        page.fill("#finding-search", text)
        page.wait_for_function(
            "(text) => document.getElementById('finding-search').value === text", arg=text
        )
        page.wait_for_timeout(250)
        seen[text] = page.locator("#hayabusa-rows tr button[data-want=show]").count()
    assert seen == {"lsass": 1, "pc-3": 2, "4624": 2, "persistence": 1, "zzz": 0}, seen
    assert "showing 0 of" in page.inner_text("#finding-counts")
    assert "No finding matches" in page.inner_text("#hayabusa-rows")
    page.fill("#finding-search", "")
    page.wait_for_function(
        f"document.querySelectorAll('#hayabusa-rows tr button[data-want=show]').length === {GROUPS}"
    )


def test_each_map_draws_and_the_table_comes_back(findings):
    page = findings
    for view in ("clock", "heat", "chain"):
        page.select_option("#finding-view", view)
        page.wait_for_function("document.getElementById('finding-table').style.display === 'none'")
        painted = page.evaluate(
            """() => {
              const canvas = document.getElementById('finding-map');
              const data = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
              let ink = 0;
              for (let i = 3; i < data.length; i += 4) if (data[i] > 0) ink++;
              return ink;
            }"""
        )
        assert painted > 500, f"the {view} map is blank"
        for group in ("level", "host", "title", "channel"):
            page.select_option("#finding-group", group)
            page.wait_for_timeout(100)
    page.select_option("#finding-view", "table")
    page.wait_for_function("document.getElementById('finding-map-box').style.display === 'none'")
    assert _rows(page).count() == GROUPS
    assert not page.errors, page.errors


@pytest.mark.parametrize("view", ("clock", "heat", "chain"))
def test_map_severity_counts_update_with_filters(findings, view):
    page = findings
    counts = page.locator("#finding-counts")
    page.select_option("#finding-view", view)
    assert "showing 5 of 5" in counts.inner_text()
    page.locator("#finding-map").evaluate("""canvas => {
        const context = canvas.getContext('2d');
        const fillText = context.fillText.bind(context);
        window.auditMapLabels = [];
        context.fillText = (label, ...position) => {
            window.auditMapLabels.push(label);
            fillText(label, ...position);
        };
    }""")

    page.select_option("#finding-level", "critical")
    assert "showing 1 of 5" in counts.inner_text()
    assert "high 0" in counts.inner_text()
    labels = page.evaluate("window.auditMapLabels")
    assert "grouped by level · 1 value(s)" in labels
    if view == "clock":
        assert "1 group(s) on the dial" in labels
    if view == "heat":
        assert "1 group(s), hour by hour" in labels

    page.fill("#finding-search", "no fixture matches this")
    assert "showing 0 of 5" in counts.inner_text()
    assert "critical 0" in counts.inner_text()
    assert (
        page.locator("#finding-map").get_attribute("aria-label")
        == "No finding matches this filter."
    )


def test_switching_map_groups_keeps_the_severity_footer_inside_the_panel(findings):
    page = findings
    footer = page.locator("#finding-severity")
    panel = page.get_by_role("tabpanel", name="Hayabusa findings")
    for view in ("clock", "heat", "chain"):
        page.select_option("#finding-view", view)
        for group in ("host", "title", "channel", "level"):
            page.select_option("#finding-group", group)
        footer_box = footer.bounding_box()
        panel_box = panel.bounding_box()
        assert footer_box["y"] + footer_box["height"] <= panel_box["y"] + panel_box["height"]


def test_clock_view_handles_a_compact_desktop_pane(findings):
    page = findings
    page.set_viewport_size({"width": 800, "height": 400})
    page.locator("#finding-map").evaluate(
        """canvas => {
            const ctx = canvas.getContext("2d");
            const arc = ctx.arc.bind(ctx);
            window.clockArcs = [];
            ctx.arc = (x, y, radius, ...rest) => {
                window.clockArcs.push([x, y, radius]);
                arc(x, y, radius, ...rest);
            };
        }"""
    )
    page.select_option("#finding-view", "clock")
    assert page.locator("#finding-map").is_visible()
    # A resize can trigger more than one draw. Check the last dial and all its markers.
    arcs = page.evaluate("window.clockArcs")
    (x, y, radius), *markers = arcs[-(GROUPS + 1) :]
    assert len(markers) == GROUPS
    for mx, my, size in markers:
        assert math.hypot(mx - x, my - y) + size <= radius
    assert not page.errors, page.errors


@pytest.mark.parametrize("task_status", ("done", "cancelled"))
def test_stopping_detection_preserves_the_previous_findings(findings, task_status):
    from playwright.sync_api import expect

    page = findings
    stopped = False
    task = "**/api/tasks/detection-fixture"

    def stop(route):
        nonlocal stopped
        stopped = True
        route.fulfill(json={"stop_requested": True})

    def progress(route):
        route.fulfill(
            json={
                "status": task_status if stopped else "running",
                "result": {
                    "total": 0,
                    "runs": [{"status": "cancelled", "summary": {"detections": 2}}],
                },
            }
        )

    page.route(
        "**/api/cases/*/tasks", lambda route: route.fulfill(json={"job": "detection-fixture"})
    )
    page.route(task, progress)
    page.route(task + "/cancel", stop)
    with page.expect_response("**/api/cases/*/tasks"):
        page.get_by_role("button", name="Run Hayabusa").click()
    page.get_by_role("dialog", name="Hayabusa").get_by_role("button", name="Stop").click()

    expect(page.locator("#hayabusa-summary")).to_have_text("Detection stopped.")
    expect(page.locator("#status")).to_have_text("Hayabusa: stopped")
    assert _rows(page).count() == GROUPS


def test_parser_error_remains_visible_with_the_previous_findings(findings):
    from playwright.sync_api import expect

    page = findings
    page.route(
        "**/api/cases/*/tasks", lambda route: route.fulfill(json={"job": "detection-fixture"})
    )
    page.route(
        "**/api/tasks/detection-fixture",
        lambda route: route.fulfill(
            json={
                "status": "done",
                "result": {
                    "total": 0,
                    "runs": [
                        {
                            "collection": "import-reference",
                            "status": "error",
                            "error": "Hayabusa did not write a CSV",
                        }
                    ],
                },
            }
        ),
    )
    with page.expect_response(f"**/api/cases/{page.identifier}?include_headers=false"):
        page.get_by_role("button", name="Run Hayabusa").click()
    expect(page.locator("#hayabusa-summary")).to_contain_text("Hayabusa did not write a CSV")
    expect(page.locator("#status")).to_have_text("Hayabusa: 1 collection(s) failed")
    expect(page.get_by_role("tabpanel", name="Hayabusa findings")).to_be_visible()
    assert _rows(page).count() == GROUPS


def _row_of(page, rule, host):
    return page.locator("#hayabusa-rows tr").filter(has_text=rule).filter(has_text=host)


def test_show_opens_the_alerts_of_this_rule_on_this_host_in_the_grid(findings):
    page = findings
    _row_of(page, "Suspicious Logon", "PC-2").locator('button[data-want="show"]').click()
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('alert(s) of this rule')"
    )
    assert "2 alert(s) of this rule — Suspicious Logon" in status(page)
    assert page.locator(".tabs .tab.active").inner_text() == "Analyses"
    page.wait_for_function("document.querySelectorAll('#body tr').length === 2")
    text = page.inner_text("#body")
    assert "PC-2" in text and "PC-1" not in text, text


def test_mark_bookmarks_every_alert_of_the_finding_and_only_those(findings):
    page = findings
    _row_of(page, "Suspicious Logon", "PC-2").locator('button[data-want="mark"]').click()
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('alert(s) marked')"
    )
    assert "2 alert(s) marked" in status(page)
    page.evaluate("renderGrid()")
    assert "2 alert(s) marked" in status(page)
    marks = httpx.get(f"{page.base}/api/cases/{page.identifier}/analyses/0/bookmarks").json()
    notes = [item["note"] for item in marks["bookmarks"]]
    assert notes == ["Hayabusa: Suspicious Logon"] * 2, notes
    # the other rule of the same event, and the same rule on the other host, stay unmarked
    _row_of(page, "LSASS", "PC-1").locator('button[data-want="mark"]').click()
    page.wait_for_function(
        "document.getElementById('status').innerText.startsWith('1 alert(s) marked')"
    )
    marks = httpx.get(f"{page.base}/api/cases/{page.identifier}/analyses/0/bookmarks").json()
    assert len(marks["bookmarks"]) == 3


def test_findings_are_reloaded_for_the_new_case(findings, server):
    page = findings
    identifier = make_case(server, "Without findings")
    command(page, "refresh-cases")
    page.locator('[data-tab="cases"]').click()
    page.locator('#cases-body tr:has(td:text-is("Without findings")) td').first.dblclick()
    page.wait_for_function(
        "document.getElementById('casecombo-label').innerText === 'Without findings'"
    )
    with page.expect_response(f"**/api/cases/{identifier}/findings") as response:
        command(page, "show-hayabusa", menu="findings")
    assert response.value.ok
    page.wait_for_function(
        "document.getElementById('finding-summary').innerText.includes('no finding yet')"
    )
    assert _rows(page).inner_text() == "No finding matches this filter."
    page.select_option("#finding-view", "clock")
    assert page.locator("#finding-map").get_attribute("aria-label") == (
        "No finding to draw: run Hayabusa first."
    )


def test_the_findings_table_retains_its_parent_group(findings):
    page = findings
    page.click("#finding-table-group")
    page.locator("#table-group-levels input[value='1']").check()
    page.locator("#table-group-levels input[value='3']").check()
    page.click("#table-group-apply")
    page.locator("#hayabusa-rows button").get_by_text("Severity · high (2)", exact=False).click()
    page.locator("#hayabusa-rows button").get_by_text("Computer · PC-2 (1)", exact=False).click()
    assert page.locator("#hayabusa-rows tr:visible").count() == 1
    page.locator("#finding-table").locator(
        "xpath=preceding-sibling::div[contains(@class,'table-group-controls')][1]"
    ).get_by_role("button", name="← Parent").click()
    assert page.locator("#hayabusa-rows .table-review-group").count() == 2
