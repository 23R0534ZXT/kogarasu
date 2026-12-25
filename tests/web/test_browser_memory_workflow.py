"""Memory run actions reuse the case timeline, grid, and download primitives."""

import httpx
import pytest
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def memory_fixture(server, name, *, operation="plugins", results=(), run_status="complete"):
    identifier = make_case(server, name, "Date,Name\n2026-11-02T08:00:00Z,other-source\n")
    endpoint = f"{server[0]}/api/cases/{identifier}"
    run = {
        "id": "run",
        "source_id": "dump",
        "status": run_status,
        "operation": operation,
        "attempt": 2,
        "results": list(results),
        "files": [],
        "error": "",
        "progress": {},
    }
    memory = {
        "available": True,
        "sources": [
            {"id": "dump", "name": "WK-03.raw", "os": "windows", "size": 8, "sha256": "a" * 64}
        ],
        "runs": [run],
        "symbols": [],
    }
    return endpoint, memory, run


def test_memory_can_select_and_clear_all_available_artifact_plugins_across_a_filter(server):
    name = "Memory plugin selection"
    case, memory, run = memory_fixture(server, name)
    endpoint = f"{case}/memory"
    process_id = {"type": "integer", "title": "Process ID"}
    catalog = [
        {
            "id": "pslist",
            "title": "Process list",
            "parameters": {"pid": process_id},
            "extraction": {"required_parameter": "pid", "parameters": {"pid": process_id}},
        },
        {"id": "netscan", "title": "Network scan", "available": True},
        {"id": "unavailable", "title": "Unavailable check", "available": False},
    ]
    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/catalog?os=windows", lambda route: route.fulfill(json={"plugins": catalog})
        )
        page.route(f"{endpoint}/runs", lambda route: route.fulfill(json=run))
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Run analysis…", exact=True).click()
        dialog = page.get_by_role("dialog", name="Run memory analysis")
        process = dialog.get_by_role("checkbox", name="Process list", exact=True)
        network = dialog.get_by_role("checkbox", name="Network scan", exact=True)
        unavailable = dialog.get_by_role("checkbox", name="Unavailable check", exact=True)
        timeline = dialog.get_by_role("checkbox", name="Include Timeline", exact=True)
        filter_plugins = dialog.get_by_role("searchbox", name="Find a plugin", exact=True)
        select_all = dialog.get_by_role("button", name="Select all", exact=True)
        clear_selection = dialog.get_by_role("button", name="Clear selection", exact=True)

        expect(process).to_be_visible()
        timeline.check()
        filter_plugins.fill("Process list")
        expect(network).to_be_hidden()
        select_all.click(timeout=1500)
        expect(process).to_be_checked()
        expect(dialog.get_by_role("spinbutton", name="Process ID")).to_be_enabled()
        expect(timeline).to_be_checked()
        filter_plugins.fill("")
        expect(network).to_be_checked()
        expect(unavailable).to_be_disabled()
        expect(unavailable).not_to_be_checked()

        filter_plugins.fill("Process list")
        clear_selection.click()
        expect(process).not_to_be_checked()
        filter_plugins.fill("")
        expect(network).not_to_be_checked()
        expect(timeline).to_be_checked()
        expect(select_all).to_be_visible()

        operation = dialog.get_by_role("combobox", name="Operation", exact=True)
        operation.select_option("extract")
        expect(select_all).to_be_hidden()
        expect(clear_selection).to_be_hidden()
        expect(timeline).to_be_hidden()
        expect(network).to_be_hidden()
        expect(process).not_to_be_checked()
        process.check()
        expect(dialog.get_by_role("spinbutton", name="Process ID")).to_be_enabled()

        operation.select_option("plugins")
        expect(timeline).to_be_checked()
        select_all.click()
        with page.expect_request(f"{endpoint}/runs") as request:
            dialog.get_by_role("button", name="Start analysis", exact=True).click()
        payload = request.value.post_data_json
        assert payload["operation"] == "plugins"
        assert payload["include_timeline"] is True
        assert {plugin["id"] for plugin in payload["plugins"]} == {"pslist", "netscan"}


