"""Review source records, scroll large grids and navigate grouped investigation views."""

import csv
from pathlib import Path

import httpx
from _audit import command
from _browser import browser_page, serving
from conftest import make_case
from playwright.sync_api import expect

from fireblade.web.service import Library


def review_csv(rows=1200):
    return "Line,Host,Verdict,Empty\n" + "".join(
        f"{i},PC-{i % 3},{'open' if i % 2 else 'review: & hold'},\n" for i in range(rows)
    )


def test_recmd_batch_exports_can_be_grouped_sorted_and_filtered(tmp_path):
    root = tmp_path / "cases"
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    headers = ["HivePath", "HiveType", "Category", "Description", "KeyPath", "ValueName"]
    first_hive = r"C:\Workstation1\NTUSER.DAT"
    second_hive = r"C:\Workstation2\NTUSER.DAT"
    sources = {
        "20261127093000_RECmd_Batch_Kroll_Batch_Output.csv": [
            [first_hive, "NTUSER", "User Activity", "Recent documents", "RecentDocs", "0"],
            [first_hive, "NTUSER", "Autoruns", "Run keys", "Run", "an-app"],
        ],
        "20261127125000_RECmd_Batch_Custom_Registry_Output.csv": [
            [second_hive, "NTUSER", "Autoruns", "Run keys", "Run", "another-app"],
            [second_hive, "NTUSER", "Autoruns", "Startup folder", "Shell Folders", "Startup"],
        ],
    }
    for name, rows in sources.items():
        with (evidence / name).open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(headers)
            writer.writerows(rows)
    library = Library(root)
    try:
        case = library.create_case("Registry exports", "", "windows")["id"]
        library.import_source(case, evidence, organization="combined")
    finally:
        library.close()

    with serving(root) as base, browser_page(base, "Registry exports") as page:
        review = page.locator("#recmd-review")
        dialog = page.locator("#recmd-modal")
        review.click()
        dialog.get_by_role("button", name="Group by category → rule → source hive").click()
        page.locator('#body tr[data-group-depth="0"][data-value="Autoruns"]').locator(
            ".group-focus"
        ).click()
        page.locator('#body tr[data-group-depth="1"][data-value="Run keys"]').locator(
            ".group-focus"
        ).click()
        hives = page.locator('#body tr[data-group-depth="2"]')
        hives.first.wait_for()
        assert sorted(hives.evaluate_all("rows => rows.map(row => row.dataset.value)")) == [
            first_hive,
            second_hive,
        ]
        page.click("#grid-group-back")
        page.locator('#body tr[data-group-depth="1"][data-value="Startup folder"]').wait_for()

        review.click()
        dialog.get_by_role("button", name="Group by collected file first").click()
        files = page.locator('#body tr[data-group-depth="0"]')
        files.first.wait_for()
        assert sorted(
            Path(value)
            for value in files.evaluate_all("rows => rows.map(row => row.dataset.value)")
        ) == sorted(evidence / name for name in sources)

        review.click()
        dialog.get_by_role("button", name="Sort by category").click()
        page.wait_for_function("!state.grouped && rowsRequest === null")
        assert page.evaluate("state.rows.map(row => row[state.columns.indexOf('Category')])") == [
            "Autoruns",
            "Autoruns",
            "Autoruns",
            "User Activity",
        ]
        review.click()
        dialog.get_by_role("button", name="Filter by rule").click()
        page.locator("#column-values-list").get_by_text("Run keys", exact=True).click()
        page.click("#column-values-apply")
        page.wait_for_function("state.total === 2 && rowsRequest === null")

        review.click()
        dialog.get_by_role("button", name="Filter by collected file").click()
        page.locator("#column-values-list label").filter(has_text="Custom_Registry").click()
        page.click("#column-values-apply")
        page.wait_for_function("state.total === 1 && rowsRequest === null")
        page.locator("#body td[data-cell]").first.click()
        details = page.locator("#details .evidence-origin")
        batch = details.get_by_text("Custom_Registry.reb", exact=True)
        batch.wait_for()
        assert second_hive in details.inner_text()
        assert "Run keys" in details.inner_text()


