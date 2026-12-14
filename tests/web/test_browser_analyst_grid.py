"""Analyst actions on the grid use the original evidence row and the current view."""

import httpx
import pytest
from _audit import command
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect

from fireblade.core.investigations import InvestigationLibrary


def test_case_bookmarks_open_the_original_row_after_paging_and_layout_change(server):
    base, root, evidence = server
    name = "Review bookmarks from two files"
    identifier = InvestigationLibrary(root).create(name, "", "windows")["id"]
    folder = evidence / identifier
    folder.mkdir()
    (folder / "alpha.csv").write_text("Event,Host\n" + "first,WK-A\n" * 250)
    (folder / "bravo.csv").write_text("Event,Host\nsecond,WK-B\n")
    api = f"{base}/api/cases/{identifier}"
    job = httpx.post(api + "/import-jobs", data={"source": str(folder), "organization": "files"})
    for _ in range(240):
        progress = httpx.get(f"{base}/api/import-jobs/{job.json()['job']}").json()
        if progress["status"] == "complete":
            break
    assert progress["status"] == "complete", progress
    analyses = httpx.get(api).json()["analyses"]
    alpha, bravo = sorted(analyses, key=lambda a: a["source"])
    for entry, row, note in [(alpha, 248, "Review A"), (bravo, 1, "Review B")]:
        result = httpx.post(
            api + f"/analyses/{entry['index']}/bookmark", json={"row_id": row, "note": note}
        )
        assert result.is_success, result.text

    with browser_page(base, name) as page:
        page.get_by_role("button", name="Bookmarks", exact=True).click(timeout=2500)
        bookmarks = page.get_by_role("dialog", name="Case bookmarks")
        scope = bookmarks.get_by_role("combobox", name="Bookmark scope")
        expect(scope).to_have_value("case")
        scope.select_option("current")
        expect(bookmarks.get_by_role("row")).to_have_count(
            2
        )  # header plus the active grid's bookmark
        scope.select_option("case")
        bookmarks.get_by_role("searchbox", name="Filter bookmarked evidence").fill("WK-B")
        bookmarks.get_by_role("button", name="Apply filters").click()
        expect(bookmarks.get_by_role("row").filter(has_text="Review B")).to_be_visible()
        expect(bookmarks.get_by_role("row").filter(has_text="Review A")).to_have_count(0)
        bookmarks.get_by_role("row").filter(has_text="Review B").get_by_role(
            "button", name="Edit bookmark note"
        ).click()
        bookmarks.get_by_role("textbox", name="Edit bookmark note").fill("Reviewed B directly")
        bookmarks.get_by_role("button", name="Save bookmark note").click()
        expect(bookmarks.get_by_role("row").filter(has_text="Reviewed B directly")).to_be_visible()
        bookmarks.get_by_role("row").filter(has_text="Reviewed B directly").get_by_role(
            "button", name="Open in analysis"
        ).click()
        expect(page.locator("#body tr.sel")).to_contain_text("WK-B")
        page.get_by_role("button", name="Bookmarks", exact=True).click()
        expect(bookmarks.get_by_role("searchbox", name="Filter bookmarked evidence")).to_have_value(
            "WK-B"
        )
        expect(bookmarks.get_by_role("row").filter(has_text="Reviewed B directly")).to_be_visible()
        bookmarks.get_by_role("searchbox", name="Filter bookmarked evidence").fill("")
        bookmarks.get_by_role("button", name="Apply filters").click()
        expect(bookmarks.get_by_role("row").filter(has_text="Review A")).to_be_visible()
        bookmarked_row = bookmarks.get_by_role("row").filter(has_text="Review A")
        expect(bookmarked_row).to_contain_text("alpha.csv")
        expect(bookmarks.get_by_role("row").filter(has_text="Reviewed B directly")).to_contain_text(
            "bravo.csv"
        )
        bookmarked_row.get_by_role("button", name="Open in analysis").click()
        selected = page.locator("#body tr.sel")
        expect(selected).to_have_attribute("data-row", "248")
        expect(selected).to_contain_text("WK-A")
        page.select_option("#import-layout", "combined")
        page.wait_for_function("state.openCase?.layout === 'combined' && rowsRequest === null")
        page.get_by_role("button", name="Bookmarks", exact=True).click()
        bookmarks.get_by_role("row").filter(has_text="Reviewed B directly").get_by_role(
            "button", name="Open in analysis"
        ).click()
        expect(selected).to_contain_text("WK-B")
        note = selected.get_by_role("button", name="Edit row note")
        note.click()
        page.get_by_role("textbox", name="Bookmark note", exact=True).fill(
            "Reviewed in combined layout"
        )
        page.get_by_role("button", name="Save note", exact=True).click()
        expect(note).to_have_text("Reviewed in combined layout")
        page.select_option("#import-layout", "files")
        page.wait_for_function("state.openCase?.layout === 'files' && rowsRequest === null")
        page.get_by_role("button", name="Bookmarks", exact=True).click()
        expect(
            bookmarks.get_by_role("row").filter(has_text="Reviewed in combined layout")
        ).to_contain_text("bravo.csv")
        expect(bookmarks.get_by_role("row").filter(has_text="Review A")).to_contain_text(
            "alpha.csv"
        )