@pytest.mark.parametrize("operation", ["timeline", "plugins"])
def test_memory_timeline_opens_only_its_native_lanes_and_pivots_back(server, operation):
    name = "Memory native timeline"
    case, memory, run = memory_fixture(server, name, operation=operation)
    httpx.post(
        f"{case}/upload",
        files={
            "file": (
                "memory-timeline.csv",
                "Created Date,Description\n2026-11-03T08:00:00Z,memory-start\n2026-11-04T08:00:00Z,memory-end\n",
                "text/csv",
            )
        },
    ).raise_for_status()
    analyses = httpx.get(case).raise_for_status().json()["analyses"]
    analysis = next(item for item in analyses if item["label"] == "memory-timeline.csv")
    extra = next(item for item in analyses if item["label"] != "memory-timeline.csv")
    run["results"].append(
        {
            "plugin_id": "volatility3.plugins.timeliner.Timeliner",
            "title": "Memory timeline",
            "status": "complete",
            "analysis_index": analysis["index"],
            "row_count": 2,
            "recorded_path": analysis["recorded_path"],
        }
    )
    if operation == "plugins":
        run["include_timeline"] = True
        run["results"][0]["operation"] = "timeline"
        run["results"].append(
            {
                "plugin_id": "windows.pslist",
                "title": "Other artifact",
                "status": "complete",
                "analysis_index": extra["index"],
                "row_count": 1,
                "recorded_path": extra["recorded_path"],
                "operation": "plugins",
            }
        )

    with browser_page(server[0], name) as page:
        page.route(f"{case}/memory", lambda route: route.fulfill(json=memory))
        page.evaluate("window.nativeTimelineUnderTest = document.querySelector('#timeline-view')")
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Open in Timeline", exact=True).click(timeout=1500)
        expect(page.get_by_role("tab", name="Timeline & correlations")).to_have_attribute(
            "aria-selected", "true"
        )
        assert page.evaluate(
            "document.querySelector('#timeline-view') === window.nativeTimelineUnderTest"
        )
        expect(page.locator("#timeline-rows tr[data-tl-row]")).to_have_count(2)
        expect(page.locator("#timeline-rows")).to_contain_text("memory-end")
        expect(page.locator("#timeline-rows")).not_to_contain_text("other-source")
        page.locator("#timeline-rows tr", has_text="memory-end").dblclick()
        source = page.locator("#source-row-modal")
        expect(source).to_contain_text("row 2")
        source.get_by_role("button", name="Show in Analyses", exact=True).click()
        expect(page.locator('#body tr[data-row="2"]')).to_be_focused()
        expect(page.locator('#body tr[data-row="2"]')).to_contain_text("memory-end")


def test_memory_plugin_configuration_can_include_timeline(server):
    name = "Memory plugins and timeline"
    case, memory, run = memory_fixture(server, name)
    endpoint = f"{case}/memory"
    submitted_runs = []

    def submit(route):
        fields = route.request.post_data_json
        submitted_runs.append(fields)
        accepted = {
            **run,
            "id": "recorded",
            "timeout": fields.get("options", {}).get("timeout", 180),
        }
        memory["runs"].append(accepted)
        route.fulfill(json=accepted)

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/catalog?os=windows",
            lambda route: route.fulfill(
                json={
                    "plugins": [
                        {
                            "id": "windows.pslist",
                            "title": "Process list",
                            "available": True,
                        }
                    ]
                }
            ),
        )
        page.route(f"{endpoint}/runs", submit)
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Run analysis…", exact=True).click()
        dialog = page.get_by_role("dialog", name="Run memory analysis")
        timeout = dialog.get_by_role(
            "spinbutton", name="Timeout per analysis step (seconds)", exact=True
        )
        expect(timeout).to_have_value("180")
        dialog.get_by_role("checkbox", name="Process list", exact=True).check()
        dialog.get_by_role("checkbox", name="Include Timeline", exact=True).check()
        timeout.fill("3601")
        dialog.get_by_role("button", name="Start analysis", exact=True).click()
        expect(timeout).to_be_focused()
        expect(dialog).to_be_visible()
        assert submitted_runs == []
        timeout.fill("3600")
        with page.expect_request(f"{endpoint}/runs") as submitted:
            dialog.get_by_role("button", name="Start analysis", exact=True).click()
        payload = submitted.value.post_data_json
        assert payload["include_timeline"] is True
        assert payload["plugins"] == [{"id": "windows.pslist", "parameters": {}}]
        assert payload["options"] == {"timeout": 3600}
        expect(dialog).to_be_hidden()
        expect(page.get_by_role("combobox", name="Run", exact=True)).to_have_value("recorded")
        page.get_by_role("button", name="Run again…", exact=True).click()
        expect(timeout).to_have_value("3600")