def test_continuous_columns_group_parents_and_marks(server):
    title = "Analyst grid review"
    make_case(server, title, review_csv())
    with browser_page(server[0], title) as page:
        assert page.locator("#recmd-review").is_hidden()
        assert not page.locator("#next").is_visible()
        page.eval_on_selector("#gridbody", "box => {box.scrollTop = box.scrollHeight}")
        page.wait_for_function("state.rows.at(-1)?.[1] === '1199' && rowsRequest === null")
        page.wait_for_function("document.querySelectorAll('#body tr[data-row]').length <= 200")
        position = page.locator("#body tr[data-row]").last
        assert position.locator("td[data-cell='0']").inner_text() == "1199"
        page.locator("#gridbody").evaluate("box => {box.scrollTop = 0}")
        page.wait_for_function("state.offset === 0 && rowsRequest === null")
        page.click("#grid-tools")
        hide = page.locator("#grid-hide-empty")
        hide.focus()
        hide.press("ArrowRight")
        hide_in_grid = page.get_by_role("button", name="Hide empty columns in this grid")
        expect(hide_in_grid).to_be_focused()
        hide_in_grid.press("ArrowLeft")
        expect(hide).to_be_focused()
        expect(hide_in_grid).to_be_hidden()
        page.keyboard.press("Escape")
        page.keyboard.press("Control+k")
        page.fill("#palette-input", "hide empty")
        for scope in ["this grid", "this case"]:
            expect(
                page.get_by_role("option", name=f"Hide empty columns in {scope}", exact=False)
            ).to_have_count(1)
        page.get_by_role("option", name="Hide empty columns in this grid", exact=False).click()
        page.locator("#head th[data-column='4']").wait_for(state="hidden")
        command(page, "show-grid-empty-columns")
        page.locator("#head th[data-column='4']").wait_for()
        command(page, "hide-grid-empty-columns")
        page.locator("#head th[data-column='4']").wait_for(state="hidden")
        page.click("#grid-hidden-columns")
        assert page.locator("#columns-hidden-only").is_checked()
        page.locator("#columns-list input[data-col='4']").click()
        page.locator("#columns-modal [data-act='settings-close']").click()
        assert page.locator("#head [data-column='4']").is_visible()

        page.get_by_role("button", name="Values in Verdict").click()
        values = page.locator("#column-values-list")
        values.get_by_text("review: & hold", exact=True).click()
        page.click("#column-values-apply")
        page.wait_for_function("state.total === 600 && rowsRequest === null")
        assert set(page.locator("#body td[data-cell='2']").all_text_contents()) == {
            "review: & hold"
        }

        page.click("#grid-tools")
        page.click('.menu.show [data-act="group-column"]')
        page.locator("#group-levels [data-group-level='1']").check()
        page.locator("#group-levels [data-group-level='2']").check()
        page.locator("#group-modal [data-act='group-apply']").click()
        page.locator("#body tr[data-group-depth='0']").first.locator(".group-focus").click()
        page.locator("#body tr[data-group-depth='1']").first.locator(".group-focus").click()
        page.wait_for_function("state.path.length === 2 && !state.grouped && rowsRequest === null")
        page.click("#grid-group-back")
        page.wait_for_function("state.path.length === 1 && state.grouped && rowsRequest === null")
        page.locator("#body tr[data-group]").first.locator(".group-focus").click()
        mark = page.locator("#body .markcell .cb").first
        mark.click()
        page.get_by_role("button", name="Quick tag for row 1, High").wait_for()
        mark.click(modifiers=["Shift"])
        page.get_by_role("button", name="Quick tag for row 1, High, bookmarked").wait_for()
        assert mark.inner_text() == "H"
        page.get_by_role("button", name="Configure quick tags").click()
        page.fill("#quick-marks-text", "H = High\nV = Verify")
        page.click("#quick-marks-save")
        mark.click()
        page.get_by_role("button", name="Quick tag for row 1, Verify").wait_for()
        command(page, "show-graph", menu="findings")
        page.locator("#graph-nodes").get_by_text("V · Verify", exact=True).click()
        page.locator("#graph-evidence").get_by_role("button", name="Open source row").click()
        page.wait_for_selector("#source-row-modal.show")
        page.locator("#source-row-modal [data-act='settings-close']").click()
        page.click("#workspace-back")
        page.wait_for_function("state.path.length === 2 && !state.grouped && rowsRequest === null")
        assert mark.inner_text() == "V"


def test_an_empty_bookmark_filter_describes_the_view_and_preserves_rows(server):
    title = "Bookmarks-only empty state"
    make_case(server, title, "User\nalice\n")
    with browser_page(server[0], title) as page:
        row = page.get_by_role("cell", name="alice", exact=True)
        row.wait_for()
        toggle = page.get_by_role("button", name="Bookmarks", exact=True)
        toggle.click()
        page.click("#case-bookmark-current-filter")
        empty = page.locator("#grid-empty")
        empty.wait_for()
        assert empty.inner_text() == "No bookmarked rows match this view."
        toggle.click()
        page.click("#case-bookmark-current-filter")
        row.wait_for()