def test_row_note_column_is_next_to_quick_tag_and_editable_with_details_closed(page):
    expect(page.locator("#head tr").first.locator("th").nth(1)).to_have_text("Note", timeout=2500)
    row = page.locator("#body tr[data-row='1']")
    page.click("#details-toggle")
    note = row.locator("td").nth(1).get_by_role("button", name="Edit row note")
    note.click()
    page.get_by_role("textbox", name="Bookmark note", exact=True).fill("Reviewed\nSecond line")
    page.get_by_role("button", name="Save note", exact=True).click()
    expect(note).to_have_text("Reviewed\nSecond line")
    page.click("#clear")
    expect(note).to_have_text("Reviewed\nSecond line")
    note.click()
    page.get_by_role("button", name="Clear note", exact=True).click()
    expect(row.locator(".markcell .marked")).to_be_visible()
    expect(note).not_to_contain_text("Reviewed")


def test_add_indicator_accepts_a_domain_and_keeps_each_source(server):
    base = server[0]
    # Use the same non-IP evidence value on two rows.
    name = "Indicators from cell values"
    case_id = make_case(
        server, name, "Host,Value\nWK-1,Example[.]org\nWK-2,example.org\nWK-3,unstructured words\n"
    )
    with browser_page(base, name) as grid:
        for index in (1, 2):
            grid.locator(f"#body tr[data-row='{index}'] [data-cell='1']").click(button="right")
            grid.get_by_role("button", name="Add as indicator", exact=True).click(timeout=2500)
            expect(grid.locator("#status")).to_contain_text("example.org")
        grid.locator("#body tr[data-row='1'] [data-cell='1']").click()
        command(grid, "track-indicator", menu="edit")
        expect(grid.locator("#status")).to_contain_text("example.org")
        grid.locator("#body tr[data-row='3'] [data-cell='1']").click(button="right")
        grid.get_by_role("button", name="Add as indicator", exact=True).click()
        expect(grid.locator("#status.err")).to_contain_text("indicator")
        grid.click("#tab-actions")
        grid.click('[data-sub="indicators"]')
        expect(grid.locator("#indicator-rows tr")).to_have_count(1)
        expect(grid.locator("#indicator-rows")).to_contain_text("example.org")
    from fireblade.core import case_workspace

    saved = case_workspace.load(InvestigationLibrary(server[1]).folder(case_id))["iocs"]
    assert [(ioc["kind"], ioc["value"]) for ioc in saved] == [("domain", "example.org")]
    assert [(o["line"], o["machine"], o["column"]) for o in saved[0]["observations"]] == [
        (1, "WK-1", "Value"),
        (2, "WK-2", "Value"),
    ]


