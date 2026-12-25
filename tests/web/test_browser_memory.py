"""Memory outputs use the case's existing investigation grid."""

import os
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from _audit import pick_import_source
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def test_empty_memory_workspace_keeps_controls_and_status_stacked(server):
    name = "Memory before acquisition"
    identifier = make_case(server, name, "Hostname\nWK-03\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    with browser_page(server[0], name, width=1000) as page:
        legacy = []

        def watch_unversioned_asset(route):
            legacy.append(route.request.url)
            route.continue_()

        for asset in ("app.css", "app.js"):
            page.route(f"{server[0]}/static/{asset}", watch_unversioned_asset)
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={"available": True, "sources": [], "runs": [], "symbols": []}
            ),
        )
        page.reload(wait_until="load")
        assert not legacy, f"The workspace requested assets retained from older releases: {legacy}"
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=name, exact=True).dblclick()
        expect(page.locator("#casecombo-label")).to_have_text(name)
        page.get_by_role("tab", name="Memory", exact=True).click()
        memory = page.get_by_role("tabpanel", name="Memory", exact=True)
        status = memory.get_by_text("No memory image in this case.", exact=True)
        expect(status).to_be_visible()
        expect(memory.get_by_role("button", name="Add image…", exact=True)).to_be_enabled()
        expect(memory.get_by_role("button", name="Run analysis…", exact=True)).to_be_disabled()
        tools = memory.locator("#memory-image-menu > summary")
        tools.focus()
        tools.press("Enter")
        expect(memory.get_by_role("button", name="Symbols…", exact=True)).to_be_visible()
        tools.press("Escape")
        expect(memory.get_by_role("button", name="Symbols…", exact=True)).to_be_hidden()
        expect(tools).to_be_focused()
        for panel in ["run-tools", "statistics", "explore-view", "results", "files"]:
            expect(memory.locator(f"#memory-{panel}")).to_be_hidden()

        for width, compact in [(1000, False), (470, True)]:
            page.set_viewport_size({"width": width, "height": 800})
            expect(page.locator(".app.compact-workspace")).to_have_count(int(compact))
            layout = memory.evaluate("""panel => ({
                toolbarBottom: panel.querySelector(".filterbar").getBoundingClientRect().bottom,
                statusTop: panel.querySelector("#memory-status").getBoundingClientRect().top,
                scrollWidth: panel.scrollWidth,
                clientWidth: panel.clientWidth,
            })""")
            assert layout["statusTop"] >= layout["toolbarBottom"]
            assert layout["scrollWidth"] <= layout["clientWidth"]