def test_sources_and_family_layout_follow_the_artifact(tmp_path):
    root = tmp_path / "cases"
    library = Library(root)
    try:
        for name in ("First collection", "Later collection"):
            evidence = tmp_path / name
            evidence.mkdir()
            for source in ["one.csv", "two.csv"]:
                (evidence / source).write_text("Host,Detail\nPC-1,record in " + source + "\n")
            identifier = library.create_case(name, "", "windows")["id"]
            library.import_source(identifier, evidence, organization="artifacts")
    finally:
        library.close()
    with serving(root) as base, browser_page(base, "First collection") as page:
        assert page.locator(".grid-preferences.first-visit").is_visible()
        page.locator(".grid-preferences").click()
        page.get_by_text("Detail", exact=True).last.wait_for()
        checkbox = page.locator(
            "#columns-list label:has([data-column-label]:text-is('Detail')) input[data-col]"
        )
        checkbox.uncheck()
        page.click("#family-save")
        page.locator("#columns-modal [data-act='settings-close']").click()
        page.locator("#tree [data-analysis]").first.click(button="right")
        page.click("#tree-expose-sources")
        page.get_by_role("button", name="two.csv 1").click()
        page.wait_for_function("state.total === 1 && rowsRequest === null")
        page.locator("#body tr[data-row] td[data-cell]").first.click()
        assert "two.csv" in page.locator("#details .evidence-origin").inner_text()
        page.click("#tab-cases")
        page.get_by_text("Later collection", exact=True).dblclick()
        page.wait_for_function("state.openCase.name === 'Later collection' && rowsRequest === null")
        detail = page.evaluate("state.columns.indexOf('Detail')")
        assert page.locator(f"#head [data-column='{detail}']").count() == 0
        assert not page.locator(".grid-preferences.first-visit").count()


def test_scoped_search_and_lnk_timeline(server):
    name = "Shortcut clock"
    base = server[0]
    identifier = make_case(
        server,
        name,
        "SourceFile,SourceCreated,SourceModified,SourceAccessed,TargetCreated,TargetModified,TargetAccessed,Host\n"
        "demo.lnk,2026-11-02T08:00:00Z,2026-11-03T09:00:00Z,,2026-11-01T07:00:00Z,,,PC-LINK\n",
    )
    other = make_case(server, "Search other case", "Name,Host\nBoundaryCaseNeedle,PC2\n")
    with browser_page(base, name) as page:
        page.locator("#body tr[data-row] td[data-cell]").first.click()
        dates = page.locator("#details .lnk-dates")
        assert "Target creation" in dates.inner_text()
        dates.locator("tr").filter(has_text="Target creation").get_by_role("button").click()
        page.wait_for_function("timelineState.payload?.rows[0]?.[3] === '2026-11-01T07:00:00Z'")
        page.click("#timeline-group")
        page.locator("#table-group-levels input[value='analysis']").check()
        page.locator("#table-group-levels input[value='day']").check()
        page.click("#table-group-apply")
        page.locator("[data-timeline-group][data-group-depth='0']").first.click()
        page.locator("[data-timeline-group][data-group-depth='1']").first.click()
        page.wait_for_selector("#timeline-rows [data-tl-row]")
        page.get_by_role("button", name="All groups", exact=True).click()
        page.wait_for_function(
            "timelineGrouping.path.length === 0 && timelineState.payload.groups?.length === 1"
        )
        page.click("#workspace-back")
        page.select_option("#search-scope", "library")
        page.fill("#search", "BoundaryCaseNeedle")
        page.click("#search-submit")
        page.locator("#global-results h4").get_by_text("Search other case", exact=True).wait_for()
        page.select_option("#global-scope", "case")
        page.click('[data-act="global-run"]')
        page.wait_for_function(
            "document.getElementById('global-summary').textContent.startsWith('0 hit')"
        )
        assert page.locator("#global-results [data-review-row]").count() == 0
        page.select_option("#global-scope", "library")
        page.click('[data-act="global-run"]')
        page.locator(f"#global-results [data-review-case='{other}'][data-review-row]").click()
        page.wait_for_selector("#source-row-modal :text-is('BoundaryCaseNeedle')")
        assert page.evaluate("state.openCase.id") == other
    response = httpx.get(f"{base}/api/cases/{identifier}/timeline", params={"groups": "day"})
    assert response.status_code == 200
    assert response.json()["groups"] == [["2026-11-03", 1]]


