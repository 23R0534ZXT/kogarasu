"""The Timeline & correlations tab, control by control, on a case of three sources: seven hundred
dated events, a second dated source, and an inventory that holds no date at all.

Skipped without Playwright and a Chromium; never failed for lack of them.
"""

import re

import pytest
from _audit import command, status
from conftest import make_case

EVENTS = 700


def test_opening_a_built_timeline_only_reads_it_until_rebuild_is_clicked(server):
    import httpx
    from _browser import browser_page
    from playwright.sync_api import expect

    name = "Previously built timeline"
    case = make_case(server, name, "Timestamp,Description\n2026-07-02T00:00:00Z,Event\n")
    endpoint = f"{server[0]}/api/cases/{case}"
    assert httpx.get(f"{endpoint}/timeline").raise_for_status().json()["count"] == 1
    with browser_page(server[0], name) as page:
        jobs = []

        def timeline_task(request):
            return request.method == "POST" and request.url == f"{endpoint}/tasks"

        page.on("request", lambda request: jobs.append(request) if timeline_task(request) else None)
        page.click("#tab-timeline")
        timeline_row = page.locator("#timeline-rows tr[data-tl-row]")
        expect(timeline_row).to_have_count(1)
        page.click("#tab-analyses")
        page.click("#tab-timeline")
        expect(timeline_row).to_be_visible()
        assert not jobs
        with page.expect_request(timeline_task) as started:
            page.click("#timeline-build")
        assert started.value.post_data_json["params"]["rebuild"] is True
        expect(page.locator("#import-progress-modal")).to_be_hidden()
        expect(timeline_row).to_be_visible()


def test_timeline_uses_the_native_grid_and_preserves_a_source_pivot(timeline):
    from playwright.sync_api import expect

    page = timeline
    page.get_by_role("button", name="Analyses grid", exact=True).click()
    grid = page.locator("#timeline-native-grid")
    expect(grid.get_by_role("button", name="Sort by Date UTC", exact=True)).to_be_visible(
        timeout=15000
    )
    expect(page.locator("#timeline-classic-grid")).to_be_hidden()
    expect(page.locator("#timeline-hist")).to_be_visible()
    grid.get_by_role("textbox", name="Filter Summary", exact=True).fill("b.example")
    expect(grid.locator("#body tr[data-row]")).to_have_count(1)
    expect(grid.locator("#body")).to_contain_text("http://b.example/")
    grid.locator("#body").get_by_role("button", name="Open source row").click()
    expect(page.locator("#source-row-modal")).to_be_visible()
    expect(page.locator("#source-row-list")).to_contain_text("http://b.example/")


def _events():
    lines = ["Time,User,SourceIp"]
    for i in range(EVENTS):
        day = 1 + i // 140
        lines.append(
            f"2026-11-{day:02d}T{(i * 7) % 24:02d}:{(i * 13) % 60:02d}:00Z,{['alice', 'bob', 'carol'][i % 3]},10.0.0.{i % 5}"
        )
    return "\n".join(lines) + "\n"


@pytest.fixture()
def timeline(server, request):
    """Three analyses in one case, the timeline tab built and showing everything."""
    import time

    import httpx
    from _browser import browser_page
    from playwright.sync_api import expect

    base, root, evidence = server
    name = "Timeline " + request.node.name[:40]
    identifier = make_case(server, name, _events())
    folder = evidence / identifier
    (folder / "proxy.csv").write_text(
        "Date,Url\n2026-11-02T08:00:00Z,http://a.example/\n2026-11-03T09:00:00Z,http://b.example/\n"
    )
    (folder / "inventory.csv").write_text("Name,Owner\nlaptop-1,alice\nlaptop-2,bob\n")
    for extra in ("proxy.csv", "inventory.csv"):
        job = httpx.post(
            f"{base}/api/cases/{identifier}/import-jobs",
            data={"source": str(folder / extra), "organization": "files"},
            timeout=60,
        ).json()["job"]
        for _ in range(240):
            if httpx.get(f"{base}/api/import-jobs/{job}").json().get("status") != "running":
                break
            time.sleep(0.2)
    with browser_page(base, name) as page:
        page.click("#tab-timeline")
        page.click("#timeline-build")
        try:
            expect(page.locator("#timeline-info")).to_contain_text("/ 704 event(s)", timeout=60000)
            page.wait_for_function(
                "!timelineState.loading && document.getElementById('background-jobs').hidden",
                timeout=60000,
            )
        except Exception as exc:  # noqa: BLE001 - say what the page showed instead
            raise AssertionError(
                "timeline info: " + page.inner_text("#timeline-info") + " | " + status(page)
            ) from exc
        yield page


def _info(page):
    return page.inner_text("#timeline-info")


def _first_row(page):
    return page.locator("#timeline-rows tr").first.inner_text()


def _count(page):
    return int(re.search(r"/\s*(\d+)\s*event", _info(page)).group(1))