def test_memory_retries_only_incomplete_checks_from_the_selected_run(server):
    name = "Retry incomplete memory checks"
    case, memory, run = memory_fixture(server, name, run_status="cancelled")
    endpoint = f"{case}/memory"
    run.update(
        timeout=42,
        include_timeline=True,
        plugins=[
            {"id": "pslist", "parameters": {"pid": 10}},
            {"id": "handles", "parameters": {"pid": 4}},
            {"id": "modules", "parameters": {}},
            {"id": "netscan", "parameters": {}},
            {"id": "gone", "parameters": {}},
            {"id": "unavailable", "parameters": {}},
            {"id": "filescan", "parameters": {}},
        ],
        results=[
            {"plugin_id": "pslist", "status": "error", "attempt": 1},
            {"plugin_id": "pslist", "status": "complete", "attempt": 2},
            {"plugin_id": "handles", "status": "complete", "attempt": 1},
            {"plugin_id": "handles", "status": "error", "attempt": 2},
            {"plugin_id": "modules", "status": "empty", "attempt": 2},
            {"plugin_id": "netscan", "status": "timeout", "attempt": 2},
            {"plugin_id": "gone", "status": "error", "attempt": 2},
            {
                "plugin_id": "volatility3.plugins.timeliner.Timeliner",
                "status": "complete",
                "operation": "timeline",
            },
        ],
    )
    memory["runs"].append(
        {
            **run,
            "id": "later",
            "status": "complete",
            "results": [
                {"plugin_id": "handles", "status": "complete", "attempt": 1},
            ],
        }
    )
    memory["runs"].append({**run, "id": "paused", "status": "paused"})
    catalog = [
        {
            "id": "pslist",
            "title": "Process list",
            "available": True,
            "parameters": {"pid": {"type": "integer", "title": "Process ID"}},
        },
        {
            "id": "handles",
            "title": "Handles",
            "available": True,
            "parameters": {"pid": {"type": "integer", "title": "Process ID"}},
        },
        {"id": "modules", "title": "Modules", "available": True},
        {"id": "netscan", "title": "Network scan", "available": True},
        {
            "id": "filescan",
            "title": "File scan",
            "available": True,
            "extraction": {
                "required_parameter": "offset",
                "parameters": {"offset": {"type": "string"}},
            },
        },
        {"id": "unavailable", "title": "Unavailable check", "available": False},
        {"id": "pstree", "title": "Process tree", "available": True},
    ]

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/catalog?os=windows", lambda route: route.fulfill(json={"plugins": catalog})
        )
        page.route(f"{endpoint}/runs", lambda route: route.fulfill(json=run))
        page.get_by_role("tab", name="Memory", exact=True).click()
        runs = page.get_by_role("combobox", name="Run", exact=True)
        retry = page.get_by_role("button", name="Retry incomplete checks…", exact=True)
        runs.select_option("paused")
        expect(retry).to_be_hidden()
        expect(page.get_by_role("button", name="Resume", exact=True)).to_be_visible()
        runs.select_option("run")
        retry.click(timeout=1800)
        dialog = page.get_by_role("dialog", name="Run memory analysis")
        expect(dialog.get_by_role("checkbox", name="Process list", exact=True)).not_to_be_checked()
        expect(dialog.get_by_role("checkbox", name="Process tree", exact=True)).not_to_be_checked()
        selected = ("Handles", "Modules", "Network scan", "File scan")
        for label in selected:
            expect(dialog.get_by_role("checkbox", name=label, exact=True)).to_be_checked()
        expect(
            dialog.get_by_role("checkbox", name="Include Timeline", exact=True)
        ).not_to_be_checked()
        expect(
            dialog.get_by_role("spinbutton", name="Timeout per analysis step (seconds)")
        ).to_have_value("42")
        expect(
            dialog.get_by_role("spinbutton", name="Process ID").filter(visible=True)
        ).to_have_value("4")
        expect(dialog.get_by_role("status")).to_contain_text("gone")
        expect(dialog.get_by_role("status")).to_contain_text("unavailable")
        expect(
            dialog.get_by_role("checkbox", name="Unavailable check", exact=True)
        ).to_be_disabled()
        start = dialog.get_by_role("button", name="Start analysis", exact=True)
        for label in selected:
            dialog.get_by_role("checkbox", name=label, exact=True).uncheck()
        start.click()
        expect(dialog.get_by_role("status")).to_contain_text("Choose at least one plugin.")
        expect(dialog.get_by_role("status")).to_contain_text("gone")
        for label in selected:
            dialog.get_by_role("checkbox", name=label, exact=True).check()
        with page.expect_request(f"{endpoint}/runs") as submitted:
            start.click()
        payload = submitted.value.post_data_json
        assert payload["source_id"] == "dump" and payload["operation"] == "plugins"
        assert "include_timeline" not in payload and payload["options"] == {"timeout": 42}
        assert payload["plugins"] == [
            {"id": "handles", "parameters": {"pid": 4}},
            {"id": "modules", "parameters": {}},
            {"id": "netscan", "parameters": {}},
            {"id": "filescan", "parameters": {}},
        ]
        expect(dialog).to_be_hidden()
        page.get_by_role("button", name="Run again…", exact=True).click()
        expect(dialog.get_by_role("checkbox", name="Process list", exact=True)).to_be_checked()
        expect(dialog.get_by_role("checkbox", name="Include Timeline", exact=True)).to_be_checked()
        dialog.get_by_role("button", name="Close", exact=True).click()

        catalog_url = f"{endpoint}/catalog?os=windows"
        waiting = []
        page.route(catalog_url, lambda route: waiting.append(route), times=1)
        with page.expect_request(catalog_url):
            retry.click()
        dialog.get_by_role("combobox", name="Operation", exact=True).select_option("extract")
        waiting[0].fulfill(json={"plugins": catalog})
        expect(dialog.get_by_role("checkbox", name="File scan", exact=True)).not_to_be_checked()