def test_memory_result_uses_the_native_analysis_grid(server):
    name = "Memory grid triage"
    identifier = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    base = f"{server[0]}/api/cases/{identifier}"
    httpx.post(
        f"{base}/upload",
        files={"file": ("processes.csv", "PID,Image\n4,System\n3448,inventory.exe\n", "text/csv")},
    ).raise_for_status()
    analyses = httpx.get(base).raise_for_status().json()["analyses"]
    output = next(item for item in analyses if item["label"] == "processes.csv")

    with browser_page(server[0], name) as page:
        page.evaluate("window.originalAnalysisPanel = document.querySelector('#analysis-view')")
        page.route(
            f"{base}/memory",
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": [
                        {
                            "id": "dump",
                            "name": "WK-03.raw",
                            "os": "windows",
                            "size": 4096,
                            "sha256": "a" * 64,
                        }
                    ],
                    "runs": [
                        {
                            "id": "run",
                            "source_id": "dump",
                            "status": "complete",
                            "operation": "plugins",
                            "plugins": [{"id": "windows.pslist", "parameters": {}}],
                            "results": [
                                {
                                    "plugin_id": "windows.pslist",
                                    "title": "Process list",
                                    "status": "complete",
                                    "analysis_index": output["index"],
                                    "recorded_path": output["recorded_path"],
                                    "row_count": 2,
                                }
                            ],
                            "files": [],
                            "progress": {},
                            "error": "",
                        }
                    ],
                    "symbols": [],
                }
            ),
        )
        page.get_by_role("tab", name="Memory", exact=True).click(timeout=1500)
        page.get_by_role("button", name="Open Process list", exact=True).click()
        expect(page.get_by_role("tab", name="Memory", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(page.locator("#body")).to_contain_text("inventory.exe")
        assert page.evaluate(
            "document.querySelector('#analysis-view') === window.originalAnalysisPanel"
        )
        page.get_by_role("button", name="Grid", exact=True).click()
        expect(
            page.locator("#grid-menu").get_by_role("button", name="Group by…", exact=True)
        ).to_be_visible()
        expect(
            page.locator("#grid-menu").get_by_role("button", name="Grid preferences…", exact=True)
        ).to_be_visible()
        page.locator("#grid-menu").get_by_role("button", name="Group by…", exact=True).click()
        page.locator("#group-levels").get_by_role("checkbox", name="Image", exact=True).check(
            timeout=1500
        )
        page.get_by_role("button", name="Apply grouping", exact=True).click()
        groups = page.locator("#body tr[data-group]")
        expect(groups).to_have_count(2)
        expect(groups.filter(has_text="inventory.exe").locator(".group-count")).to_have_text("1")
        page.get_by_role("button", name="Grid", exact=True).click()
        page.locator("#grid-menu").get_by_role("button", name="Group by…", exact=True).click()
        page.get_by_role("button", name="Remove grouping", exact=True).click()
        expect(page.locator("#body tr[data-row]")).to_have_count(2)
        page.keyboard.press("Escape")

        page.get_by_role("button", name="Filter comparison for Image: Contains").click()
        page.locator('#filter-operators [data-fop-choose="contains"]').click()
        page.get_by_role("textbox", name="Filter Image", exact=True).fill("inventory")
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        expect(page.locator("#body")).to_contain_text("inventory.exe")
        expect(page.get_by_role("button", name="Bookmarks", exact=True)).to_be_visible()

        page.get_by_role("tab", name="Analyses", exact=True).click()
        page.locator("#tree").get_by_text("events.csv", exact=True).click()
        expect(page.locator("#body")).to_contain_text("analyst")
        page.get_by_role("tab", name="Memory", exact=True).click()
        expect(page.locator("#body")).to_contain_text("inventory.exe")
        expect(page.locator("#body")).not_to_contain_text("analyst")
        page.get_by_role("textbox", name="Filter Image", exact=True).fill("inventory")
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        page.get_by_role("button", name="← Back to results", exact=True).click()
        opener = page.get_by_role("button", name="Open Process list", exact=True)
        expect(opener).to_be_focused()
        search = page.get_by_role("searchbox", name="Filter plugin results", exact=True)
        search.fill("missing plugin")
        expect(opener).to_be_hidden()
        expect(page.get_by_text("No plugin results match these filters.")).to_be_visible()
        search.fill("Process")
        expect(opener).to_be_visible()
        opener.press("Enter")
        expect(page.locator("#body")).to_contain_text("inventory.exe")
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        expect(page.get_by_role("textbox", name="Filter Image", exact=True)).to_have_value(
            "inventory"
        )


@pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")
def test_import_evidence_registers_a_memory_image(server):
    name = "Memory image import"
    identifier = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"

    with browser_page(server[0], name) as page:
        pick_import_source(page, "memory-import")
        dialog = page.get_by_role("dialog", name="Add memory image")
        expect(dialog).to_be_visible()
        dialog.get_by_label("Memory image file").set_input_files(
            {
                "name": "WK-03.raw",
                "mimeType": "application/octet-stream",
                "buffer": b"dummyRAM",
            }
        )
        with page.expect_response(
            lambda response: response.url.startswith(endpoint + "/sources?")
            and response.request.method == "POST"
        ) as imported:
            dialog.get_by_role("button", name="Add image", exact=True).click()
        assert imported.value.status == 201
        expect(page.get_by_role("tab", name="Memory", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(page.get_by_label("Image", exact=True).locator("option:checked")).to_have_text(
            "WK-03.raw"
        )
        evidence = httpx.get(endpoint).raise_for_status().json()["sources"]
        assert [(source["name"], source["sha256"]) for source in evidence] == [
            ("WK-03.raw", sha256(b"dummyRAM").hexdigest())
        ]


def test_memory_run_saves_plugin_parameters_and_supports_pause_resume(server):
    name = "Memory plugin run"
    identifier = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    run = {
        "id": "run",
        "source_id": "dump",
        "status": "running",
        "operation": "plugins",
        "plugins": [{"id": "windows.pslist", "parameters": {"pid": 3448}}],
        "results": [],
        "files": [],
        "progress": {},
        "error": "",
    }
    runs = []

    def create_run(route):
        fields = route.request.post_data_json
        assert fields["source_id"] == "dump"
        assert fields["operation"] == "plugins"
        assert fields["plugins"] == [{"id": "windows.pslist", "parameters": {"pid": 3448}}]
        assert fields["request_id"]
        runs.append(run)
        route.fulfill(json=run)

    def transition(route):
        action = route.request.url.rsplit("/", 1)[-1]
        run["status"] = {"pause": "paused", "resume": "running", "cancel": "cancelled"}[action]
        if action == "pause":
            run["progress"] = {"completed": 1, "total": 2}
            run["results"] = [
                {
                    "plugin_id": "windows.pslist",
                    "title": "Process list",
                    "status": "complete",
                    "analysis_index": 0,
                    "row_count": 1,
                }
            ]
        route.fulfill(json=run)

    with browser_page(server[0], name) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": [
                        {
                            "id": "dump",
                            "name": "WK-03.raw",
                            "os": "windows",
                            "size": 8,
                            "sha256": "a" * 64,
                        }
                    ],
                    "runs": runs,
                    "symbols": [],
                }
            ),
        )
        page.route(
            f"{endpoint}/catalog?os=windows",
            lambda route: route.fulfill(
                json={
                    "plugins": [
                        {
                            "id": "windows.pslist",
                            "title": "Process list",
                            "category": "Processes",
                            "parameters": {"pid": {"type": "integer", "title": "PID"}},
                        }
                    ],
                }
            ),
        )
        page.route(f"{endpoint}/runs", create_run)
        page.route(f"{endpoint}/runs/run/*", transition)
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Run analysis…", exact=True).click(timeout=1500)
        dialog = page.get_by_role("dialog", name="Run memory analysis")
        dialog.get_by_role("checkbox", name="Process list", exact=True).check()
        dialog.get_by_role("spinbutton", name="PID", exact=True).fill("3448")
        dialog.get_by_role("button", name="Start analysis", exact=True).click()
        memory = page.get_by_role("tabpanel", name="Memory", exact=True)
        memory.get_by_role("button", name="Pause", exact=True).click()
        expect(memory.get_by_text("1 published result available", exact=False)).to_be_visible(
            timeout=1500
        )
        expect(memory.get_by_role("button", name="Open Process list", exact=True)).to_be_visible()
        memory.get_by_role("button", name="Resume", exact=True).click()
        memory.get_by_role("button", name="Cancel run", exact=True).click()
        expect(memory.get_by_label("Run", exact=True).locator("option:checked")).to_contain_text(
            "cancelled"
        )