def test_timeline_scroll_mounts_a_bounded_window_in_both_directions(timeline):
    page = timeline
    rows = page.locator("#timeline-rows tr[data-tl-row]")
    body = page.locator("#timeline-body")
    assert page.get_by_role("button", name="Previous", exact=True).count() == 0
    assert page.get_by_role("button", name="Next", exact=True).count() == 0
    first = rows.first.inner_text()
    assert rows.count() == 250
    boundary = rows.last
    boundary_key = boundary.get_attribute("data-tl-row")
    boundary.scroll_into_view_if_needed()
    page.wait_for_function(
        "document.getElementById('timeline-info').innerText.match(/^([2-9]|[1-9]\\d+)–/)"
    )
    assert rows.count() <= 250
    assert page.locator(f'#timeline-rows [data-tl-row="{boundary_key}"]').count() >= 1
    body.evaluate("box => { box.scrollTop = box.scrollHeight; }")
    rows.last.get_by_text("laptop-2", exact=False).wait_for()
    assert _count(page) == 704
    assert rows.count() <= 250
    body.evaluate("box => { box.scrollTop = 0; }")
    page.wait_for_function("document.getElementById('timeline-info').innerText.startsWith('1–250')")
    assert rows.first.inner_text() == first


def test_timeline_grouping_shows_levels_counts_and_a_path_to_exact_events(timeline):
    page = timeline
    page.get_by_role("button", name="Group by…", exact=True).click()
    page.locator("#table-group-levels input[value='analysis']").check()
    page.locator("#table-group-levels input[value='day']").check()
    page.click("#table-group-apply")
    chips = page.locator("#timeline-group-chips")
    assert chips.get_by_text("Analysis", exact=True).is_visible()
    assert chips.get_by_text("UTC day", exact=True).is_visible()
    source = page.locator("#timeline-rows tr", has_text="events.csv")
    source.get_by_text("700", exact=True).wait_for()
    source.get_by_role("button").click()
    day = page.locator("#timeline-rows tr", has_text="2026-11-01")
    day.get_by_text("140", exact=True).wait_for()
    day.get_by_role("button").click()
    page.locator("#timeline-rows [data-grid-record]").first.wait_for()
    assert _count(page) == 140
    page.get_by_role("button", name="All groups", exact=True).click()
    source.get_by_text("700", exact=True).wait_for()
    chips.get_by_role("button", name="Remove UTC day grouping").click()
    assert not chips.get_by_text("UTC day", exact=True).count()
    page.get_by_role("button", name="Clear grouping", exact=True).click()
    page.locator("#timeline-rows [data-grid-record]").first.wait_for()
    assert _count(page) == 704


def test_timeline_column_filters_and_sort_use_all_events_and_export_the_same_selection(timeline):
    page = timeline
    page.get_by_role("textbox", name="Filter Analysis", exact=True).fill("proxy.csv")
    page.get_by_role("textbox", name="Filter Analysis", exact=True).press("Enter")
    page.wait_for_function(
        "document.getElementById('timeline-info').innerText.includes('/ 2 event')"
    )
    rows = page.locator("#timeline-rows tr[data-tl-row]")
    assert "2026-11-02" in rows.first.inner_text()
    page.get_by_role("button", name="Sort by Date UTC", exact=True).click()
    rows.first.get_by_text("2026-11-03 09:00:00Z", exact=False).wait_for()
    page.get_by_role("textbox", name="Filter Summary", exact=True).fill("a.example")
    page.get_by_role("textbox", name="Filter Summary", exact=True).press("Enter")
    page.wait_for_function(
        "document.getElementById('timeline-info').innerText.includes('/ 1 event')"
    )
    assert page.get_by_text("Analysis: proxy.csv", exact=True).is_visible()
    assert page.get_by_text("Summary: a.example", exact=True).is_visible()
    with page.expect_response("**/timeline/export?*") as export:
        page.click("#timeline-export")
    assert export.value.ok
    assert export.value.headers["x-fireblade-written"] == "1"
    page.get_by_role("button", name="Remove Summary filter", exact=True).click()
    page.wait_for_function(
        "document.getElementById('timeline-info').innerText.includes('/ 2 event')"
    )
    assert page.get_by_role("textbox", name="Filter Summary", exact=True).input_value() == ""
    page.get_by_role("button", name="Clear column filters", exact=True).click()
    page.wait_for_function(
        "document.getElementById('timeline-info').innerText.includes('/ 704 event')"
    )


def test_switching_views_clears_the_timeline_count(timeline):
    page = timeline
    page.wait_for_function("document.getElementById('status').innerText.startsWith('Timeline:')")
    page.get_by_role("tab", name="Analyses").click()
    assert not page.locator("#status").inner_text().startswith("Timeline:")