def test_memory_run_journal_pages_durable_events_and_downloads_a_verified_result(server):
    name = "Memory run journal and CSV"
    case, memory, _ = memory_fixture(
        server,
        name,
        results=[
            {
                "plugin_id": "windows.pslist",
                "title": "Process list",
                "status": "empty",
                "row_count": 0,
                "file": "pslist.csv",
                "sha256": "b" * 64,
                "attempt": 2,
            }
        ],
    )
    endpoint = f"{case}/memory"
    journal = [
        {
            "sequence": index,
            "plugin_id": "windows.modules",
            "status": "timeout",
            "time": "2026-11-02T08:00:00Z",
        }
        for index in range(1, 51)
    ]
    journal.append(
        {
            "sequence": 51,
            "plugin_id": "windows.pslist",
            "status": "empty",
            "time": "2026-11-02T09:00:00Z",
        }
    )

    def events(route):
        params = httpx.URL(route.request.url).params
        after, limit = int(params["after"]), int(params["limit"])
        route.fulfill(json={"events": journal[after : after + limit]})

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(f"{endpoint}/runs/run/events?**", events)
        page.route(
            f"{endpoint}/runs/run/results/windows.pslist/download?attempt=2",
            lambda route: route.fulfill(
                body="PID,Image\n",
                headers={
                    "Content-Type": "text/csv",
                    "Content-Disposition": 'attachment; filename="pslist.csv"',
                },
            ),
        )
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Run journal…", exact=True).click(timeout=1500)
        dialog = page.get_by_role("dialog", name="Memory run journal")
        expect(dialog.get_by_role("row").filter(has_text="Timed out")).to_have_count(50)
        assert dialog.bounding_box()["width"] <= 810
        dialog.get_by_role("button", name="Next page", exact=True).click()
        expect(dialog.get_by_role("row").filter(has_text="windows.pslist")).to_contain_text(
            "No rows"
        )
        dialog.get_by_role("button", name="Previous page", exact=True).click()
        expect(dialog.get_by_role("row").filter(has_text="Timed out")).to_have_count(50)
        dialog.get_by_role("button", name="Close", exact=True).click()
        with page.expect_download() as downloaded:
            page.get_by_role("link", name="Download CSV for Process list", exact=True).click()
        assert downloaded.value.suggested_filename == "pslist.csv"
        assert downloaded.value.path().read_bytes() == b"PID,Image\n"