def test_memory_explore_uses_recorded_parent_links(server):
    name = "Memory process lineage"
    identifier = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    with browser_page(server[0], name) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": [
                        {
                            "id": "dump",
                            "name": "WK-03.raw",
                            "os": "windows",
                            "size": 8,
                            "sha256": "a" * 64,
                        }
                    ],
                    "runs": [
                        {
                            "id": "run",
                            "source_id": "dump",
                            "status": "complete",
                            "operation": "plugins",
                            "results": [],
                            "files": [],
                            "error": "",
                            "progress": {},
                        }
                    ],
                    "symbols": [],
                }
            ),
        )
        page.route(
            f"{endpoint}/runs/run/explore?scope=source",
            lambda route: route.fulfill(
                json={
                    "nodes": [
                        {"id": "parent", "pid": 1600, "name": "explorer.exe", "offset": "0xff10"},
                        {"id": "child", "pid": 3448, "name": "inventory.exe", "offset": "0xff30"},
                    ],
                    "edges": [{"source": "parent", "target": "child", "type": "parent"}],
                }
            ),
        )
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("tab", name="Explore", exact=True).click(timeout=1500)
        row = page.get_by_role("row").filter(has_text="inventory.exe")
        expect(row).to_contain_text("explorer.exe (1600)")
        expect(row).to_contain_text("0xff30")
        explore = page.get_by_role("tab", name="Explore", exact=True)
        expect(explore).to_have_attribute("aria-selected", "true")
        explore.press("ArrowRight")
        expect(page.get_by_role("tab", name="Extracted files", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(page.get_by_role("table", name="Extracted files", exact=True)).to_contain_text(
            "No extracted files in this run."
        )
        page.get_by_role("tab", name="Investigate", exact=True).click()
        expect(page.locator("#memory-explore-view")).to_be_hidden()
        expect(page.locator("#memory-files")).to_be_hidden()


def test_memory_keeps_published_rows_available_when_some_plugins_fail(server):
    name = "Memory partially completed run"
    identifier = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    with browser_page(server[0], name) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": [
                        {
                            "id": "dump",
                            "name": "WK-03.raw",
                            "os": "windows",
                            "size": 8,
                            "sha256": "a" * 64,
                        }
                    ],
                    "runs": [
                        {
                            "id": "run",
                            "source_id": "dump",
                            "status": "complete",
                            "operation": "plugins",
                            "files": [],
                            "progress": {"completed": 2, "total": 2},
                            "results": [
                                {
                                    "plugin_id": "windows.pslist",
                                    "title": "Process list",
                                    "status": "complete",
                                    "analysis_index": 0,
                                    "row_count": 1,
                                },
                                {
                                    "plugin_id": "windows.netscan",
                                    "title": "Network scan",
                                    "status": "error",
                                    "row_count": 0,
                                    "error": "The network layer is unreadable.",
                                },
                            ],
                        }
                    ],
                    "symbols": [],
                }
            ),
        )
        page.get_by_role("tab", name="Memory", exact=True).click()
        expect(page.get_by_text("Completed with partial results", exact=False)).to_be_visible(
            timeout=1500
        )
        expect(page.get_by_text("The network layer is unreadable.", exact=True)).to_be_visible()
        page.get_by_role("button", name="Open Process list", exact=True).click()
        expect(page.locator("#body")).to_contain_text("analyst")