def test_the_selected_timeline_row_status_identifies_its_source(timeline):
    page = timeline
    row = page.locator('#timeline-rows [data-tl-source="0"][data-tl-row="1"]')
    row.click()
    assert page.locator("#timeline-info-extra").inner_text() == "Row 1 · events.csv"

    before_refresh = row.element_handle()
    page.uncheck("#timeline-undated")
    page.wait_for_function("row => !row.isConnected", arg=before_refresh)
    assert "sel" in row.get_attribute("class").split()
    assert page.locator("#timeline-info-extra").inner_text() == "Row 1 · events.csv"


def test_timeline_selection_disambiguates_sources_with_the_same_basename(server):
    import time

    import httpx
    from _browser import browser_page

    base, _root, evidence = server
    name = "Timeline duplicate source names"
    identifier = make_case(server, name)
    paths = []
    for number, host in enumerate(("host-a", "host-b"), 1):
        source = evidence / identifier / host / "events.csv"
        source.parent.mkdir()
        source.write_text(f"Time,Host\n2026-11-0{number}T10:00:00Z,{host}\n", encoding="utf-8")
        paths.append(source)
        started = httpx.post(
            f"{base}/api/cases/{identifier}/import-jobs",
            data={"source": str(source), "organization": "files"},
        ).raise_for_status()
        job = started.json()["job"]
        for _ in range(150):
            result = httpx.get(f"{base}/api/import-jobs/{job}").raise_for_status().json()
            if result["status"] == "complete":
                break
            time.sleep(0.2)
        else:
            pytest.fail("The test source did not complete import")
    with browser_page(base, name) as page:
        page.get_by_role("tab", name="Timeline & correlations").click()
        page.locator("#timeline-build").click()
        rows = page.locator("#timeline-rows tr[data-tl-row]")
        rows.nth(1).wait_for()
        for index, source in enumerate(paths):
            rows.nth(index).click()
            assert page.locator("#timeline-info-extra").inner_text() == f"Row 1 · {source}"


def test_a_duration_narrows_the_records_to_the_requested_interval(timeline):
    page = timeline
    page.uncheck("#timeline-undated")  # the desktop starts with the undated rows included
    page.click('[data-act="timeline-duration"]')
    page.fill("#ask-input", "2026-11-02T00:30")
    page.click('[data-act="ask-ok"]')
    page.fill("#ask-input", "2026-11-02T23:30")
    page.click('[data-act="ask-ok"]')
    page.wait_for_function("document.getElementById('status').innerText.startsWith('Duration:')")
    status_text = status(page)
    assert "2026-11-02T00:30" in status_text and "2026-11-02T23:30" in status_text
    page.wait_for_function("!document.getElementById('timeline-info').innerText.includes('/ 704')")
    narrowed = _count(page)
    assert 0 < narrowed < 704
    stamps = page.eval_on_selector_all(
        "#timeline-rows tr", "els => els.map(e => e.children[0].innerText.slice(0, 10))"
    )
    assert set(stamps) == {"2026-11-02"}


def test_the_timeline_export_matches_the_selected_duration(timeline):
    import csv

    page = timeline
    page.uncheck("#timeline-undated")
    page.click('[data-act="timeline-duration"]')
    page.fill("#ask-input", "2026-11-02T00:30")
    page.click('[data-act="ask-ok"]')
    page.fill("#ask-input", "2026-11-02T23:30")
    page.click('[data-act="ask-ok"]')
    page.wait_for_function("!document.getElementById('timeline-info').innerText.includes('/ 704')")
    count = _count(page)
    assert 0 < count < 704
    with page.expect_download() as downloaded:
        page.click("#timeline-export")
    with downloaded.value.path().open(encoding="utf-8-sig", newline="") as stream:
        exported = list(csv.reader(stream))
    assert len(exported) - 1 == count
    assert {row[0][:10] for row in exported[1:]} == {"2026-11-02"}


def test_switching_cases_resets_timeline_filters_and_sources(timeline, server):
    page = timeline
    other = make_case(server, "Other timeline", "Time,User\n2026-12-01T12:00:00Z,new-user\n")
    page.fill("#timeline-search", "alice")
    page.press("#timeline-search", "Enter")
    page.wait_for_function("!document.getElementById('timeline-info').innerText.includes('/ 704')")
    command(page, "refresh-cases")
    page.click('.tabs .tab:text-is("Cases")')
    page.locator('#cases-body tr:has(td:text-is("Other timeline")) td').first.dblclick()
    page.wait_for_function(
        "document.getElementById('casecombo-label').innerText === 'Other timeline'"
    )
    with page.expect_response(f"**/api/cases/{other}/tasks") as started:
        page.click("#tab-timeline")
    assert started.value.ok
    assert page.input_value("#timeline-search") == ""
    page.wait_for_function(
        "document.getElementById('timeline-info').innerText.includes('/ 1 event(s)')"
    )
    assert page.locator("#timeline-lane option").all_text_contents() == ["All lanes", "events.csv"]
    assert "new-user" in _first_row(page)