def test_memory_extraction_sends_full_width_addresses_as_strings(server):
    name = "Memory extraction addressed artifact"
    case, memory, run = memory_fixture(server, name)
    endpoint = f"{case}/memory"

    def submit(route):
        payload = route.request.post_data_json
        assert payload["operation"] == "extract"
        assert payload["plugins"] == [
            {
                "id": "windows.dumpfiles",
                "parameters": {
                    "virtaddr": ["0xffffffffffffffff", "0x20000000000001"],
                    "offset": "0xff1234567890abcf",
                },
            }
        ]
        route.fulfill(json=run)

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/catalog?os=windows",
            lambda route: route.fulfill(
                json={
                    "plugins": [
                        {
                            "id": "windows.dumpfiles",
                            "title": "Recorded file object",
                            "available": True,
                            "analysis_available": False,
                            "extraction": {
                                "required_parameter": "virtaddr",
                                "parameters": {
                                    "virtaddr": {
                                        "title": "Virtual addresses",
                                        "type": "array",
                                        "format": "address",
                                        "items": {"type": "integer"},
                                    },
                                    "offset": {
                                        "title": "Offset",
                                        "type": "integer",
                                        "format": "address",
                                    },
                                },
                            },
                        }
                    ]
                }
            ),
        )
        page.route(f"{endpoint}/runs", submit)
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Run analysis…", exact=True).click()
        dialog = page.get_by_role("dialog", name="Run memory analysis")
        dialog.get_by_label("Operation", exact=True).select_option("extract")
        dialog.get_by_role("checkbox", name="Recorded file object", exact=True).check()
        dialog.get_by_role("textbox", name="Virtual addresses", exact=True).fill(
            "0xffffffffffffffff, 9007199254740993"
        )
        dialog.get_by_role("textbox", name="Offset", exact=True).fill(
            "0xff1234567890abcf", timeout=1500
        )
        with page.expect_response(f"{endpoint}/runs"):
            dialog.get_by_role("button", name="Start analysis", exact=True).click()
        expect(dialog).to_be_hidden()


def test_memory_extraction_inventory_spans_only_runs_of_the_selected_image(server):
    name = "Memory extraction inventory"
    case, memory, selected = memory_fixture(server, name, operation="extract")
    endpoint = f"{case}/memory"
    selected["created"] = "2026-11-04T08:00:00+00:00"
    memory["sources"].append({**memory["sources"][0], "id": "other-dump", "name": "WK-04.raw"})
    plugin = {"plugin_id": "windows.dumpfiles", "title": "Windows file objects", "attempt": 2}
    output = {
        "id": "2-0-0",
        "plugin_id": plugin["plugin_id"],
        "attempt": 2,
        "name": "network.log",
        "sha256": "b" * 64,
        "size": 8,
    }
    previous = {
        **selected,
        "id": "previous",
        "created": "2026-11-03T08:00:00+00:00",
        "results": [plugin],
        "files": [
            output,
            {
                **output,
                "id": "2-0-1",
                "name": "removed.log",
                "size": 20,
                "removed_at": "2026-11-03T11:00:00+00:00",
            },
        ],
        "events": [
            {
                "sequence": 1,
                "plugin_id": plugin["plugin_id"],
                "status": "complete",
                "time": "2026-11-03T09:00:00+00:00",
            }
        ],
    }
    oldest = {
        **selected,
        "id": "oldest",
        "created": "2026-11-02T08:00:00+00:00",
        "results": [plugin],
        "files": [{**output, "name": "audit.log", "size": 13}],
    }
    unrelated = {
        **oldest,
        "id": "unrelated",
        "source_id": "other-dump",
        "files": [{**output, "name": "unrelated.log", "size": 40}],
    }
    memory["runs"].extend([previous, oldest, unrelated])

    def file_actions(route):
        if route.request.method == "DELETE":
            output["removed_at"] = "2026-11-04T10:00:00+00:00"
            route.fulfill(status=204)
        else:
            route.fulfill(
                body="evidence",
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Disposition": 'attachment; filename="network.log"',
                },
            )

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(f"{endpoint}/runs/previous/files/2-0-0", file_actions)
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_text("Extracted files", exact=True).click(timeout=1500)
        runs = page.get_by_role("combobox", name="Run", exact=True)
        expect(runs).to_have_value("run")
        all_runs = page.get_by_role("checkbox", name="All runs for this image", exact=True)
        inventory = page.get_by_role("table", name="Extracted files", exact=True)
        total = page.get_by_role("status", name="Extracted files total", exact=True)
        expect(all_runs).not_to_be_checked()
        expect(inventory).to_contain_text("No extracted files in this run.")
        expect(total).to_have_text("0 files · 0 bytes", timeout=1500)
        all_runs.check()
        expect(total).to_have_text("2 files · 21 bytes")
        network = inventory.get_by_role("row").filter(has_text="network.log")
        audit = inventory.get_by_role("row").filter(has_text="audit.log")
        expect(network).to_contain_text("Windows file objects")
        expect(network.locator("time")).to_have_attribute("datetime", "2026-11-03T09:00:00+00:00")
        expect(audit.locator("time")).to_have_attribute("datetime", "2026-11-02T08:00:00+00:00")
        expect(inventory).not_to_contain_text("removed.log")
        expect(inventory).not_to_contain_text("unrelated.log")
        with page.expect_download() as downloaded:
            network.get_by_role("link", name="network.log", exact=True).click()
        assert downloaded.value.path().read_bytes() == b"evidence"
        page.once("dialog", lambda dialog: dialog.accept())
        network.get_by_role("button", name="Remove extracted file network.log", exact=True).click()
        expect(network).to_have_count(0)
        expect(audit).to_be_visible()
        expect(total).to_have_text("1 file · 13 bytes")
        expect(runs).to_have_value("run")
        page.get_by_role("combobox", name="Image", exact=True).select_option("other-dump")
        expect(inventory).to_contain_text("unrelated.log")
        expect(audit).to_have_count(0)
        expect(total).to_have_text("1 file · 40 bytes")