def test_missing_memory_symbols_guide_the_analyst_to_import(server):
    name = "Memory symbols"
    identifier = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    symbols = []

    def store_symbols(route):
        assert route.request.post_data_buffer == b"synthetic symbol bundle"
        item = {
            "id": "symbols",
            "name": "kernel.json",
            "os": "linux",
            "size": 23,
            "sha256": "b" * 64,
        }
        symbols.append(item)
        route.fulfill(json=item)

    with browser_page(server[0], name) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": [
                        {
                            "id": "dump",
                            "name": "WK-03.raw",
                            "os": "linux",
                            "size": 8,
                            "sha256": "a" * 64,
                        }
                    ],
                    "runs": [
                        {
                            "id": "run",
                            "source_id": "dump",
                            "status": "failed",
                            "operation": "plugins",
                            "results": [],
                            "files": [],
                            "error": "The memory image needs exact symbols.",
                            "progress": {},
                        }
                    ],
                    "symbols": symbols,
                }
            ),
        )
        page.route(f"{endpoint}/symbols?**", store_symbols)
        page.get_by_role("tab", name="Memory", exact=True).click()
        expect(
            page.get_by_text("The memory image needs exact symbols.", exact=True)
        ).to_be_visible()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="Symbols…", exact=True).click(timeout=1500)
        dialog = page.get_by_role("dialog", name="Memory symbols")
        dialog.get_by_label("Symbol file").set_input_files(
            {
                "name": "kernel.json",
                "mimeType": "application/octet-stream",
                "buffer": b"synthetic symbol bundle",
            }
        )
        dialog.get_by_role("button", name="Add symbols", exact=True).click()
        expect(dialog.get_by_text("kernel.json", exact=True)).to_be_visible()


@pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")
def test_memory_symbols_can_select_a_verified_zip_member(server):
    name = "Memory symbol package"
    identifier = make_case(server, name, "Hostname\nWK-03\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    stream = BytesIO()
    with ZipFile(stream, "w") as package:
        package.writestr("linux/other.json", '{"metadata":{"format":"6.2.0"}}')
        package.writestr("linux/kernel.json", '{"metadata":{"format":"6.2.0"}}')
    contents = stream.getvalue()

    with browser_page(server[0], name) as page:
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="Symbols…", exact=True).click()
        dialog = page.get_by_role("dialog", name="Memory symbols")
        dialog.get_by_label("Operating system").select_option("linux")
        dialog.get_by_label("Symbol file").set_input_files(
            {
                "name": "symbols.zip",
                "mimeType": "application/zip",
                "buffer": contents,
            }
        )
        dialog.get_by_label("Package SHA-256").fill(sha256(contents).hexdigest())
        dialog.get_by_role("button", name="Add symbols", exact=True).click()
        member = dialog.get_by_label("Symbol member")
        expect(member).to_be_focused()
        assert httpx.get(endpoint).raise_for_status().json()["symbols"] == []
        dialog.get_by_label("Package SHA-256").fill("a" * 64)
        expect(member).to_be_hidden()
        expect(dialog.get_by_role("status")).to_be_empty()
        dialog.get_by_label("Package SHA-256").fill(sha256(contents).hexdigest())
        dialog.get_by_role("button", name="Add symbols", exact=True).click()
        expect(member).to_be_focused()
        member.select_option(label="linux/kernel.json")
        dialog.get_by_role("button", name="Add symbols", exact=True).click()
        expect(dialog.get_by_text("kernel.json", exact=True)).to_be_visible()
        expect(dialog.get_by_label("Symbol member")).to_be_hidden()
        [item] = httpx.get(endpoint).raise_for_status().json()["symbols"]
        assert item["archive"]["member"] == "linux/kernel.json"
        assert item["archive"]["sha256"] == sha256(contents).hexdigest()


@pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")
def test_completed_symbol_upload_updates_a_reopened_dialog(server):
    name = "Memory symbol dialog reopen"
    identifier = make_case(server, name, "Hostname\nWK-03\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    stream = BytesIO()
    with ZipFile(stream, "w") as package:
        package.writestr("kernel.json", '{"metadata":{"format":"6.2.0"}}')
    contents = stream.getvalue()
    pending = []

    with browser_page(server[0], name) as page:
        page.route(f"{endpoint}/symbols/package?**", lambda route: pending.append(route))
        page.get_by_role("tab", name="Memory", exact=True).click()
        symbols = page.get_by_role("button", name="Symbols…", exact=True)
        page.locator("#memory-image-menu > summary").click()
        symbols.click()
        dialog = page.get_by_role("dialog", name="Memory symbols")
        file = dialog.get_by_label("Symbol file")
        file.set_input_files(
            {"name": "symbols.zip", "mimeType": "application/zip", "buffer": contents}
        )
        dialog.get_by_label("Package SHA-256").fill(sha256(contents).hexdigest())
        with page.expect_request(lambda request: "/symbols/package?" in request.url):
            dialog.get_by_role("button", name="Add symbols", exact=True).click()
        dialog.get_by_role("button", name="Close", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        symbols.click()
        file.set_input_files({"name": "new.json", "mimeType": "application/json", "buffer": b"{}"})
        [route] = pending
        route.fulfill(response=route.fetch())
        expect(dialog.get_by_text("kernel.json", exact=True)).to_be_visible()
        assert file.evaluate("input => input.files[0].name") == "new.json"


def test_large_memory_upload_resumes_at_the_confirmed_offset(server):
    name = "Memory large upload"
    identifier = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    chunk_size = 16 * 1024**2
    source = {
        "id": "dump",
        "name": "WK-03.raw",
        "os": "windows",
        "size": chunk_size + 1,
        "sha256": "a" * 64,
    }
    receipt = {
        "id": "upload",
        "name": source["name"],
        "os": "windows",
        "size": source["size"],
        "offset": 0,
    }
    sources = []
    pending_chunks = []
    verified = []

    def write_chunk(route):
        assert route.request.method == "PUT"
        offset = int(route.request.url.rsplit("/", 1)[-1])
        assert offset == receipt["offset"]
        body = route.request.post_data_buffer
        if offset == 0:
            assert len(body) == chunk_size and body[0] == 0xA5 and not any(body[1:])
            pending_chunks.append(route)
        else:
            assert body == b"\x3c"
            receipt["offset"] = source["size"]
            route.fulfill(json=receipt)
        verified.append((offset, len(body)))

    def complete(route):
        assert receipt["offset"] == source["size"]
        sources.append(source)
        route.fulfill(json=source)

    with browser_page(server[0], name) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": sources,
                    "runs": [],
                    "symbols": [],
                }
            ),
        )
        page.route(f"{endpoint}/uploads", lambda route: route.fulfill(json=receipt))
        page.route(f"{endpoint}/uploads/upload", lambda route: route.fulfill(json=receipt))
        page.route(f"{endpoint}/uploads/upload/chunks/*", write_chunk)
        page.route(f"{endpoint}/uploads/upload/complete", complete)
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Add image…", exact=True).click()
        dialog = page.get_by_role("dialog", name="Add memory image")
        dialog.get_by_label("Memory image file").evaluate(
            """(input, size) => {
            const transfer = new DataTransfer();
            const data = new Uint8Array(size);
            data[0] = 0xA5;
            data[size - 1] = 0x3C;
            transfer.items.add(new File([data], 'WK-03.raw'));
            input.files = transfer.files;
        }""",
            source["size"],
        )
        with page.expect_request(f"{endpoint}/uploads/upload/chunks/0"):
            dialog.get_by_role("button", name="Add image", exact=True).click()
        progress = dialog.get_by_role("progressbar", name="Memory image transfer")
        expect(progress).to_have_attribute("value", "0", timeout=1500)
        dialog.get_by_role("button", name="Pause upload", exact=True).click()
        dialog.get_by_role("button", name="Hide", exact=True).click()
        page.get_by_role("button", name="Jobs (1)", exact=True).click()
        page.get_by_role("button", name="WK-03.raw", exact=False).click()
        expect(dialog).to_be_visible()
        receipt["offset"] = chunk_size
        pending_chunks[0].fulfill(status=503, json={"detail": "The first acknowledgement was lost"})
        expect(progress).to_have_attribute("value", str(chunk_size))
        expect(dialog.get_by_role("status")).to_contain_text("Upload paused")
        dialog.get_by_role("button", name="Resume upload", exact=True).click()
        expect(page.get_by_label("Image", exact=True)).to_have_value("dump")
        assert verified == [(0, chunk_size), (chunk_size, 1)]


def test_memory_yara_run_references_selected_rule_revisions(server):
    name = "Memory YARA scope"
    identifier = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    runs = []

    def scan(route):
        fields = route.request.post_data_json
        assert fields["operation"] == "yara"
        assert fields["plugins"] == []
        assert fields["options"] == {"scope": "process", "rule_ids": ["training-rule"]}
        run = {
            "id": "scan",
            "source_id": "dump",
            "status": "queued",
            "operation": "yara",
            "results": [],
            "files": [],
            "progress": {},
            "error": "",
        }
        runs.append(run)
        route.fulfill(json=run)

    with browser_page(server[0], name) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": [
                        {
                            "id": "dump",
                            "name": "WK-03.raw",
                            "os": "windows",
                            "size": 8,
                            "sha256": "a" * 64,
                        }
                    ],
                    "runs": runs,
                    "symbols": [],
                }
            ),
        )
        page.route(
            f"{endpoint}/catalog?os=windows", lambda route: route.fulfill(json={"plugins": []})
        )
        page.route(
            f"{endpoint}/yara-rules",
            lambda route: route.fulfill(
                json={
                    "rules": [{"id": "training-rule", "name": "Training marker", "enabled": True}],
                    "sets": [],
                }
            ),
        )
        page.route(f"{endpoint}/runs", scan)
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Run analysis…", exact=True).click()
        dialog = page.get_by_role("dialog", name="Run memory analysis")
        dialog.get_by_label("Operation", exact=True).select_option("yara")
        dialog.get_by_label("YARA scope", exact=True).select_option("process", timeout=1500)
        dialog.get_by_label("Saved rules", exact=True).select_option("training-rule")
        dialog.get_by_role("button", name="Start analysis", exact=True).click()
        expect(page.get_by_label("Run", exact=True).locator("option:checked")).to_have_text(
            "yara · queued"
        )