def test_an_old_task_poll_cannot_clear_the_new_timeline_task(timeline):
    page = timeline
    task_start = "**/api/cases/*/tasks"
    held = {}
    hold_polls = True

    def hold(route):
        if hold_polls:
            held[route.request.url] = route
        else:
            route.continue_()

    page.route("**/api/tasks/*", hold)
    previous = page.evaluate("timelineState.payload")
    try:
        with page.expect_request("**/api/tasks/*") as polled:
            page.evaluate("void loadTimeline(true, true)")
        first_poll = polled.value.url
        with page.expect_request(
            lambda request: "/api/tasks/" in request.url and request.url != first_poll
        ) as polled_again:
            with page.expect_response(task_start) as started:
                page.evaluate("void loadTimeline(true, true)")
        second_poll = polled_again.value.url
        assert second_poll.endswith("/" + started.value.json()["job"])
        assert page.locator("#background-jobs").inner_text() == "Jobs (2)"

        # Give the current job an identifiable progress message and keep its
        # subsequent poll pending while the earlier task finishes.
        with page.expect_response(second_poll):
            held.pop(second_poll).fulfill(
                json={"status": "running", "message": "New timeline still running"}
            )
        page.wait_for_function(
            "document.querySelector('#import-progress-message').innerText === 'New timeline still running'"
        )
        with page.expect_response(first_poll) as response:
            held.pop(first_poll).fulfill(json={"status": "done", "result": previous})
        response.value.finished()
        page.wait_for_function(
            "document.querySelector('#background-jobs').innerText === 'Jobs (1)'"
        )
        assert page.locator("#import-progress-modal").is_visible()
        assert page.locator("#import-progress-message").inner_text() == "New timeline still running"
        assert page.locator("#import-progress-stop").is_enabled()

        hold_polls = False
        if second_poll in held:
            held.pop(second_poll).continue_()
        page.wait_for_function(
            "document.querySelector('#background-jobs').hidden && !timelineState.loading"
        )
        assert page.locator("#import-progress-modal").is_hidden()
        assert _count(page) == 704
        assert not page.failed, page.failed
    finally:
        hold_polls = False
        for route in held.values():
            route.continue_()
        page.unroute("**/api/tasks/*")


def test_a_duration_that_is_not_one_is_refused(timeline):
    page = timeline
    page.click('[data-act="timeline-duration"]')
    page.fill("#ask-input", "2026-11-04T00:00")
    page.click('[data-act="ask-ok"]')
    page.fill("#ask-input", "2026-11-02T00:00")
    page.click('[data-act="ask-ok"]')
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('do not make a duration')"
    )
    assert _count(page) == 704


def test_zoom_out_fit_and_back_move_the_window(timeline):
    page = timeline
    window = lambda: page.inner_text("#timeline-window")  # noqa: E731
    assert "whole extent" in window()
    page.click('[data-act="tl-zoom-in"]')
    page.wait_for_function(
        "!document.getElementById('timeline-window').innerText.includes('whole extent')"
    )
    zoomed = window()
    page.click('[data-act="tl-zoom-in"]')
    page.wait_for_function(f"document.getElementById('timeline-window').innerText !== {zoomed!r}")
    page.click('[data-act="tl-back"]')
    page.wait_for_function(f"document.getElementById('timeline-window').innerText === {zoomed!r}")
    page.click('[data-act="tl-zoom-out"]')
    page.wait_for_function(f"document.getElementById('timeline-window').innerText !== {zoomed!r}")
    page.click('[data-act="tl-fit"]')
    page.wait_for_function(
        "document.getElementById('timeline-window').innerText.includes('whole extent')"
    )


def test_the_lane_shows_one_source_alone_and_all_sources_again(timeline):
    page = timeline
    lanes = page.eval_on_selector_all("#timeline-lane option", "els => els.map(e => e.innerText)")
    assert lanes[0] == "All lanes" and any("proxy.csv" in lane for lane in lanes), lanes
    proxy = next(
        value
        for value in page.eval_on_selector_all(
            "#timeline-lane option", "els => els.map(e => e.value)"
        )
        if value
    )
    page.select_option("#timeline-lane", label=next(lane for lane in lanes if "proxy.csv" in lane))
    page.wait_for_function("document.querySelectorAll('#timeline-rows tr').length === 2")
    assert proxy
    page.select_option("#timeline-lane", "")
    page.wait_for_function("document.querySelectorAll('#timeline-rows tr').length > 2")


def test_a_legend_chip_hides_a_source_and_show_all_sources_brings_it_back(timeline):
    page = timeline
    chips = page.locator("#timeline-legend button")
    assert chips.count() >= 2
    first = chips.first
    source = first.get_attribute("data-tl-source-chip")
    first.focus()
    first.press("Space")
    page.locator(f'[data-tl-source-chip="{source}"][aria-pressed="false"]').wait_for()
    assert first.evaluate("(chip) => chip === document.activeElement")
    assert page.locator(f'#timeline-rows tr[data-tl-source="{source}"]').count() == 0
    page.get_by_role("button", name="Show all sources").click()
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('Every source is shown')"
    )
    assert page.locator('#timeline-legend [aria-pressed="false"]').count() == 0
    assert page.locator(f'#timeline-rows tr[data-tl-source="{source}"]').count() > 0