def test_memory_plugin_statistics_follow_the_selected_image_and_can_retry(server):
    name = "Memory plugin statistics"
    case, memory, _ = memory_fixture(server, name)
    endpoint = f"{case}/memory"
    memory["sources"].append({**memory["sources"][0], "id": "other", "name": "WK-04.raw"})
    outcomes = {"complete": 1, "empty": 1, "partial": 1, "error": 1, "timeout": 1}
    zeroes = dict.fromkeys(outcomes, 0)
    requests = []

    def statistics(route):
        source = route.request.url.split("/")[-2]
        requests.append(source)
        if source == "other" and requests.count(source) == 1:
            route.fulfill(status=503, json={"detail": "Statistics temporarily unavailable."})
            return
        categories = (
            [
                {
                    "name": "Network",
                    "plugin_count": 4,
                    "row_count": 0,
                    "statuses": {**outcomes, "complete": 0},
                },
                {
                    "name": "Processes",
                    "plugin_count": 1,
                    "row_count": 42,
                    "statuses": {**zeroes, "complete": 1},
                },
            ]
            if source == "dump"
            else []
        )
        route.fulfill(
            json={
                "source_id": source,
                "plugin_count": 5 if categories else 0,
                "row_count": 42 if categories else 0,
                "statuses": outcomes if categories else zeroes,
                "categories": categories,
                "plugins": [],
            }
        )

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(f"{endpoint}/sources/*/statistics", statistics)
        page.get_by_role("tab", name="Memory", exact=True).click()
        expect(page.get_by_label("Image", exact=True)).to_have_value("dump")
        table = page.get_by_role("table", name="Plugin outcomes by category", exact=True)
        expect(table).to_be_hidden()
        assert requests == []
        page.get_by_text("Plugin statistics", exact=True).click(timeout=1500)
        expect(table.get_by_role("columnheader")).to_have_text(
            [
                "Category",
                "Plugins",
                "Complete",
                "No rows",
                "Partial",
                "Failed",
                "Timed out",
                "Rows",
            ],
        )
        expect(table.get_by_role("row", name="Total 5 1 1 1 1 1 42", exact=True)).to_be_visible()
        expect(table.get_by_role("row", name="Network 4 0 1 1 1 1 0", exact=True)).to_be_visible()
        expect(
            table.get_by_role("row", name="Processes 1 1 0 0 0 0 42", exact=True)
        ).to_be_visible()
        page.get_by_label("Image", exact=True).select_option("other")
        expect(page.get_by_text("Statistics temporarily unavailable.", exact=True)).to_be_visible()
        expect(table).to_be_hidden()
        page.get_by_role("button", name="Retry statistics", exact=True).click()
        expect(page.get_by_text("No plugin results for this image.", exact=True)).to_be_visible()
        expect(table).to_be_hidden()
        assert requests == ["dump", "other", "other"]


