"""Navigation and delayed-result contracts on synthetic cases.

Routes are held only to control response ordering or the ordinary unavailable
service boundary. The tests do not run any detector or touch real evidence.
"""

import time

import httpx
from _audit import command, pick_import_source
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def _wait_for(page, check, timeout=15):
    deadline = time.monotonic() + timeout
    while not check() and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert check()


def _switch(page, identifier):
    page.keyboard.press("Escape")
    page.evaluate("(id) => openCase(id)", identifier)
    assert page.evaluate("state.openCase.id") == identifier


def test_batch_import_remains_with_the_confirmed_case(server, tmp_path):
    first = make_case(server, "Import owner")
    second = make_case(server, "Other open case")
    paths = []
    for name, label in (("first.csv", "Original"), ("second.csv", "Next")):
        source = tmp_path / name
        source.write_text(f"Name\n{label}\n")
        paths.append(str(source))
    with browser_page(server[0], "Import owner", wait_rows=False) as page:
        pick_import_source(page, "import-file")
        page.set_input_files("#preview-input", paths)
        expect(page.locator(".preview-card")).to_have_count(2)
        held = []

        def hold_first(route):
            response = route.fetch()
            held.append((route, response))

        page.route(f"**/api/cases/{first}/import-jobs", hold_first, times=1)
        page.select_option("#import-layout", "files")
        page.click("#preview-import")
        _wait_for(page, lambda: bool(held))
        _switch(page, second)
        route, response = held[0]
        route.fulfill(response=response)

        def labels(case):
            return [
                item["label"]
                for item in httpx.get(f"{server[0]}/api/cases/{case}")
                .raise_for_status()
                .json()["analyses"]
            ]

        _wait_for(page, lambda: len(labels(first)) + len(labels(second)) >= 2, 30)
        assert labels(second) == []
        assert sorted(labels(first)) == ["first.csv", "second.csv"]
        assert page.evaluate("state.openCase.id") == second


def test_second_import_does_not_report_previous_completion_during_refresh(empty_page, tmp_path):
    page = empty_page
    case = page.evaluate("state.openCase.id")

    def preview(name, value):
        source = tmp_path / name
        source.write_text(f"Name,Count\n{value},1\n")
        pick_import_source(page, "import-file")
        page.set_input_files("#preview-input", str(source))
        expect(page.locator(".preview-card")).to_have_count(1)
        expect(page.locator("#preview-import")).to_be_enabled()

    preview("first.csv", "First")
    page.click("#preview-import")
    expect(page.locator("#status")).to_contain_text("1 file(s) imported", timeout=30000)
    expect(page.locator("#tree .node.child")).to_have_count(1)

    preview("second.csv", "Second")
    held = []

    def hold_refresh(route):
        held.append((route, route.fetch()))

    page.route(f"**/api/cases/{case}?include_headers=false", hold_refresh, times=1)
    page.click("#preview-import")
    _wait_for(page, lambda: len(held) == 1)
    route, response = held[0]
    try:
        assert page.locator("#tree .node.child").count() == 1
        # The second job is complete on the server, but its tree is not refreshed.
        # A status from the first import must not claim this work is already visible.
        expect(page.locator("#status")).to_have_text("Refreshing case after import…")
    finally:
        route.fulfill(response=response)
    expect(page.locator("#tree .node.child")).to_have_count(2)
    expect(page.locator("#status")).to_contain_text("1 file(s) imported")


def test_a_late_view_response_cannot_replace_another_grid(server):
    first = make_case(server, "Saved view owner", "Name,Count\nOriginal,1\n")
    second = make_case(server, "Other view", "Name,Count\nOther,2\n")
    with browser_page(server[0], "Saved view owner") as page:
        held = []
        # The view is an ordinary stored query. Hold its actual response before applying.
        path = f"{server[0]}/api/cases/{first}/analyses/0/views"
        saved = httpx.post(path, json={"name": "Retain original", "view": {"search": "Original"}})
        saved.raise_for_status()

        def hold(route):
            held.append((route, route.fetch()))

        page.route("**/analyses/0/views/Retain%20original*", hold)
        page.evaluate("window.viewCompletion = applyView('Retain original'); void 0")
        _wait_for(page, lambda: len(held) == 1)
        _switch(page, second)
        route, response = held[0]
        route.fulfill(response=response)
        page.evaluate("window.viewCompletion")
        page.wait_for_function("rowsRequest === null")
        assert page.evaluate("state.search") == ""
        expect(page.locator("#body")).to_contain_text("Other")