def test_rows_without_a_date_stay_in_a_duration_only_when_asked(timeline):
    """Without a duration every row is listed; with one, the undated rows follow the checkbox."""
    page = timeline
    page.uncheck("#timeline-undated")  # the desktop starts with them included
    page.click('[data-act="timeline-duration"]')
    page.fill("#ask-input", "2026-11-02T00:00")
    page.click('[data-act="ask-ok"]')
    page.fill("#ask-input", "2026-11-03T00:00")
    page.click('[data-act="ask-ok"]')
    page.wait_for_function("!document.getElementById('timeline-info').innerText.includes('/ 704')")
    without = _count(page)
    page.check("#timeline-undated")
    page.wait_for_function(
        f"!document.getElementById('timeline-info').innerText.includes('/ {without} ')",
        timeout=30000,
    )
    assert _count(page) == without + 2, "the two rows of the inventory join the duration"
    page.uncheck("#timeline-undated")
    page.wait_for_function(
        f"document.getElementById('timeline-info').innerText.includes('/ {without} ')",
        timeout=30000,
    )


def test_the_search_kinds_read_the_same_text_as_a_user_an_address_or_a_path(timeline):
    page = timeline
    options = page.eval_on_selector_all("#timeline-kind option", "els => els.map(e => e.value)")
    assert options == ["text", "user", "ip", "path", "hash"]
    page.select_option("#timeline-kind", "ip")
    page.fill("#timeline-search", "10.0.0.3")
    page.press("#timeline-search", "Enter")
    page.wait_for_function(
        "!document.getElementById('timeline-info').innerText.includes('/ 704')", timeout=30000
    )
    assert _count(page) == EVENTS // 5
    page.select_option("#timeline-kind", "user")
    page.fill("#timeline-search", "alice")
    page.press("#timeline-search", "Enter")
    page.wait_for_function(
        f"document.getElementById('timeline-info').innerText.includes('/ {len([i for i in range(EVENTS) if i % 3 == 0])}')",
        timeout=30000,
    )


def test_each_analysis_can_be_read_with_another_date_column_or_none_at_all(timeline):
    page = timeline
    page.get_by_text("Source clocks", exact=True).click()
    first = page.locator("#timeline-dates select[data-source]").first
    first.wait_for()
    options = first.locator("option").evaluate_all("els => els.map(e => e.value)")
    assert options[:2] == ["auto", "none"] and "Time" in options, options
    assert "702 dated" in _info(page)
    first.select_option("none")  # the 700 events are read as having no date: only proxy.csv has any
    page.wait_for_function(
        "document.getElementById('timeline-info').innerText.includes('— 2 dated')", timeout=30000
    )
    assert _count(page) == 704, "they stay listed: they are no longer placed in time"
    first.select_option("Time")
    page.wait_for_function(
        "document.getElementById('timeline-info').innerText.includes('— 702 dated')", timeout=30000
    )


def test_timeline_mounts_clock_settings_only_when_opened(timeline):
    from playwright.sync_api import expect

    page = timeline
    clocks = page.get_by_text("Source clocks", exact=True)
    controls = page.locator("#timeline-dates select[data-source]")
    expect(controls).to_have_count(0, timeout=1000)
    clocks.click()
    expect(controls).to_have_count(3)
    expect(controls.first.locator('option[value="Time"]')).to_have_count(1)
    clocks.click()
    expect(controls).to_have_count(0)


def test_chart_uses_one_stack_per_bucket_and_keeps_source_counts(timeline):
    chart = timeline.locator("#timeline-hist")
    stacks = chart.locator("button.bar .seg")
    assert stacks.count() == chart.locator("button.bar").count()
    combined = chart.get_by_role(
        "button", name=re.compile(r"events\.csv: .*proxy\.csv:|proxy\.csv: .*events\.csv:")
    )
    assert combined.count() > 0
    combined.first.click()
    timeline.wait_for_function("!timelineState.loading && timelineState.rangeRecords")
    assert _count(timeline) < 704


def test_the_overview_and_the_chart_answer_the_mouse(timeline):
    page = timeline
    page.click('[data-act="tl-zoom-in"]')
    page.wait_for_function("timelineState.window !== null")
    initial_start = page.evaluate("timelineState.window[0]")
    canvas = page.locator("#timeline-overview-canvas")
    box = canvas.bounding_box()
    # click in the overview: the window moves there
    page.mouse.click(box["x"] + box["width"] * 0.25, box["y"] + box["height"] / 2)
    page.wait_for_function("before => timelineState.window[0] < before", arg=initial_start)
    chart = page.locator("#timeline-hist")
    area = chart.bounding_box()
    # drag on the chart: a duration is selected
    page.mouse.move(area["x"] + area["width"] * 0.3, area["y"] + area["height"] * 0.5)
    page.mouse.down()
    page.mouse.move(area["x"] + area["width"] * 0.6, area["y"] + area["height"] * 0.5, steps=6)
    page.mouse.up()
    page.wait_for_function(
        "!timelineState.loading && timelineState.rangeRecords && timelineState.start !== null"
    )
    assert 0 < _count(page) < 704
    previous_span = page.evaluate("timelineState.payload.histogram.bins")
    # the wheel zooms, a double click fits
    chart.hover()
    page.mouse.wheel(0, -300)
    page.wait_for_function(
        "span => timelineState.window !== null && timelineState.window[1] - timelineState.window[0] + 1 < span",
        arg=previous_span,
    )
    chart.dblclick()
    page.wait_for_function(
        "document.getElementById('timeline-window').innerText.includes('whole extent')"
    )
    assert status(page)