def test_memory_retires_extractions_and_yara_outputs_without_erasing_the_receipts(server):
    name = "Memory removal controls"
    case, memory, extraction = memory_fixture(server, name, operation="extract")
    endpoint = f"{case}/memory"
    file = {"id": "artifact-1", "name": "triage.txt", "size": 8, "sha256": "a" * 64}
    extraction["files"].append(file)
    result = {
        "plugin_id": "windows.vadyarascan",
        "title": "YARA matches",
        "status": "complete",
        "file": "matches.csv",
        "row_count": 1,
        "sha256": "b" * 64,
    }
    scan = {**extraction, "id": "scan", "operation": "yara", "files": [], "results": [result]}
    memory["runs"].append(scan)

    def remove_file(route):
        assert route.request.method == "DELETE"
        file["removed_at"] = "2026-11-02T08:00:00Z"
        route.fulfill(status=204)

    def remove_scan(route):
        assert route.request.method == "DELETE"
        scan["removed_at"] = result["removed_at"] = "2026-11-02T09:00:00Z"
        route.fulfill(status=204)

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(f"{endpoint}/runs/run/files/artifact-1", remove_file)
        page.route(f"{endpoint}/runs/scan", remove_scan)
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_text("Extracted files", exact=True).click()
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="Remove extracted file triage.txt", exact=True).click(
            timeout=1500
        )
        expect(page.get_by_role("row").filter(has_text="triage.txt")).to_have_count(0)
        assert file["removed_at"] == "2026-11-02T08:00:00Z"
        page.get_by_role("combobox", name="Run", exact=True).select_option("scan")
        page.get_by_role("tab", name="Investigate", exact=True).click()
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="Clear YARA results…", exact=True).click()
        scan_row = page.get_by_role("row").filter(has_text="YARA matches")
        expect(scan_row).to_contain_text("Removed")
        expect(scan_row.get_by_role("link")).to_have_count(0)
        expect(page.get_by_role("button", name="Run journal…", exact=True)).to_be_enabled()


def test_memory_library_copies_and_exports_a_saved_yara_set(server):
    name = "Memory YARA set copy"
    case, memory, _ = memory_fixture(server, name)
    endpoint = f"{case}/memory"
    rule = {"id": "one", "name": "Training marker", "enabled": True}
    sets = [{"id": "original", "name": "Training set", "enabled": True, "rules": [rule]}]

    def copy(route):
        assert route.request.post_data_json == {"name": "Copy of training set"}
        saved = {**sets[0], "id": "copy", "name": "Copy of training set"}
        sets.append(saved)
        route.fulfill(json=saved)

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/yara-rules",
            lambda route: route.fulfill(json={"rules": [rule], "sets": sets}),
        )
        page.route(f"{endpoint}/yara-sets/original/copy", copy)
        page.route(
            f"{endpoint}/yara-sets/copy/download",
            lambda route: route.fulfill(
                body="rule Training { condition: true }\n",
                headers={
                    "Content-Type": "text/plain",
                    "Content-Disposition": 'attachment; filename="training-set.yar"',
                },
            ),
        )
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="YARA library…", exact=True).click()
        library = page.get_by_role("dialog", name="YARA library")
        library.get_by_label("Library", exact=True).select_option("sets")
        library.get_by_label("Saved item", exact=True).select_option("original")
        library.get_by_role("button", name="Copy as…", exact=True).click(timeout=1500)
        prompt = page.locator("#ask-modal")
        prompt.get_by_label("New name", exact=True).fill("Copy of training set")
        prompt.get_by_role("button", name="OK", exact=True).click()
        expect(library.get_by_label("Saved item", exact=True)).to_have_value("copy")
        with page.expect_download() as downloaded:
            library.get_by_role("button", name="Download rule set", exact=True).click()
        assert downloaded.value.suggested_filename == "training-set.yar"
        assert b"rule Training" in downloaded.value.path().read_bytes()