def test_page_search_matches_and_resume_the_investigation(server):
    name = "Review to resume"
    identifier = make_case(
        server, name, "Host,Activity\n" + "".join(f"LAB{n},Repeated\n" for n in range(19))
    )
    base = f"{server[0]}/api/cases/{identifier}"
    httpx.post(
        base + "/tracking/events",
        json={"analysis": 0, "row": 1, "description": "Review this activity", "verdict": "open"},
    ).raise_for_status()
    httpx.post(
        base + "/tracking/events",
        json={"analysis": 0, "row": 2, "description": "Already confirmed", "verdict": "confirmed"},
    ).raise_for_status()
    with browser_page(server[0], name) as page:
        command(page, "resume-investigation")
        summary = page.locator("#resume-investigation-modal")
        summary.get_by_role("button", name="Open last analysis", exact=False).wait_for()
        summary.get_by_role("button", name="Review this activity", exact=False).click()
        assert page.locator("#track-description").input_value() == "Review this activity"
        page.keyboard.press("Escape")
        command(page, "resume-investigation")
        assert summary.get_by_role("button", name="Already confirmed", exact=False).count() == 0
        summary.get_by_role("button", name="Open last analysis", exact=False).click()
        page.select_option("#search-scope", "case")
        page.fill("#search", "Repeated")
        page.click("#search-submit")
        results = page.locator("#global-results")
        results.get_by_text("1–8 of 19").wait_for()
        results.get_by_role("button", name="Next").click()
        results.get_by_text("9–16 of 19").wait_for()
        results.get_by_role("button", name="Next").click()
        results.get_by_text("17–19 of 19").wait_for()
        results.get_by_role("button", name="Previous").click()
        results.get_by_text("9–16 of 19").wait_for()
        results.get_by_role("button", name="Row 9", exact=False).click()
        page.locator("#source-row-modal").get_by_text("LAB8", exact=True).wait_for()


def test_timeline_assumes_a_source_zone_only_for_dates_without_offsets(server):
    name = "Source clock"
    identifier = make_case(
        server,
        name,
        "Timestamp,Host\n"
        "2026-01-02 09:00:00.123456789,LAB1\n"
        "2026-07-02 09:00:00,LAB2\n"
        "2026-01-02T09:00:00+02:00,LAB3\n",
    )
    with browser_page(server[0], name) as page:
        page.click("#tab-timeline")
        page.get_by_text("Source clocks", exact=True).click()
        page.get_by_text("2 without a source offset · using UTC", exact=False).wait_for()
        zone = page.locator("[data-timeline-zone='0']")
        zone.fill("Europe/Paris")
        zone.press("Tab")
        page.get_by_text("2 without a source offset · using Europe/Paris", exact=False).wait_for()
        assert (
            "2026-01-02 08:00:00" in page.locator("#timeline-rows [data-tl-row='1']").inner_text()
        )
        assert (
            "2026-07-02 07:00:00" in page.locator("#timeline-rows [data-tl-row='2']").inner_text()
        )
        assert (
            "2026-01-02 07:00:00" in page.locator("#timeline-rows [data-tl-row='3']").inner_text()
        )
        command(page, "close-case")
        page.click("#tab-cases")
        page.get_by_role("cell", name=name, exact=True).dblclick()
        page.click("#tab-timeline")
        page.get_by_text("Source clocks", exact=True).click()
        page.get_by_text("2 without a source offset · using Europe/Paris", exact=False).wait_for()
    response = httpx.get(
        f"{server[0]}/api/cases/{identifier}/timeline/export",
        params={"dates": '{"0":{"column":"auto","timezone":"Europe/Paris"}}'},
    )
    response.raise_for_status()
    rows = list(csv.DictReader(response.content.decode("utf-8-sig").splitlines()))
    assert rows[0]["Assumed_source_timezone"] == ""
    assert rows[1]["Date_UTC"] == "2026-01-02 08:00:00.123456789 UTC"
    assert rows[1]["Assumed_source_timezone"] == "Europe/Paris"