def test_a_preset_duration_is_centred_and_the_window_slides_with_the_arrows(timeline):
    page = timeline
    page.select_option("#timeline-preset", "86400")
    page.wait_for_function("timelineState.start !== null && timelineState.end !== null")
    assert page.evaluate("timelineState.end - timelineState.start") == 86400 * 10**9
    page.click('[data-act="tl-fit"]')
    page.click('[data-act="tl-zoom-in"]')
    page.click('[data-act="tl-zoom-in"]')
    before = page.evaluate("timelineState.window[0]")
    page.click('[data-act="tl-pan-right"]')
    assert page.evaluate("timelineState.window[0]") > before
    page.click('[data-act="tl-pan-left"]')
    page.click('[data-act="tl-pan-left"]')
    assert page.evaluate("timelineState.window[0]") < before


def test_the_exact_value_and_bookmarks_options_are_offered_and_the_undated_rows_start_included(
    timeline,
):
    page = timeline
    assert page.is_checked("#timeline-undated")
    assert not page.is_checked("#timeline-exact") and not page.is_checked("#timeline-bookmarks")
    page.check("#timeline-bookmarks")
    page.wait_for_function(
        "document.getElementById('timeline-info').innerText.includes('/ 0 ')", timeout=30000
    )


def test_chart_wheel_zooms_once_after_repeated_refreshes(timeline):
    page = timeline
    chart = page.locator("#timeline-hist")
    chart.hover()
    page.mouse.wheel(0, -300)
    page.wait_for_function("timelineState.window !== null")
    first_span = page.evaluate("timelineState.window[1] - timelineState.window[0]")
    page.click('[data-act="tl-fit"]')
    # Chart refreshes must replace their input handlers, not accumulate them.
    page.click('[data-act="tl-zoom-in"]')
    page.click('[data-act="tl-fit"]')
    chart.hover()
    page.mouse.wheel(0, -300)
    page.wait_for_function("timelineState.window !== null")
    assert page.evaluate("timelineState.window[1] - timelineState.window[0]") == first_span


def test_timeline_selection_survives_zoom_and_clears_when_filtered_out(timeline):
    page = timeline
    page.locator("#timeline-rows tr").first.click()
    page.click('[data-act="tl-zoom-in"]')
    assert page.locator("#timeline-rows tr.sel").count() == 1
    page.check("#timeline-bookmarks")
    page.wait_for_function("timelineState.payload.count === 0")
    assert page.evaluate("timelineState.row") is None
    assert page.locator('[data-act="timeline-open-row"]').is_disabled()


def test_time_range_is_distinct_from_chart_zoom_and_can_be_cleared(timeline):
    page = timeline
    assert page.inner_text('[data-act="timeline-duration"]') == "Time range…"
    assert page.locator('[data-act="tl-clear-range"]').is_disabled()
    page.select_option("#timeline-preset", "86400")
    page.wait_for_function("timelineState.payload.count < 704")
    assert not page.locator('[data-act="tl-clear-range"]').is_disabled()
    narrowed = _count(page)
    page.click('[data-act="tl-zoom-in"]')
    page.click('[data-act="tl-fit"]')
    assert _count(page) == narrowed  # fitting the chart must not clear the filter
    page.click('[data-act="tl-clear-range"]')
    page.wait_for_function("timelineState.payload.count === 704")
    assert page.inner_text("#timeline-selection") == "All dates"
    assert page.locator('[data-act="tl-clear-range"]').is_disabled()


def test_undated_inventory_does_not_offer_a_spurious_1970_range(server):
    from _browser import browser_page

    make_case(server, "Undated inventory", "Name,Owner\nlaptop,alice\n")
    with browser_page(server[0], "Undated inventory") as page:
        page.click("#tab-timeline")
        page.wait_for_function("timelineState.payload !== null")
        page.wait_for_selector("#import-progress-modal.show", state="hidden")
        page.click('[data-act="timeline-duration"]')
        page.wait_for_function(
            "document.getElementById('status').innerText.includes('No dated event')"
        )
        assert not page.locator("#ask-modal.show").count()


