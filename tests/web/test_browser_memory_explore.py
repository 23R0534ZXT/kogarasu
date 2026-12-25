"""The memory process graph follows its recorded edges and opens native evidence rows."""

import hashlib

import httpx
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def memory_case(server, name):
    identifier = make_case(
        server,
        name,
        "PID,PPID,Image\n1600,0,explorer.exe\n3448,1600,inventory.exe\n4890,0,unrelated.exe\n",
    )
    case = f"{server[0]}/api/cases/{identifier}"
    analysis = httpx.get(case).raise_for_status().json()["analyses"][0]
    result = {
        "plugin_id": "windows.pstree",
        "status": "complete",
        "attempt": 1,
        "analysis_index": analysis["index"],
        "recorded_path": analysis["recorded_path"],
        "row_count": 3,
    }
    run = {
        "id": "run",
        "source_id": "dump",
        "status": "complete",
        "operation": "plugins",
        "results": [result],
        "files": [],
        "error": "",
        "progress": {},
    }
    state = {
        "available": True,
        "sources": [
            {"id": "dump", "name": "WK-03.raw", "os": "windows", "size": 8, "sha256": "a" * 64}
        ],
        "runs": [run],
        "symbols": [],
    }
    graph = {
        "nodes": [
            {
                "id": "parent",
                "pid": 1600,
                "ppid": 0,
                "name": "explorer.exe",
                "offset": "0xff10",
                "rows": [{"run_id": "run", "plugin": "windows.pstree", "row": 0}],
            },
            {
                "id": "child",
                "pid": 3448,
                "ppid": 1600,
                "name": "inventory.exe",
                "offset": "0xff30",
                "rows": [{"run_id": "run", "plugin": "windows.pstree", "row": 1}],
            },
            {
                "id": "outside",
                "pid": 4890,
                "ppid": 0,
                "name": "unrelated.exe",
                "offset": "0xaa30",
                "parent_status": "ambiguous",
            },
        ],
        "edges": [{"source": "parent", "target": "child", "type": "parent"}],
    }
    return f"{case}/memory", state, graph


def open_explore(page):
    page.get_by_role("tab", name="Memory", exact=True).click()
    page.get_by_role("tab", name="Explore", exact=True).click()
    return page.get_by_role("region", name="Process graph canvas")


def test_explore_pages_large_graphs_and_finds_published_rows_outside_the_preview(server):
    name = "Explore large published inventory"
    endpoint, memory, graph = memory_case(server, name)
    graph["nodes"] = [
        {"id": f"entry-{i}", "pid": i, "name": f"process-{i:04d}"} for i in range(1, 1201)
    ]
    graph["edges"] = []
    calls = []

    def records(route):
        from urllib.parse import parse_qs, urlsplit

        params = parse_qs(urlsplit(route.request.url).query)
        calls.append(params)
        row_id = 625 if params.get("query") == ["unique tail record"] else 1
        route.fulfill(
            json={
                "results": [
                    {
                        "key": "plugin",
                        "title": "Custom plugin",
                        "rows": 625,
                        "run_id": "run",
                        "attempt": 1,
                    }
                ]
                if "catalog" in params
                else None,
                "rows": [
                    {
                        "result": "plugin",
                        "title": "Custom plugin",
                        "row_id": row_id,
                        "kind": "context",
                        "fields": {"Name": "unique tail record"},
                        "matches": [],
                        "reference": {"run_id": "run", "plugin": "custom", "row_id": row_id},
                    }
                ],
                "next": None,
            }
        )

    with browser_page(server[0], name, width=1280) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/runs/run/explore?scope=source", lambda route: route.fulfill(json=graph)
        )
        page.route(f"{endpoint}/runs/run/explore/records?*", records)
        canvas = open_explore(page)
        cards = canvas.locator(".memory-explore-node")
        expect(cards).to_have_count(96)
        for _ in range(3):
            page.get_by_role("button", name="Next graph page").click()
        expect(
            canvas.get_by_role("button", name="process-0289 · PID 289", exact=True)
        ).to_have_count(1)
        expect(cards).to_have_count(96)
        page.get_by_role("searchbox", name="Filter processes").fill("process-1200")
        expect(
            canvas.get_by_role("button", name="process-1200 · PID 1200", exact=True)
        ).to_have_count(1)
        page.get_by_role("button", name="All plugin records").click()
        expect(page.get_by_role("combobox", name="Published plugin result")).to_contain_text(
            "Custom plugin"
        )
        page.get_by_role("searchbox", name="Search all plugin records").fill("unique tail record")
        page.get_by_role("button", name="Search records").click()
        record = (
            page.get_by_role("table", name="Published plugin records").get_by_role("row").nth(1)
        )
        expect(record).to_contain_text("625")
        assert calls[-1]["query"] == ["unique tail record"]
        record.get_by_role("button", name="Show on graph").click()
        expect(canvas.get_by_role("button", name="unique tail record", exact=True)).to_be_focused()
        expect(cards).to_have_count(1)