def test_expand_two_group_branches_inline_and_collapse_one(server):
    name = "Independent group branches"
    make_case(server, name, "Channel,Provider,Message\nSecurity,Audit,first\nSystem,Disk,second\n")
    with browser_page(server[0], name) as page:
        command(page, "group-column", menu="grid")
        for label in ("Channel", "Provider"):
            page.locator("#group-levels").get_by_role("checkbox", name=label, exact=True).check()
        page.click("#group-modal [data-act='group-apply']")
        body = page.locator("#body")
        for label in ("Security", "System", "Audit", "Disk"):
            body.get_by_role("button", name=f"Expand {label}", exact=True).click(timeout=4000)
            body.get_by_role("button", name=f"Collapse {label}", exact=True).wait_for()
        assert body.locator("tr[data-row]").count() == 2
        body.get_by_role("button", name="Collapse Security", exact=True).click()
        body.get_by_role("button", name="Expand Security", exact=True).wait_for()
        assert body.get_by_role("button", name="Collapse System", exact=True).is_visible()
        assert body.locator("tr[data-row]").count() == 1
        assert "second" in body.locator("tr[data-row]").inner_text()
        page.wait_for_function("rowsRequest === null")
        assert page.locator(":focus").get_attribute("aria-label") == "Expand Security"
        page.keyboard.press("Control+m")
        body.get_by_role("button", name="Collapse Security", exact=True).wait_for()
        body.get_by_role("button", name="Collapse System", exact=True).click()
        body.get_by_role("button", name="Expand System", exact=True).wait_for()
        assert "first" in body.locator("tr[data-row]").inner_text()
        page.keyboard.press("Control+k")
        page.wait_for_function("document.querySelectorAll('#body tr[data-row]').length === 0")
        assert body.get_by_role("button", name="Expand Security", exact=True).is_visible()
        assert body.get_by_role("button", name="Expand System", exact=True).is_visible()


def test_focused_disclosure_preserves_other_branches_and_allows_stacked_drag(server):
    name = "Focus and stacked column drag"
    make_case(server, name, "Channel,Provider\nSecurity,Audit\nSystem,Disk\n")
    with browser_page(server[0], name) as page:
        head = page.locator("#head")
        bar = page.locator("#groupbar")
        head.get_by_role("columnheader", name="Channel", exact=False).first.drag_to(bar)
        body = page.locator("#body")
        body.get_by_role("button", name="Expand Security", exact=True).wait_for()
        head.get_by_role("columnheader", name="Provider", exact=False).first.drag_to(
            bar, timeout=4000
        )
        page.wait_for_function("state.groups.length === 2 && rowsRequest === null")
        for open_all in (False, True):
            body.get_by_role("button", name="Expand Security", exact=True).focus()
            if open_all:
                page.keyboard.press("Control+m")
                body.get_by_role("button", name="Collapse System", exact=True).click()
                body.get_by_role("button", name="Expand System", exact=True).wait_for()
            else:
                body.get_by_role("button", name="Expand Security", exact=True).click()
                body.get_by_role("button", name="Expand Audit", exact=True).click()
                body.get_by_role("button", name="Collapse Audit", exact=True).wait_for()
            body.get_by_role("button", name="Focus Security", exact=True).click()
            body.get_by_role("button", name="Expand Audit", exact=True).click()
            body.get_by_role("button", name="Collapse Audit", exact=True).wait_for()
            assert body.get_by_role("button", name="Expand System", exact=True).is_visible()
            assert body.locator("tr[data-row]").count() == 1
            page.keyboard.press("Control+k")
            body.get_by_role("button", name="Expand Security", exact=True).wait_for()


def test_long_branch_selection_and_last_collapsed_page(server):
    title = "Group header pagination"
    identifier = make_case(
        server, title, "Channel,Event\n" + "".join(f"g{i},{i}\n" for i in range(101))
    )
    url = f"{server[0]}/api/cases/{identifier}/analyses/0/rows"
    options = {"group": 0, "limit": 100, "offset": 200, "footer_mode": "always"}
    long_paths = [["g0"], *[["long path " * 25 + str(i)] for i in range(100)]]
    opened = httpx.post(url, params=options, json=long_paths)
    assert opened.status_code == 200, opened.text
    assert opened.json()["page_total"] == 203
    collapsed = httpx.post(url, params=options, json=[]).json()
    assert collapsed["page_total"] == 202 and len(collapsed["outline"]) == 2
    options["footer_mode"] = "hidden"
    root = httpx.get(url, params=options).json()
    assert root["offset"] == 100 and len(root["rows"]) == 1
    invalid = httpx.post(url, params=options, json=[["g0", "extra"]])
    assert invalid.status_code == 400 and invalid.json()["detail"] == invalid.json()["error"]