def test_memory_yara_library_imports_an_explicit_public_github_url(server):
    name = "Memory YARA import from GitHub"
    case, memory, _ = memory_fixture(server, name)
    endpoint = f"{case}/memory"
    library_data = {"rules": [], "sets": []}
    github = "https://github.com/example/training-rules"

    def imported(route):
        assert route.request.post_data_json == {"url": github}
        rule = {"id": "training", "name": "Training rule", "enabled": True}
        group = {"id": "from-github", "name": "Training rules", "rules": [rule], "enabled": True}
        library_data["rules"].append(rule)
        library_data["sets"].append(group)
        route.fulfill(json={"rules": [rule], "set": group, "skipped": []})

    with browser_page(server[0], name) as page:
        page.route(
            "**/health", lambda route: route.fulfill(json={"version": "test", "offline": False})
        )
        page.route("**/api/version", lambda route: route.fulfill(json={"available": False}))
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(f"{endpoint}/yara-rules", lambda route: route.fulfill(json=library_data))
        page.route(f"{endpoint}/yara-rules/import/github", imported)
        page.reload()
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=name, exact=True).dblclick()
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="YARA library…", exact=True).click()
        library = page.get_by_role("dialog", name="YARA library")
        library.get_by_role("button", name="Import from GitHub…", exact=True).click(timeout=1500)
        prompt = page.locator("#ask-modal")
        prompt.get_by_label("Public GitHub URL", exact=True).fill(github)
        prompt.get_by_role("button", name="OK", exact=True).click()
        expect(library.get_by_label("Library", exact=True)).to_have_value("sets")
        expect(library.get_by_label("Saved item", exact=True)).to_have_value("from-github")
        expect(library.get_by_role("status")).to_contain_text("1 rule imported")


def test_memory_yara_library_keeps_the_origin_of_a_local_rule_file(server):
    name = "Memory local YARA evidence"
    case, memory, _ = memory_fixture(server, name)
    endpoint = f"{case}/memory"
    content = b"rule Training { condition: true }\n"
    rule = {
        "id": "training",
        "name": "training",
        "enabled": True,
        "origin": {"type": "file", "name": "training.yara"},
    }
    rules = []

    def imported(route):
        assert route.request.method == "POST"
        assert httpx.URL(route.request.url).params["name"] == "training.yara"
        assert route.request.post_data_buffer == content
        rules.append(rule)
        route.fulfill(json=rule)

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/yara-rules", lambda route: route.fulfill(json={"rules": rules, "sets": []})
        )
        page.route(f"{endpoint}/yara-rules/import?**", imported)
        page.route(
            f"{endpoint}/yara-rules/training/download", lambda route: route.fulfill(body=content)
        )
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="YARA library…", exact=True).click()
        library = page.get_by_role("dialog", name="YARA library")
        library.get_by_label("Load a rule file", exact=True).set_input_files(
            {
                "name": "training.yara",
                "mimeType": "application/octet-stream",
                "buffer": content,
            }
        )
        expect(library.get_by_label("Rule source", exact=True)).to_have_value(content.decode())
        library.get_by_role("button", name="Save", exact=True).click()
        expect(library.get_by_label("Saved item", exact=True)).to_have_value(
            "training", timeout=1500
        )
        expect(library.get_by_role("status")).to_contain_text("Rule imported")


def test_memory_symbol_dialog_reports_a_blocked_removal_then_refreshes(server):
    name = "Memory symbol removal"
    case, memory, _ = memory_fixture(server, name)
    endpoint = f"{case}/memory"
    metadata = {"id": "symbols", "name": "kernel.json", "os": "windows", "sha256": "a" * 64}
    memory["symbols"].append(metadata)
    ready = False

    def remove(route):
        nonlocal ready
        assert route.request.method == "DELETE"
        if not ready:
            ready = True
            route.fulfill(status=409, json={"detail": "A paused run still uses these symbols."})
        else:
            memory["symbols"].clear()
            route.fulfill(status=204)

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(f"{endpoint}/symbols/symbols", remove)
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="Symbols…", exact=True).click()
        dialog = page.get_by_role("dialog", name="Memory symbols")
        control = dialog.get_by_role("button", name="Remove symbols kernel.json", exact=True)
        page.once("dialog", lambda dialog: dialog.accept())
        control.click(timeout=1500)
        expect(dialog.get_by_role("status")).to_contain_text(
            "A paused run still uses these symbols."
        )
        expect(control).to_be_enabled()
        page.once("dialog", lambda dialog: dialog.accept())
        control.click()
        expect(dialog.get_by_text("kernel.json", exact=True)).to_have_count(0)