def test_hide_empty_tracks_filters_and_group_scope_without_unhiding_manual_columns(server):
    name = "View-specific empty columns"
    identifier = make_case(server, name, "Kind,Early,Late,Private\na,seen,,x\nb,,found,y\n")
    with browser_page(server[0], name) as page:
        page.get_by_role("button", name="Sort by Private", exact=True).click(button="right")
        page.locator('#row-menu [data-act="hide-column"]').click()
        scan = f"{server[0]}/api/cases/{identifier}/analyses/0/empty-columns"
        held = []
        page.route(scan, lambda route: held.append(route), times=1)
        page.click("#grid-tools")
        with page.expect_request(scan):
            page.click("#grid-hide-empty")
        kind = page.get_by_role("textbox", name="Filter Kind", exact=True)
        kind.click()
        # The initial scan redraws the headers between focusing the field and typing.
        route = held.pop()
        route.fulfill(response=route.fetch())
        expect(page.locator("#grid-hide-empty")).to_be_enabled()
        page.keyboard.insert_text("a")
        expect(page.get_by_role("button", name="Sort by Late", exact=True)).to_have_count(
            0, timeout=3000
        )
        expect(page.get_by_role("button", name="Sort by Early", exact=True)).to_be_visible()
        page.click("#clear")
        expect(page.get_by_role("button", name="Sort by Late", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Sort by Private", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Sort by Kind", exact=True).click(button="right")
        page.locator('#row-menu [data-act="group-by-column"]').click()
        page.get_by_role("button", name="Focus b", exact=True).click()
        expect(page.get_by_role("button", name="Sort by Early", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="Sort by Late", exact=True)).to_be_visible()
        page.click("#group-clear")
        expect(page.get_by_role("button", name="Sort by Early", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Sort by Private", exact=True)).to_have_count(0)


def test_a_superseded_empty_column_scan_cannot_disable_the_current_filtered_view(server):
    name = "Empty columns after a slow scan"
    identifier = make_case(server, name, "Kind,Early,Late\na,seen,\nb,,found\n")
    with browser_page(server[0], name) as page:
        scan = f"{server[0]}/api/cases/{identifier}/analyses/0/empty-columns"
        held = []
        page.route(scan, lambda route: held.append(route), times=1)
        page.click("#grid-tools")
        with page.expect_request(scan):
            page.click("#grid-hide-empty")
        kind = page.get_by_role("textbox", name="Filter Kind", exact=True)
        kind.fill("a")
        expect(page.get_by_role("button", name="Sort by Late", exact=True)).to_have_count(0)
        # Only the original, unfiltered request fails after the current scan succeeds.
        held.pop().fulfill(status=503, json={"detail": "Earlier scan unavailable"})
        expect(page.locator("#grid-hide-empty")).to_be_enabled()
        kind.fill("b")
        expect(page.get_by_role("button", name="Sort by Early", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="Sort by Late", exact=True)).to_be_visible()


def test_filter_refresh_preserves_the_live_edit_and_respects_new_keyboard_focus(server):
    name = "Keep editing across header refresh"
    identifier = make_case(server, name, "Kind,Host\nalpha,right\nbeta,left\nalphabeta,right\n")
    with browser_page(server[0], name) as page:
        rows = f"{server[0]}/api/cases/{identifier}/analyses/0/rows?**filter=**"
        held = []
        page.route(rows, lambda route: held.append(route), times=2)
        kind = page.get_by_role("textbox", name="Filter Kind", exact=True)
        host = page.get_by_role("textbox", name="Filter Host", exact=True)
        with page.expect_request(rows):
            kind.fill("=alpha")
        kind.press("ControlOrMeta+a")
        route = held.pop()
        route.fulfill(response=route.fetch())
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        expect(kind).to_be_focused()
        expect(kind).to_have_value("=alpha")
        assert kind.evaluate("node => [node.selectionStart, node.selectionEnd]") == [0, 6]

        with page.expect_request(rows):
            page.keyboard.insert_text("=beta")
        host.click()
        route = held.pop()
        route.fulfill(response=route.fetch())
        expect(page.locator("#body tr[data-row]")).to_contain_text("beta")
        expect(host).to_be_focused()
        page.keyboard.insert_text("absent")
        expect(host).to_have_value("absent")
        expect(page.locator("#body tr[data-row]")).to_have_count(0)


def test_drag_headers_and_pin_keeps_header_filter_and_value_at_viewport_edge(server):
    name = "Move and freeze grid columns"
    make_case(
        server,
        name,
        ",".join(f"Field{i}" for i in range(25))
        + "\n"
        + ",".join(f"value{i}" for i in range(25))
        + "\n",
    )
    with browser_page(server[0], name) as page:
        fields = page.locator("#head th[data-column]")
        header = page.locator("#head th[data-column='3']")
        target = page.locator("#head th[data-column='1']")
        header.drag_to(target, target_position={"x": 8, "y": 8})
        expect(fields.nth(1)).to_have_attribute("data-column", "3", timeout=2500)
        # Freeze a column still further right and check physical positions, including its values.
        pin = page.locator("#head th[data-column='7']")
        pin.click(button="right")
        page.locator('#row-menu [data-act="pin-column"]').click()
        page.locator("#gridbody").evaluate("box => { box.scrollLeft = 0 }")
        expect(page.locator("#head th.pinned-left[data-column='7']")).to_be_visible()
        before = pin.bounding_box()["x"]
        page.locator("#gridbody").evaluate("box => { box.scrollLeft = box.scrollWidth }")
        assert page.locator("#gridbody").evaluate("box => box.scrollLeft") > 500
        expect(page.locator("#head th[data-column='25']")).to_be_visible()
        expect(page.locator("#body [data-cell='6']")).to_have_text("value6")
        # Measure one render of the projected grid. The server can replace its
        # DOM between a locator's visibility check and a separate bounding box read.
        positions = page.locator("#grid").evaluate(
            "(grid, selectors) => selectors.map(selector =>"
            " grid.querySelector(selector)?.getBoundingClientRect().x)",
            [
                "#head th[data-column='7']",
                "#head th[data-filter-column='7']",
                "#body [data-cell='6']",
            ],
        )
        assert positions == pytest.approx([before, before, before], abs=1)


def _start_header_drag(page, header):
    box = header.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 12, y - 2, steps=6)


def test_dragging_a_data_column_to_the_screen_top_hides_and_restores_it(server):
    name = "Hide a source column at the top"
    identifier = make_case(server, name, "Host,Details\nWK-1,alpha\nWK-2,beta\n")
    with browser_page(server[0], name) as page:
        details = page.locator("#head th[data-column='2']")
        details.click(button="right")
        page.locator('#row-menu [data-act="pin-column"]').click()
        host = page.get_by_role("textbox", name="Filter Host", exact=True)
        host.fill("WK-2")
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        target = page.get_by_role("region", name="Hide column", exact=True)
        expect(target).to_be_hidden()
        _start_header_drag(page, details)
        expect(target).to_be_visible(timeout=2000)
        expect(target).to_contain_text("Details")
        bounds = target.bounding_box()
        assert bounds["y"] == pytest.approx(0, abs=1)
        assert bounds["width"] == pytest.approx(page.viewport_size["width"], abs=1)
        with page.expect_response(
            lambda response: response.url.endswith("/display")
            and response.request.method == "POST"
            and 2 in response.request.post_data_json["hidden"]
        ):
            page.mouse.move(8, 2, steps=12)
            page.mouse.up()
        expect(target).to_be_hidden()
        expect(details).to_have_count(0)
        expect(page.locator("#body [data-cell='1']")).to_have_count(0)
        expect(host).to_have_value("WK-2")
        expect(page.locator("#body tr[data-row]")).to_contain_text("WK-2")
        saved = page.request.get(f"{server[0]}/api/cases/{identifier}/analyses/0/display").json()
        assert saved["hidden"] == [2]
        assert saved["pinned"] == [1]

        hidden = page.get_by_role("button", name="Hidden columns (1)")
        hidden.press("Enter")
        page.locator("#columns-list [data-col='2']").press("Space")
        page.locator("#columns-modal").get_by_role("button", name="Close", exact=True).press(
            "Enter"
        )
        expect(details).to_be_visible()
        expect(page.locator("#head th.pinned-left[data-column='2']")).to_be_visible()
        expect(page.locator("#body [data-cell='1']")).to_have_text("beta")
        page.get_by_role("button", name="Values in Details").press("Enter")
        page.get_by_role("button", name="Hide column in this grid", exact=True).press("Enter")
        expect(hidden).to_be_focused()


def test_top_drop_excludes_utility_headers_and_keeps_canceled_or_grouped_drags_distinct(server):
    name = "Drop targets for source columns"
    make_case(server, name, "Kind,Source\na,first\nb,second\n")
    with browser_page(server[0], name, width=390) as page:
        target = page.get_by_role("region", name="Hide column", exact=True)
        source = page.locator("#head th[data-column='2']")
        _start_header_drag(page, source)
        expect(target).to_be_visible(timeout=2000)
        page.keyboard.press("Escape")
        page.mouse.up()
        expect(target).to_be_hidden()
        expect(source).to_be_visible()

        _start_header_drag(page, page.locator("#head th[data-bookmark-group]"))
        expect(target).to_be_hidden()
        page.mouse.move(8, 2, steps=10)
        page.mouse.up()
        expect(page.get_by_role("button", name="Hidden columns", exact=False)).to_be_hidden()
        kind = page.locator("#head th[data-column='1']")
        kind.drag_to(page.locator("#groupbar"))
        expect(target).to_be_hidden()
        group_source = page.locator("#head [data-group-field='1']")
        _start_header_drag(page, group_source)
        expect(target).to_be_visible()
        page.mouse.move(page.viewport_size["width"] - 8, 2, steps=12)
        page.mouse.up()
        expect(target).to_be_hidden()
        expect(group_source).to_have_count(0)
        expect(page.get_by_role("button", name="Focus a", exact=True)).to_be_visible()
        page.click("#group-clear")
        expect(source).to_have_count(0)
        expect(kind).to_be_visible()