def test_report_completion_does_not_reopen_the_dialog_in_another_case(server):
    make_case(server, "Report owner", "Name\nOriginal\n")
    second = make_case(server, "Other report context", "Name\nOther\n")
    with browser_page(server[0], "Report owner") as page:
        command(page, "report")
        page.select_option("#report-bookmarks", "false")
        held = []

        def hold_done(route):
            response = route.fetch()
            if response.json().get("status") == "done" and not held:
                held.append((route, response))
            else:
                route.fulfill(response=response)

        page.route("**/api/tasks/*", hold_done)
        page.evaluate("window.reportCompletion = buildReport(false); void 0")
        _wait_for(page, lambda: len(held) == 1)
        _switch(page, second)
        route, response = held[0]
        route.fulfill(response=response)
        page.evaluate("window.reportCompletion")
        page.wait_for_function("!document.querySelector('#import-progress-modal.show')")
        expect(page.locator("#report-modal")).to_be_hidden()
        assert page.evaluate("state.openCase.id") == second


def test_failed_stop_remains_retryable(server):
    identifier = make_case(server, "Stop retry", "Name\nOne\n")
    with browser_page(server[0], "Stop retry") as page:
        # A harmless, delayed coverage task: use a fake running response because
        # a real check of this tiny CSV would finish before the cancellation gesture.
        command(page, "coverage-open")
        page.route(
            f"**/api/cases/{identifier}/tasks",
            lambda route: route.fulfill(json={"job": "coverage-fixture"}),
        )
        page.route(
            "**/api/tasks/coverage-fixture",
            lambda route: route.fulfill(json={"status": "running", "progress": {"percent": 10}}),
        )
        page.route(
            "**/api/tasks/coverage-fixture/cancel",
            lambda route: route.fulfill(status=503, json={"detail": "Temporary failure"}),
        )
        page.click("#coverage-run")
        page.wait_for_function(
            "document.getElementById('import-progress-info').innerText.includes('10%')"
        )
        page.click("#import-progress-stop")
        expect(page.locator("#status")).to_contain_text("Temporary failure")
        expect(page.locator("#import-progress-stop")).to_be_enabled(timeout=3000)


def test_failed_timeline_export_keeps_the_application_and_reports_failure(server):
    case = make_case(server, "Timeline file error", "Time,Name\n2026-11-01T09:00:00Z,One\n")
    with browser_page(server[0], "Timeline file error") as page:
        page.click("#tab-timeline")
        page.route(
            f"**/api/cases/{case}/timeline/export?*",
            lambda route: route.fulfill(
                status=400, json={"detail": "No timeline could be exported"}
            ),
        )
        page.click("#timeline-export")
        expect(page.locator("#status")).to_contain_text(
            "No timeline could be exported", timeout=3000
        )
        assert page.url == server[0] + "/"


def test_a_finding_action_targets_only_its_burst_even_with_existing_bookmark_filter(server):
    name = "Independent observation groups"
    case = make_case(
        server,
        name,
        "Timestamp,RuleTitle,Level,Computer,Channel,Details\n"
        "2026-11-01T09:00:00Z,Audit observation,high,LAB,App-A,first\n"
        "2026-11-01T09:01:00Z,Audit observation,high,LAB,App-A,second\n"
        "2026-11-01T09:00:00Z,Audit observation,high,LAB,App-B,other channel\n"
        "2026-11-01T09:01:00Z,Audit observation,low,LAB,App-A,other level\n"
        "2026-11-01T10:00:00Z,Audit observation,high,LAB,App-A,later burst\n",
    )
    with browser_page(server[0], name) as page:
        # Neutralize a pre-existing filter which has no bookmarked row.
        page.evaluate("state.bookmarksOnly=true; loadRows(true)")
        page.wait_for_function("rowsRequest === null")
        assert page.evaluate("state.total") == 0
        command(page, "show-hayabusa", menu="findings")
        wanted = page.locator("#hayabusa-rows tr").filter(has=page.get_by_text("2", exact=True))
        wanted.locator("button[data-want=show]").click()
        expect(page.locator("#status")).to_contain_text("2 alert(s)")
        assert page.evaluate("state.rows.map(row => row[0])") == [1, 2]
        command(page, "show-hayabusa", menu="findings")
        wanted.locator("button[data-want=mark]").click()
        expect(page.locator("#status")).to_contain_text("2 alert(s) marked")
        marks = (
            httpx.get(f"{server[0]}/api/cases/{case}/analyses/0/bookmarks")
            .raise_for_status()
            .json()["bookmarks"]
        )
        assert [mark["row_id"] for mark in marks] == [1, 2]