def test_hiding_every_source_empties_both_events_and_export(timeline):
    import csv

    page = timeline
    for source in page.locator("[data-tl-source-chip]").all():
        with page.expect_response(lambda r: "/timeline?" in r.url and r.request.method == "GET"):
            source.click()
        page.wait_for_function("timelineState.seq > 0")
    page.wait_for_function(
        "document.querySelectorAll('[data-tl-source-chip]:not(.off)').length === 0"
    )
    assert _count(page) == 0
    with page.expect_download() as downloaded:
        page.click("#timeline-export")
    with downloaded.value.path().open(encoding="utf-8-sig", newline="") as stream:
        assert len(list(csv.reader(stream))) == 1
    page.click('[data-act="tl-isolate"]')
    page.wait_for_function("timelineState.payload.count === 704")


def test_a_late_source_row_cannot_replace_the_row_opened_after_it(timeline):
    from urllib.parse import parse_qs, urlsplit

    page = timeline
    first = page.locator("#timeline-rows tr").first
    first_id = first.get_attribute("data-tl-row")
    source = page.evaluate(
        "id => timelineState.payload.sources.find(item => item.id === Number(id))",
        arg=first.get_attribute("data-tl-source"),
    )
    row = int(first_id) + source["row_offset"]
    pattern = re.compile(rf"/timeline/row/{source['analysis_index']}/{row}\?")
    held = []

    def hold(route):
        # Delay a real, verified proof of the first record. A malformed response
        # could be rejected even without the stale-response guard.
        held.append((route, route.fetch()))

    page.route(pattern, hold)
    with page.expect_request(pattern) as requested:
        first.dblclick()
    assert parse_qs(urlsplit(requested.value.url).query) == {
        "recorded_path": [source["recorded_path"]]
    }
    page.locator('#source-row-modal [data-act="settings-close"]').click()
    second = page.locator("#timeline-rows tr").nth(1)
    second_id = second.get_attribute("data-tl-row")
    second.dblclick()
    page.wait_for_function(
        "id => document.getElementById('source-row-title').innerText.endsWith('row ' + id)",
        arg=second_id,
    )
    wanted = page.inner_text("#source-row-list")
    route, proof = held[0]
    assert proof.ok
    assert proof.json()["recorded_path"] == source["recorded_path"]
    with page.expect_response(pattern) as delayed:
        route.fulfill(response=proof)
    delayed.value.finished()
    page.evaluate(
        "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    assert page.inner_text("#source-row-list") == wanted
    assert page.inner_text("#source-row-title").endswith("row " + second_id)


def test_a_chart_bin_opens_just_its_events_and_links_to_the_exact_grid_record(server):
    from _browser import browser_page

    make_case(
        server,
        "Nanosecond drilldown",
        "Time,User\n2026-01-01T00:00:00.000000002Z,Bob\n"
        "2026-01-01T00:00:00.000000001Z,Alice\n,Inventory\n",
    )
    with browser_page(server[0], "Nanosecond drilldown") as page:
        page.get_by_role("tab", name="Timeline & correlations").click()
        page.wait_for_function("timelineState.payload !== null")
        bars = page.locator("#timeline-hist button[data-bucket]")
        assert bars.count() == 2
        bars.first.focus()
        bars.first.press("Enter")
        page.wait_for_function("timelineState.payload.count === 1")
        record = page.locator("#timeline-rows tr")
        assert "Alice" in record.inner_text() and ".000000001" in record.inner_text()
        record.get_by_role("button", name=re.compile("Analyses")).click()
        page.wait_for_function("state.selected === 2 || state.selected === '2'")
        assert "Alice" in page.locator('#body tr[data-row="2"]').inner_text()


def test_clicking_a_bar_in_a_grouped_timeline_shows_underlying_records(timeline):
    page = timeline
    page.click("#timeline-group")
    page.locator("#table-group-levels input[value='day']").check()
    page.click("#table-group-apply")
    page.wait_for_selector("[data-timeline-group]")
    first = page.locator("#timeline-hist button").first
    assert first.bounding_box()["width"] >= 20
    first.click()
    page.wait_for_selector("#timeline-rows [data-grid-record]", timeout=5000)
    assert page.locator("#timeline-rows [data-timeline-group]").count() == 0
    assert "events.csv" in page.locator("#timeline-key").inner_text()
    page.click('[data-act="tl-clear-range"]')
    page.wait_for_selector("[data-timeline-group]")


def test_source_preview_navigates_to_the_same_analysis_and_row(timeline):
    from playwright.sync_api import expect

    page = timeline
    page.select_option("#timeline-lane", label="proxy.csv")
    rows = page.locator("#timeline-rows tr[data-tl-row]")
    expect(rows).to_have_count(2)
    rows.last.dblclick()
    expect(page.locator("#source-row-title")).to_have_text(re.compile(r"row 2$"))
    jump = page.locator("#source-row-modal").get_by_role("button", name="Show in Analyses")
    assert jump.count() == 1
    jump.click()
    expect(page.locator('#body tr[data-row="2"].sel')).to_contain_text("http://b.example/")


def test_timeline_tags_the_exact_source_row_without_leaving_the_timeline(timeline):
    page = timeline
    page.select_option("#timeline-lane", label="proxy.csv")
    page.wait_for_function("timelineState.payload.count === 2")
    page.locator("#timeline-rows tr[data-tl-row]").last.click()
    page.get_by_role("button", name="Edit observation tags…", exact=True).click(timeout=5000)
    page.wait_for_function(
        "/proxy.csv.*row 2/.test(document.getElementById('tracking-origin').textContent)"
    )
    page.fill("#track-tags", "Timeline review")
    page.get_by_role("button", name="Save observation").click()
    page.locator("#tracking-modal").wait_for(state="hidden")
    assert (
        page.get_by_role("tab", name="Timeline & correlations").get_attribute("aria-selected")
        == "true"
    )
    page.click("#tab-actions")
    page.click('[data-sub="tracking"]')
    page.locator("#tracking-rows").get_by_text("Timeline review", exact=True).wait_for()


def _timeline_record_action(page, name):
    trigger = page.get_by_role("button", name="Record actions", exact=True)
    trigger.click(timeout=5000)
    menu = page.locator("#timeline-record-menu").bounding_box()
    assert menu["y"] + menu["height"] <= trigger.bounding_box()["y"] + 1
    page.get_by_role("button", name=name, exact=True).click()


def test_timeline_bookmarks_and_notes_follow_an_offscreen_selected_source(timeline):
    page = timeline
    row = page.locator('#timeline-rows tr[data-tl-source="0"][data-tl-row="1"]')
    row.locator("td").last.click()
    page.locator("#timeline-body").evaluate("box => { box.scrollTop = box.scrollHeight; }")
    page.wait_for_function(
        "document.getElementById('timeline-info').innerText.startsWith('455–704')"
    )
    assert row.count() == 0
    _timeline_record_action(page, "Bookmark row")
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('Row 1 bookmarked')"
    )
    page.check("#timeline-bookmarks")
    row.wait_for()
    assert _count(page) == 1

    _timeline_record_action(page, "Add bookmark note…")
    note = page.get_by_role("textbox", name="Bookmark note", exact=True)
    note.fill("Checked the original.\nConfirmed event.")
    page.get_by_role("button", name="Save note", exact=True).click()
    row.get_by_text("Confirmed event.", exact=False).wait_for()
    _timeline_record_action(page, "Edit bookmark note…")
    assert note.input_value() == "Checked the original.\nConfirmed event."
    note.fill("Discard this change")
    page.keyboard.press("Escape")
    assert "Confirmed event." in row.inner_text()
    page.once("dialog", lambda dialog: dialog.dismiss())
    _timeline_record_action(page, "Remove bookmark")
    assert "Confirmed event." in row.inner_text()
    assert _count(page) == 1
    _timeline_record_action(page, "Clear bookmark note")
    page.wait_for_function("document.getElementById('status').innerText.includes('note cleared')")
    assert "Confirmed event." not in row.inner_text()
    assert _count(page) == 1
    _timeline_record_action(page, "Remove bookmark")
    page.wait_for_function("document.getElementById('timeline-info').innerText.includes('/ 0 ')")
    assert page.get_by_role("button", name="Record actions", exact=True).is_disabled()