def test_memory_image_can_be_attached_from_a_configured_connector(server):
    name = "Memory remote evidence"
    identifier = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    source = {"id": "remote", "name": "kernel.raw", "os": "windows", "size": 8, "sha256": "a" * 64}
    sources = []

    def attach(route):
        fields = route.request.post_data_json
        assert fields == {
            "connector_id": "lab",
            "key": "images/kernel.raw",
            "os": "windows",
            "destination": "",
        }
        sources.append(source)
        route.fulfill(json=source)

    with browser_page(server[0], name) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": sources,
                    "runs": [],
                    "symbols": [],
                }
            ),
        )
        page.route(
            f"{endpoint}/remote-connectors",
            lambda route: route.fulfill(json={"connectors": [{"id": "lab"}]}),
        )
        page.route(f"{endpoint}/sources/remote", attach)
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Add image…", exact=True).click()
        dialog = page.get_by_role("dialog", name="Add memory image")
        dialog.get_by_label("Remote connector", exact=True).select_option("lab", timeout=1500)
        dialog.get_by_label("Object key", exact=True).fill("images/kernel.raw")
        dialog.get_by_role("button", name="Add image", exact=True).click()
        expect(page.get_by_label("Image", exact=True)).to_have_value("remote")


def test_memory_yara_library_saves_a_reusable_rule(server):
    name = "Memory YARA library"
    identifier = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    rules = []
    initial = []

    def library(route):
        if route.request.method == "GET":
            if not initial:
                initial.append(route)
            else:
                route.fulfill(json={"rules": rules, "sets": []})
        else:
            fields = route.request.post_data_json
            assert fields == {
                "name": "Training rule",
                "text": "rule Lab { condition: true }",
                "enabled": True,
            }
            rule = {"id": "training", "validation": "compiled", **fields}
            rules.append(rule)
            route.fulfill(json=rule)

    with browser_page(server[0], name) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": [],
                    "runs": [],
                    "symbols": [],
                }
            ),
        )
        page.route(f"{endpoint}/yara-rules", library)
        page.route(
            f"{endpoint}/yara-rules/training/download",
            lambda route: route.fulfill(
                content_type="text/plain",
                body=rules[0]["text"],
            ),
        )
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        with page.expect_request(f"{endpoint}/yara-rules"):
            page.get_by_role("button", name="YARA library…", exact=True).click(timeout=1500)
        dialog = page.get_by_role("dialog", name="YARA library")
        expect(dialog.get_by_label("YARA name", exact=True)).to_be_disabled()
        expect(dialog.get_by_role("button", name="Save", exact=True)).to_be_disabled()
        initial[0].fulfill(json={"rules": [], "sets": []})
        dialog.get_by_label("YARA name", exact=True).fill("Training rule")
        dialog.get_by_label("Rule source", exact=True).fill("rule Lab { condition: true }")
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(
            dialog.get_by_label("Saved item", exact=True).locator("option:checked")
        ).to_have_text("Training rule")
        expect(dialog.get_by_label("Rule source", exact=True)).to_have_value(
            "rule Lab { condition: true }"
        )
        expect(dialog.get_by_role("status")).to_contain_text("saved")