def test_large_finding_scope_remains_exact_when_filter_editor_is_reopened(server):
    from datetime import UTC, datetime, timedelta

    start = datetime(2026, 11, 1, 9, tzinfo=UTC)
    lines = ["Timestamp,RuleTitle,Level,Computer,Channel,Details"]
    for i in range(105):
        stamp = (start + timedelta(seconds=i)).isoformat()
        lines.append(f"{stamp},Audit batch,high,LAB,App-A,Member {i}")
    lines.append(f"{start.isoformat()},Audit batch,high,LAB,App-B,Outside group")
    case = make_case(server, "Large exact finding", "\n".join(lines) + "\n")
    with browser_page(server[0], "Large exact finding") as page:
        command(page, "show-hayabusa", menu="findings")
        wanted = page.locator("#hayabusa-rows tr").filter(has=page.get_by_text("105", exact=True))
        wanted.locator("button[data-want=show]").click()
        expect(page.locator("#status")).to_contain_text("105 alert(s)", timeout=5000)
        assert page.evaluate("state.total") == 105
        assert "Outside group" not in page.locator("#body").inner_text()
        # Opening and applying the advanced filter must not replace an uneditable
        # internal finding predicate with the first ordinary evidence column.
        page.evaluate("openExpressionDialog()")
        page.evaluate("applyExpression()")
        page.wait_for_function("rowsRequest === null")
        assert page.evaluate("state.total") == 105
        assert "Outside group" not in page.locator("#body").inner_text()
        command(page, "show-hayabusa", menu="findings")
        wanted.locator("button[data-want=mark]").click()
        expect(page.locator("#status")).to_contain_text("105 alert(s) marked")
        marks = (
            httpx.get(f"{server[0]}/api/cases/{case}/analyses/0/bookmarks")
            .raise_for_status()
            .json()["bookmarks"]
        )
        assert len(marks) == 105
        assert {mark["row_id"] for mark in marks} == set(range(1, 106))


def test_finishing_one_background_job_does_not_close_or_stop_another(server):
    identifier = make_case(server, "Parallel harmless tasks", "Name\nOne\n")
    with browser_page(server[0], "Parallel harmless tasks") as page:
        started = []
        completed = set()
        stopped = []

        def start(route):
            job = f"fixture-{len(started) + 1}"
            started.append(job)
            route.fulfill(json={"job": job})

        def progress(route):
            job = route.request.url.rsplit("/", 1)[-1]
            route.fulfill(
                json={
                    "status": "done"
                    if job in completed
                    else "cancelled"
                    if job in stopped
                    else "running",
                    "progress": {"percent": 10},
                    "message": f"Reading {job}",
                    "result": {"report": None},
                }
            )

        def stop(route):
            job = route.request.url.split("/")[-2]
            stopped.append(job)
            route.fulfill(json={"stop_requested": True})

        page.route(f"**/api/cases/{identifier}/tasks", start)
        page.route("**/api/tasks/fixture-*", progress)
        page.route("**/api/tasks/fixture-*/cancel", stop)
        page.evaluate("window.firstTask=runTask('coverage', {}, 'First check'); void 0")
        expect(page.locator("#import-progress-message")).to_contain_text("Reading fixture-1")
        page.keyboard.press("Escape")
        page.evaluate("window.secondTask=runTask('coverage', {}, 'Second check'); void 0")
        expect(page.locator("#import-progress-message")).to_contain_text("Reading fixture-2")
        completed.add("fixture-1")
        page.evaluate("window.firstTask")
        expect(page.locator("#import-progress-modal")).to_be_visible()
        expect(page.locator("#import-progress-title")).to_have_text("Second check")
        page.click("#import-progress-stop")
        page.evaluate("window.secondTask")
        assert stopped == ["fixture-2"]
        expect(page.locator("#import-progress-modal")).to_be_hidden()