def test_explore_follows_recorded_neighbors_and_opens_the_exact_native_row(server):
    name = "Memory graph evidence"
    endpoint, memory, graph = memory_case(server, name)
    with browser_page(server[0], name, width=1280) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/runs/run/explore?scope=source", lambda route: route.fulfill(json=graph)
        )
        page.evaluate("window.nativeMemoryEvidenceGrid = document.querySelector('#analysis-view')")
        canvas = open_explore(page)
        child = canvas.get_by_role("button", name="inventory.exe · PID 3448", exact=True)
        child.click(timeout=1500)
        details = page.get_by_role("complementary", name="Selected process")
        expect(details).to_contain_text("0xff30")
        expect(
            details.get_by_role("button", name="explorer.exe · PID 1600", exact=True)
        ).to_be_visible()
        child.press("ArrowLeft")
        expect(
            canvas.get_by_role("button", name="explorer.exe · PID 1600", exact=True)
        ).to_be_focused()
        expect(
            details.get_by_role("button", name="inventory.exe · PID 3448", exact=True)
        ).to_be_visible()
        details.get_by_role("button", name="inventory.exe · PID 3448", exact=True).click()
        details.get_by_role("button", name="Open source row 2", exact=True).click()
        expect(page.get_by_role("tab", name="Analyses", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(page.locator('#body tr[data-row="2"]')).to_be_focused()
        expect(page.locator('#body tr[data-row="2"]')).to_contain_text("inventory.exe")
        page.get_by_role("button", name="← Back to Explore", exact=True).click()
        expect(page.get_by_role("tab", name="Explore", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(child).to_be_focused()
        page.get_by_role("combobox", name="Graph layout", exact=True).select_option("map")
        expect(child).to_have_attribute("aria-pressed", "true")
        expect(details).to_contain_text("0xff30")
        page.get_by_role("tab", name="Investigate", exact=True).click()
        page.get_by_role("tab", name="Explore", exact=True).click()
        expect(child).to_have_attribute("aria-pressed", "true")
        assert page.evaluate(
            "document.querySelector('#analysis-view') === window.nativeMemoryEvidenceGrid"
        )


def test_explore_opens_pstree_claim_as_evidence_without_linking_a_conflicting_parent(server):
    name = "Memory graph conflicting parent"
    endpoint, memory, graph = memory_case(server, name)
    graph["edges"] = []
    result = memory["runs"][0]["results"][0]
    graph["nodes"][1].update(
        parent_status="unresolved_time",
        reported_parent={
            "pid": 1600,
            "name": "explorer.exe",
            "reference": {
                "run_id": "run",
                "source_id": "dump",
                "plugin": result["plugin_id"],
                "attempt": result["attempt"],
                "recorded_path": result["recorded_path"],
                "row_id": 1,
                "path": "0",
            },
        },
    )
    with browser_page(server[0], name, width=1280) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/runs/run/explore?scope=source", lambda route: route.fulfill(json=graph)
        )
        canvas = open_explore(page)
        canvas.get_by_role("button", name="inventory.exe · PID 3448", exact=True).click(
            timeout=1500
        )
        details = page.get_by_role("complementary", name="Selected process")
        expect(details).to_contain_text("Parent timestamps conflict", timeout=1500)
        expect(details).to_contain_text("explorer.exe · PID 1600")
        expect(details.get_by_role("heading", name="Recorded parent", exact=True)).to_have_count(0)
        details.get_by_role("button", name="Open PsTree parent row 1", exact=True).press("Enter")
        expect(page.get_by_role("tab", name="Analyses", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(page.locator('#body tr[data-row="1"]')).to_be_focused()
        expect(page.locator('#body tr[data-row="1"]')).to_contain_text("explorer.exe")


def test_explore_filters_and_resets_the_canvas_without_crossing_run_scope(server):
    name = "Memory graph filters"
    endpoint, memory, graph = memory_case(server, name)
    first = memory["runs"][0]
    memory["runs"].append({**first, "id": "second", "operation": "timeline"})
    entered = []

    with browser_page(server[0], name, width=1280) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/runs/run/explore?scope=source", lambda route: route.fulfill(json=graph)
        )
        page.route(
            f"{endpoint}/runs/second/explore?scope=source", lambda route: entered.append(route)
        )
        canvas = open_explore(page)
        anchor = canvas.get_by_role("button", name="inventory.exe · PID 3448", exact=True)
        expect(anchor).to_be_visible(timeout=1500)
        before = anchor.bounding_box()["width"]
        page.get_by_role("button", name="Zoom in", exact=True).click()
        assert anchor.bounding_box()["width"] > before
        page.get_by_role("searchbox", name="Filter processes", exact=True).fill("3448")
        expect(
            canvas.get_by_role("button", name="unrelated.exe · PID 4890", exact=True)
        ).to_have_count(0)
        page.get_by_role("button", name="Reset view", exact=True).click()
        expect(page.get_by_role("searchbox", name="Filter processes", exact=True)).to_have_value("")
        expect(
            canvas.get_by_role("button", name="unrelated.exe · PID 4890", exact=True)
        ).to_be_visible()
        assert anchor.bounding_box()["width"] == before

        with page.expect_request(f"{endpoint}/runs/second/explore?scope=source"):
            page.get_by_role("combobox", name="Run", exact=True).select_option("second")
        page.get_by_role("combobox", name="Run", exact=True).select_option("run")
        entered[0].fulfill(
            json={"nodes": [{"id": "stale", "name": "wrong-run", "pid": 1}], "edges": []}
        )
        page.get_by_role("tab", name="Explore", exact=True).click()
        expect(anchor).to_be_visible()
        expect(canvas.get_by_text("wrong-run", exact=True)).to_have_count(0)

        page.set_viewport_size({"width": 470, "height": 844})
        expect(canvas).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_explore_pans_and_navigates_to_linked_artifacts_without_inventing_a_pid_match(server):
    name = "Memory graph related artifacts"
    endpoint, memory, graph = memory_case(server, name)
    published = memory["runs"][0]["results"][0]
    case = endpoint.split("/")[-2]
    graph["entities"] = [
        {
            "id": "connection",
            "name": "192.0.2.44:443",
            "kind": "socket",
            "pid": 3448,
            "fields": {"State": "ESTABLISHED"},
            "process_status": "linked",
            "rows": [
                {
                    "case_id": case,
                    "source_id": "dump",
                    "run_id": "run",
                    "plugin": "windows.pstree",
                    "attempt": 1,
                    "row_id": 2,
                    "recorded_path": published["recorded_path"],
                }
            ],
        },
        {
            "id": "pid-only",
            "name": "192.0.2.55:443",
            "kind": "socket",
            "pid": 3448,
            "fields": {"State": "CLOSED"},
            "process_status": "unverified",
        },
    ]
    graph["relationships"] = [
        {"source": "child", "target": "connection", "type": "owns", "basis": "pid-and-time"}
    ]
    with browser_page(server[0], name, width=1280) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(
            f"{endpoint}/runs/run/explore?scope=source", lambda route: route.fulfill(json=graph)
        )
        canvas = open_explore(page)
        child = canvas.get_by_role("button", name="inventory.exe · PID 3448", exact=True)
        entity = canvas.get_by_role("button", name="192.0.2.44:443", exact=True)
        child.click()
        child.press("ArrowRight")
        expect(entity).to_be_focused(timeout=1500)
        properties = page.get_by_role("complementary", name="Selected artifact")
        expect(properties).to_contain_text("Matching PID and time")
        expect(
            properties.get_by_role("button", name="Open source row 2", exact=True)
        ).to_be_visible()
        entity.press("ArrowLeft")
        expect(child).to_be_focused()
        page.get_by_role("button", name="Show related", exact=True).click()
        page.get_by_role("combobox", name="Relationship depth", exact=True).select_option("1")
        expect(entity).to_be_visible()
        expect(canvas.get_by_role("button", name="192.0.2.55:443", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Reset view", exact=True).click()
        canvas.get_by_role("button", name="192.0.2.55:443", exact=True).click()
        expect(properties).to_contain_text("PID only")
        expect(
            properties.get_by_role("button", name="inventory.exe · PID 3448", exact=True)
        ).to_have_count(0)
        for _ in range(4):
            page.get_by_role("button", name="Zoom in", exact=True).click()
        canvas.evaluate("element => element.scrollTo(0, 0)")
        bounds = canvas.bounding_box()
        x, y = bounds["x"] + 300, bounds["y"] + bounds["height"] - 34
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x - 100, y, steps=4)
        page.mouse.up()
        assert canvas.evaluate("element => element.scrollLeft") >= 90


def test_explore_pivots_to_another_run_on_the_same_image_and_can_show_only_the_selected_run(server):
    from fireblade.web.memory_results import publish_memory_results
    from fireblade.web.service import Library

    name = "Memory graph across runs"
    endpoint, memory, graph = memory_case(server, name)
    case_id = endpoint.split("/")[-2]
    source = memory["sources"][0]
    owner = "network"
    plugin = "volatility3.plugins.windows.netscan.NetScan"
    library = Library(server[1])
    try:
        stage = library.library.folder(case_id) / "memory" / "runs" / owner / "output"
        stage.mkdir(parents=True)
        data = b"PID,Peer\n3448,writer\n3448,198.51.100.7\n"
        (stage / "network.csv").write_bytes(data)
        report = publish_memory_results(
            library,
            case_id,
            owner,
            2,
            source,
            stage,
            {
                "version": 1,
                "results": [
                    {
                        "plugin_id": plugin,
                        "title": "NetScan",
                        "status": "complete",
                        "file": "network.csv",
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "row_count": 2,
                    }
                ],
            },
        )
    finally:
        library.close()
    [net_result] = report["results"]
    memory["runs"].append({**memory["runs"][0], "id": owner, "results": [net_result]})
    memory["runs"].append({**memory["runs"][0], "id": "foreign", "source_id": "different"})
    artifact = {
        "id": "peer",
        "kind": "socket",
        "name": "198.51.100.7",
        "rows": [
            {
                "case_id": case_id,
                "source_id": source["id"],
                "run_id": owner,
                "plugin": plugin,
                "attempt": 2,
                "row_id": 2,
                "recorded_path": net_result["recorded_path"],
            },
        ],
    }
    foreign = {
        **artifact,
        "id": "foreign",
        "name": "Wrong evidence",
        "rows": [{**artifact["rows"][0], "run_id": "foreign"}],
    }
    combined = {
        **graph,
        "scope": "source",
        "result_policy": "latest_published_prefer_default_parameters",
        "truncated": True,
        "entities": [artifact, foreign],
        "relationships": [
            {"source": "child", "target": "peer", "type": "owns", "basis": "pid-and-name"},
        ],
    }
    requested = []

    def explore_scope(route):
        requested.append(route.request.url)
        route.fulfill(json=graph if route.request.url.endswith("?scope=run") else combined)

    with browser_page(server[0], name, width=470) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(f"{endpoint}/runs/run/explore*", explore_scope)
        canvas = open_explore(page)
        peer = canvas.get_by_role("button", name="198.51.100.7", exact=True)
        peer.click()
        details = page.get_by_role("complementary", name="Selected artifact")
        pivot = details.get_by_role("button", name="Open source row 2", exact=True)
        expect(pivot).to_be_visible(timeout=1500)
        assert requested[-1].endswith("?scope=source")
        expect(page.get_by_text("Default parameters preferred", exact=False)).to_be_visible()
        expect(page.get_by_text("Some results could not be included", exact=False)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        scope = page.get_by_role("combobox", name="Explore scope", exact=True)
        scope.select_option("run")
        expect(peer).to_have_count(0)
        assert requested[-1].endswith("?scope=run")
        scope.select_option("source")
        canvas.get_by_role("button", name="Wrong evidence", exact=True).click()
        expect(pivot).to_have_count(0)
        peer.click()
        pivot.click()
        row = page.locator('#body tr[data-row="2"]')
        expect(row).to_be_focused()
        expect(row).to_contain_text("198.51.100.7")


def test_memory_waits_for_matching_symbols_and_resumes_the_same_run(server):
    name = "Memory symbol resolution"
    endpoint, memory, _ = memory_case(server, name)
    run = memory["runs"][0]
    run.update(
        status="needs_symbols",
        error="Verify the correct kernel version.",
        symbol_resolution={
            "status": "manual",
            "message": "Import the exact symbol table.",
            "hint": {
                "kind": "windows-pdb",
                "database": "ntkrnlmp.pdb",
                "guid": "51DF3C7D7993410C90BACF5A8C8B11FA",
                "age": 1,
            },
        },
    )
    contents = b'{"metadata":{"format":"6.2.0"},"symbols":{}}'
    digest = hashlib.sha256(contents).hexdigest()

    def store(route):
        assert route.request.method == "POST"
        assert route.request.post_data_buffer == contents
        item = {
            "id": "symbols",
            "name": "kernel.json",
            "os": "windows",
            "size": len(contents),
            "sha256": digest,
        }
        memory["symbols"].append(item)
        route.fulfill(json=item)

    def resume(route):
        assert route.request.method == "POST"
        assert [item["sha256"] for item in memory["symbols"]] == [digest]
        run.update(
            status="running",
            error=None,
            symbol_resolution={"status": "resolved", "message": "Symbols loaded."},
        )
        route.fulfill(json=run)

    with browser_page(server[0], name) as page:
        page.route(endpoint, lambda route: route.fulfill(json=memory))
        page.route(f"{endpoint}/symbols?**", store)
        page.route(f"{endpoint}/runs/run/resume", resume)
        page.get_by_role("tab", name="Memory", exact=True).click()
        expect(page.get_by_text("Import the exact symbol table.", exact=False)).to_be_visible(
            timeout=1500
        )
        page.get_by_role("button", name="Add matching symbols…", exact=True).click()
        symbols = page.get_by_role("dialog", name="Memory symbols")
        expect(symbols).to_contain_text("Import the exact symbol table.")
        expect(symbols).to_contain_text("Windows kernel PDB · ntkrnlmp.pdb", timeout=1500)
        expect(symbols).to_contain_text("51DF3C7D7993410C90BACF5A8C8B11FA · age 1")
        symbols.get_by_label("Symbol file").set_input_files(
            {"name": "kernel.json", "mimeType": "application/json", "buffer": contents}
        )
        symbols.get_by_role("button", name="Add symbols", exact=True).click()
        expect(symbols.get_by_role("table", name="Case memory symbols")).to_contain_text(
            "kernel.json"
        )
        symbols.get_by_role("button", name="Close", exact=True).click()
        page.get_by_role("button", name="Resume", exact=True).click()
        expect(page.get_by_text("Symbols loaded.", exact=False)).to_be_visible()
        expect(page.get_by_role("combobox", name="Run", exact=True)).to_have_value("run")