def test_timeline_can_open_and_copy_the_selected_cell_and_row(timeline):
    page = timeline
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.select_option("#timeline-lane", label="proxy.csv")
    page.wait_for_function("timelineState.payload.count === 2")
    page.locator("#timeline-rows tr[data-tl-row]").last.locator("td").nth(3).click()
    _timeline_record_action(page, "Show whole cell…")
    summary = "2026-11-03T09:00:00Z · http://b.example/"
    assert page.locator("#cell-full").input_value() == summary
    page.keyboard.press("Escape")
    _timeline_record_action(page, "Copy this cell")
    assert page.evaluate("navigator.clipboard.readText()") == summary
    _timeline_record_action(page, "Copy Timeline row")
    assert "2026-11-03 09:00:00Z\tproxy.csv\t2\t" + summary in page.evaluate(
        "navigator.clipboard.readText()"
    )

    page.evaluate("navigator.clipboard.writeText('Clipboard before shortcut')")
    page.locator("#timeline-body").focus()
    page.keyboard.press("Control+c")
    assert "proxy.csv\t2\t" + summary in page.evaluate("navigator.clipboard.readText()")


@pytest.mark.parametrize(("column", "group"), [("Analysis", "Analysis"), ("Date UTC", "UTC day")])
def test_timeline_accepts_the_analysis_or_utc_header_in_its_group_bar(timeline, column, group):
    page = timeline
    header = page.get_by_role("button", name=f"Sort by {column}", exact=True)
    header.drag_to(page.locator("#timeline-groupbar"))
    page.locator("#timeline-group-chips").get_by_text(group, exact=True).wait_for(timeout=5000)
    page.locator("#timeline-rows [data-timeline-group]").first.wait_for()
