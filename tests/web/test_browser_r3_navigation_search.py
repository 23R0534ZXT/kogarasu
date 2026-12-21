"""Rapid navigation and source-backed search contracts for the r3 Host."""

from pathlib import Path

import httpx
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def _collection(server, title, mode):
    base, _, evidence = server
    case = make_case(server, title)
    folder = evidence / case
    for name in ("Alpha", "Bravo", "Charlie"):
        (folder / f"{name}.csv").write_text(f"Label,Message\n{name},{name} evidence Needle\n")
    httpx.post(
        f"{base}/api/cases/{case}/import",
        json={"source": str(folder), "organization": mode},
        timeout=60,
    ).raise_for_status()
    detail = httpx.get(f"{base}/api/cases/{case}").raise_for_status().json()
    return case, detail["analyses"]


def _analysis_for_source(analyses, source):
    [analysis] = [item for item in analyses if Path(item["source"]) == source]
    return analysis


def _complete_search_overview(page, case, action):
    with page.expect_response(
        lambda response: response.url == f"{page.url.rstrip('/')}/api/cases/{case}/tasks"
        and response.request.method == "POST"
        and response.request.post_data_json.get("kind") == "search-overview"
    ) as started:
        action()
    assert started.value.ok, started.value.text()
    job = started.value.json()["job"]
    # Building the overview is a real background task, before the short UI checks.
    page.wait_for_function(
        "owner => ![...activeOperations.values()].some(operation => "
        "operation.caseId === owner && operation.taskKind === 'search-overview')",
        arg=case,
    )
    terminal = page.request.get(f"{page.url.rstrip('/')}/api/tasks/{job}")
    assert terminal.ok, terminal.text()
    result = terminal.json()
    assert result["status"] == "done", result
    assert result["result"]["result_grid"] is True


def test_analysis_switch_never_blanks_or_accepts_a_stale_response(server):
    name = "Rapid analysis switching R3"
    case, analyses = _collection(server, name, "files")
    by_name = {
        filename: _analysis_for_source(analyses, server[2] / case / filename)["index"]
        for filename in ("Alpha.csv", "Bravo.csv", "Charlie.csv")
    }
    with browser_page(server[0], name) as page:
        page.locator(f'#tree [data-analysis="{by_name["Alpha.csv"]}"]').click()
        expect(page.locator("#body")).to_contain_text("Alpha evidence Needle")
        page.evaluate(
            r"""([bravo, charlie]) => {
              const original = window.fetch;
              window.heldGrids = {};
              window.fetch = async (path, options) => {
                const response = await original(path, options);
                const match = String(path).match(/analyses\/(\d+)\/rows\?/);
                if (match && [bravo, charlie].includes(Number(match[1]))) {
                  await new Promise(resolve => { heldGrids[match[1]] = resolve; });
                }
                return response;
              };
            }""",
            [by_name["Bravo.csv"], by_name["Charlie.csv"]],
        )
        bravo = by_name["Bravo.csv"]
        charlie = by_name["Charlie.csv"]
        page.locator(f'#tree [data-analysis="{bravo}"]').click()
        page.wait_for_function(f"Boolean(heldGrids[{bravo}])")
        expect(page.locator("#grid-loading")).to_be_visible()
        expect(page.locator("#grid-loading")).to_contain_text("Bravo")
        expect(page.locator("#body")).to_contain_text("Alpha evidence Needle")
        assert page.locator("#gridbody").evaluate("node => node.inert")
        page.locator(f'#tree [data-analysis="{charlie}"]').click()
        page.wait_for_function(f"Boolean(heldGrids[{charlie}])")
        page.evaluate(f"heldGrids[{bravo}]()")
        expect(page.locator("#grid-loading")).to_contain_text("Charlie")
        expect(page.locator("#body")).not_to_contain_text("Bravo evidence Needle")
        page.evaluate(f"heldGrids[{charlie}]()")
        expect(page.locator("#body")).to_contain_text("Charlie evidence Needle")
        expect(page.locator("#grid-loading")).to_be_hidden()
        assert not page.locator("#gridbody").evaluate("node => node.inert")


def test_tree_search_only_shows_matching_file_within_combined_grid(server):
    name = "Search source in combined R3"
    _, analyses = _collection(server, name, "combined")
    assert len(analyses) == 1
    with browser_page(server[0], name) as page:
        page.fill("#tree-search", "Bravo.csv")
        match = page.locator("#tree [data-tree-match]")
        expect(match).to_have_count(1)
        expect(match).to_contain_text("Bravo.csv")
        expect(page.locator("#tree")).not_to_contain_text("Alpha.csv")
        expect(page.locator("#tree")).not_to_contain_text("Charlie.csv")
        match.click()
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        expect(page.locator("#body")).to_contain_text("Bravo evidence Needle")
        page.fill("#tree-search", "")
        expect(page.locator("#tree [data-analysis]")).to_have_count(1)


def test_case_search_opens_a_reusable_grid_with_source_rows(server):
    name = "Result grid R3"
    case, _ = _collection(server, name, "files")
    with browser_page(server[0], name) as page:
        page.select_option("#search-scope", "case")
        page.fill("#search", "Needle")
        page.click("#search-submit")
        expect(page.locator("#global-summary")).to_contain_text("3 hit(s)")
        page.locator("#search-modal [data-act='settings-close']").click()
        result = page.locator("#search-results-view")
        expect(result).to_be_visible()
        bravo = result.locator("#search-result-source option", has_text="Bravo.csv").get_attribute(
            "value"
        )
        result.locator("#search-result-source").select_option(bravo)
        expect(result.locator("#body")).to_contain_text("Bravo evidence Needle")
        expect(result.locator("#body")).not_to_contain_text("Charlie evidence Needle")
        result.get_by_role("button", name="Sort by Label", exact=True).click(button="right")
        page.get_by_role("button", name="Group by this column", exact=True).click()
        expect(result.locator("#group-chips")).to_contain_text("Label")
        expect(result.locator("#body")).to_contain_text("Bravo")

        _complete_search_overview(
            page, case, lambda: result.locator("#search-result-source").select_option("")
        )
        expect(result.locator("#search-result-native #body tr[data-row]")).to_have_count(3)
        expect(result.locator("#body")).to_contain_text("Bravo evidence Needle")
        expect(result.locator("#body")).to_contain_text("Charlie evidence Needle")
        result.locator("#body").get_by_role("button", name="Open source row").nth(1).click()
        expect(page.locator("#source-row-modal")).to_be_visible()
        page.keyboard.press("Escape")
        page.click("#tab-analyses")
        page.select_option("#search-scope", "case")
        page.fill("#search", "Needle")
        with page.expect_response(
            lambda response: "/search/cached?" in response.url and response.status == 200
        ) as cached:
            _complete_search_overview(page, case, lambda: page.click("#search-submit"))
        assert cached.value.json()["cached"] is True
        page.locator("#search-modal [data-act='settings-close']").click()
        expect(result.locator("#search-result-native #body tr[data-row]")).to_have_count(3)
        expect(result.locator("#search-result-history option")).to_have_count(1)


def test_all_matches_scrolls_and_filters_the_native_grid(server):
    name = "Continuous cross-source matches"
    base, _, evidence = server
    identifier = make_case(
        server,
        name,
        "Label,Detail\n"
        + "".join(f"Start,Needle initial record {index}\n" for index in range(500)),
    )
    more = evidence / identifier / "zz-last.csv"
    more.write_text("Label,Detail\nLast,Needle final evidence\n")
    httpx.post(
        f"{base}/api/cases/{identifier}/import",
        json={"source": str(more), "organization": "files"},
        timeout=60,
    ).raise_for_status()
    with browser_page(base, name) as page:
        page.select_option("#search-scope", "case")
        page.fill("#search", "Needle")
        page.click("#search-submit")
        expect(page.locator("#global-summary")).to_contain_text("501 hit(s)")
        page.locator("#search-modal [data-act='settings-close']").click()
        page.select_option("#search-result-source", "")
        result = page.locator("#search-result-native")
        expect(result.get_by_role("button", name="Sort by Analysis", exact=True)).to_be_visible(
            timeout=15000
        )
        expect(page.locator("#search-result-next")).to_have_count(0)
        result.locator("#gridbody").evaluate("grid => grid.scrollTop = grid.scrollHeight")
        expect(result.locator("#body")).to_contain_text("Needle final evidence", timeout=10000)
        result.get_by_role("textbox", name="Filter Matching values", exact=True).fill(
            "final evidence"
        )
        expect(result.locator("#body tr[data-row]")).to_have_count(1)
        result.get_by_role("button", name="Filter history…", exact=True).click()
        history = page.get_by_role("dialog", name="Filter history")
        expect(history.get_by_role("row").filter(has_text="final evidence")).to_contain_text(
            "Active"
        )
        history.get_by_role("button", name="Close", exact=True).click()
        result.get_by_role("button", name="Sort by Analysis", exact=True).click(button="right")
        page.get_by_role("button", name="Group by this column", exact=True).click()
        expect(result.locator("#group-chips")).to_contain_text("Analysis")
        expect(result.locator("#body")).to_contain_text("zz-last.csv")


def test_imports_can_redecode_one_file_without_replacing_original(server):
    base, _, evidence = server
    name = "Change file encoding R3"
    case = make_case(server, name)
    sample = evidence / case / "users.txt"
    content = b"Host,User\nPC01,\x80\n"
    sample.write_bytes(content)
    httpx.post(
        f"{base}/api/cases/{case}/import",
        json={"source": str(sample), "organization": "files", "encoding": "latin-1"},
        timeout=60,
    ).raise_for_status()
    with browser_page(base, name) as page:
        page.click("#tab-imports")
        page.locator("#imports-rows tr").filter(has_text="users.txt").click()
        page.click("#imports-encoding")
        expect(page.locator("#encoding-modal")).to_be_visible()
        page.select_option("#encoding-codec", "cp1252")
        page.click("#encoding-apply")
        expect(page.locator("#encoding-modal")).to_be_hidden()
        expect(page.locator("#body")).to_contain_text("€")
        expect(page.locator("#pane-tabs")).to_contain_text("cp1252")
        assert sample.read_bytes() == content


def test_tree_file_search_survives_split_and_reassemble(server):
    name = "Search in split artifact R3"
    _, analyses = _collection(server, name, "artifacts")
    assert len(analyses) == 1 and analyses[0].get("family_layout")
    with browser_page(server[0], name) as page:
        page.fill("#tree-search", "Bravo.csv")
        expect(page.locator("#tree [data-tree-match]")).to_have_count(1)
        page.fill("#tree-search", "")
        page.locator("#tree [data-family-layout]").click()
        page.wait_for_function("state.openCase.analyses.length === 3", timeout=30000)
        page.fill("#tree-search", "Bravo.csv")
        expect(page.locator("#tree [data-analysis]")).to_have_count(1)
        expect(page.locator("#tree [data-analysis]")).to_contain_text("Bravo.csv")
        page.locator("#tree [data-analysis]").click()
        expect(page.locator("#body")).to_contain_text("Bravo evidence Needle")
        page.fill("#tree-search", "")
        page.locator("#tree [data-family-layout]").first.click()
        page.wait_for_function("state.openCase.analyses.length === 1", timeout=30000)
        page.fill("#tree-search", "Bravo.csv")
        expect(page.locator("#tree [data-tree-match]")).to_have_count(1)
        expect(page.locator("#tree")).not_to_contain_text("Charlie.csv")


def test_search_link_keeps_original_record_after_another_session_closes_a_grid(server):
    base = server[0]
    title = "Search identity after session change"
    case, entries = _collection(server, title, "files")
    first = _analysis_for_source(entries, server[2] / case / "Alpha.csv")
    with browser_page(base, title) as page:
        page.select_option("#search-scope", "case")
        page.fill("#search", "Needle")
        page.click("#search-submit")
        expect(page.locator("#global-summary")).to_contain_text("3 hit(s)")
        page.locator("#search-modal [data-act='settings-close']").click()
        page.select_option("#search-result-source", "")
        # Another client closes Alpha; subsequent analysis indexes now name different files.
        httpx.delete(f"{base}/api/cases/{case}/analyses/{first['index']}").raise_for_status()
        row = page.locator("#search-result-native #body tr[data-row]").filter(
            has_text="Bravo evidence Needle"
        )
        row.get_by_role("button", name="Open source row").click()
        expect(page.locator("#source-row-modal")).to_be_visible()
        expect(page.locator("#source-row-list")).to_contain_text("Bravo evidence Needle")
        expect(page.locator("#source-row-list")).not_to_contain_text("Charlie evidence Needle")
        page.locator("#source-row-grid").click()
        expect(page.locator("#body")).to_contain_text("Bravo evidence Needle")
        expect(page.locator("#body")).not_to_contain_text("Charlie evidence Needle")


def test_tree_matching_original_file_after_portable_copy(server):
    base = server[0]
    title = "Portable combined source match"
    case = make_case(server, title)
    folder = server[1] / case / "evidence"
    folder.mkdir(exist_ok=True)
    for name in ("Alpha", "Bravo", "Charlie"):
        (folder / f"{name}.csv").write_text(f"Label,Message\n{name},{name} evidence Needle\n")
    httpx.post(
        f"{base}/api/cases/{case}/import",
        json={"source": str(folder), "organization": "combined"},
        timeout=60,
    ).raise_for_status()
    httpx.post(
        f"{base}/api/cases/{case}/package", json={"include_sources": True}, timeout=60
    ).raise_for_status()
    package = (
        httpx.get(f"{base}/api/cases/{case}/package/download", timeout=60)
        .raise_for_status()
        .content
    )
    imported = (
        httpx.post(
            f"{base}/api/cases/import-package",
            files={"file": ("portable.fireblade", package)},
            timeout=60,
        )
        .raise_for_status()
        .json()
    )
    copied = httpx.get(f"{base}/api/cases/{imported['id']}").raise_for_status().json()
    with browser_page(base, copied["name"]) as page:
        page.fill("#tree-search", "Bravo.csv")
        match = page.locator("#tree [data-tree-match]")
        expect(match).to_have_count(1)
        match.click()
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        expect(page.locator("#body")).to_contain_text("Bravo evidence Needle")


def test_tree_navigation_refuses_wrong_analysis_index_after_other_session_changes(server):
    base = server[0]
    title = "Refuse stale tree index"
    case, entries = _collection(server, title, "files")
    first = _analysis_for_source(entries, server[2] / case / "Alpha.csv")
    bravo = _analysis_for_source(entries, server[2] / case / "Bravo.csv")
    with browser_page(base, title) as page:
        httpx.delete(f"{base}/api/cases/{case}/analyses/{first['index']}").raise_for_status()
        page.locator(f'#tree [data-analysis="{bravo["index"]}"]').click()
        page.wait_for_function("rowsRequest === null")
        expect(page.locator("#body")).not_to_contain_text("Charlie evidence Needle")
        expect(page.locator("#status")).to_contain_text("source analysis changed")


def test_pending_search_page_never_exposes_previous_query_rows(server):
    name = "Search results pending page"
    make_case(server, name, "Message\nOnlyFirst\n" + "".join(f"Needle {i}\n" for i in range(70)))
    with browser_page(server[0], name) as page:
        page.select_option("#search-scope", "case")
        page.fill("#search", "OnlyFirst")
        page.click("#search-submit")
        expect(page.locator("#global-summary")).to_contain_text("1 hit(s)")
        page.locator("#search-modal [data-act='settings-close']").click()
        expect(page.locator("#search-result-native #body")).to_contain_text("OnlyFirst")
        page.evaluate(
            """() => {
              const fetch = window.fetch;
              window.fetch = async (path, options) => {
                const response = await fetch(path, options);
                if (String(path).includes('/rows?') && new URL(path, location.href).searchParams.get('search') === 'Needle') {
                  await new Promise(resolve => { window.releaseSearchPage = resolve; });
                }
                return response;
              };
            }"""
        )
        page.click("#search-result-new")
        page.fill("#global-text", "Needle")
        page.click('#search-modal [data-act="global-run"]')
        page.wait_for_function("Boolean(window.releaseSearchPage)")
        page.locator("#search-modal [data-act='settings-close']").click()
        expect(page.locator("#search-result-native")).to_be_hidden()
        expect(page.locator("#search-result-status")).to_contain_text("Opening matching grid")
        page.evaluate("releaseSearchPage()")
        expect(page.locator("#search-result-native #body tr[data-row]")).to_have_count(70)
        expect(page.locator("#search-result-native #pageinfo")).to_contain_text("1–70 / 70")


def test_saved_search_requires_refresh_after_evidence_changes(server):
    base, _, evidence = server
    name = "Saved search cache identity"
    identifier = make_case(server, name, "Message\nOne\nTwo\n")
    with browser_page(base, name) as page:
        page.select_option("#search-scope", "case")
        page.fill("#search", "One")
        page.click("#search-submit")
        expect(page.locator("#global-summary")).to_contain_text("1 hit(s)")
        page.locator("#search-modal [data-act='settings-close']").click()
        page.click("#search-result-new")
        page.fill("#global-text", "Two")
        page.click('#search-modal [data-act="global-run"]')
        expect(page.locator("#global-summary")).to_contain_text("1 hit(s)")
        page.locator("#search-modal [data-act='settings-close']").click()
        more = evidence / identifier / "later.csv"
        more.write_text("Message\nOne again\n")
        httpx.post(
            f"{base}/api/cases/{identifier}/import", json={"source": str(more)}, timeout=60
        ).raise_for_status()
        page.select_option("#search-result-history", label="One · This case")
        expect(page.locator("#search-result-status")).to_contain_text("Refresh")
        expect(page.locator("#search-result-native #body tr[data-row]")).to_have_count(0)
        page.click("#search-result-refresh")
        expect(page.locator("#global-summary")).to_contain_text("2 hit(s)")
        page.locator("#search-modal [data-act='settings-close']").click()
        page.select_option("#search-result-source", "")
        expect(page.locator("#search-result-native #body tr[data-row]")).to_have_count(2)


def test_library_search_can_use_the_real_grid_in_another_case(server):
    name = "Library native grid origin"
    first = make_case(server, name, "Local,Host\nLibraryNeedle,origin\n")
    other = make_case(server, "Library native grid target", "Foreign,Host\nLibraryNeedle,remote\n")
    with browser_page(server[0], name) as page:
        page.select_option("#search-scope", "library")
        page.fill("#search", "LibraryNeedle")
        with page.expect_response(
            lambda response: response.url == f"{server[0]}/api/cases/{first}/tasks"
            and response.request.method == "POST"
            and response.request.post_data_json.get("kind") == "search-library"
        ) as started:
            page.click("#search-submit")
        assert started.value.ok
        job = started.value.json()["job"]
        # This module's case library grows between tests. The search is a real
        # background job; its completion precedes the short UI content assertion.
        page.wait_for_function(
            "owner => ![...activeOperations.values()].some(operation => "
            "operation.caseId === owner && operation.taskKind === 'search-library')",
            arg=first,
        )
        terminal = page.request.get(f"{server[0]}/api/tasks/{job}")
        assert terminal.ok
        result = terminal.json()
        assert result["status"] == "done", result
        assert result["result"]["total"] == 2
        assert {case["case"] for case in result["result"]["cases"]} == {first, other}
        expect(page.locator("#global-summary")).to_contain_text("2 hit(s)")
        page.locator("#search-modal [data-act='settings-close']").click()
        source = page.locator("#search-result-source")
        remote = source.locator("option", has_text="Library native grid target").get_attribute(
            "value"
        )
        source.select_option(remote)
        expect(page.locator("#search-result-native #body")).to_contain_text("remote")
        expect(page.get_by_role("button", name="Sort by Foreign", exact=True)).to_be_visible()
        assert page.evaluate("state.openCase.id") == other
        local = source.locator("option", has_text=name).get_attribute("value")
        source.select_option(local)
        expect(page.locator("#search-result-native #body")).to_contain_text("origin")
        assert page.evaluate("state.openCase.id") == first


def test_timeline_above_the_grid_follows_the_open_analysis_and_selects_evidence(server):
    base, _, evidence = server
    name = "Timeline above the analysis grid"
    identifier = make_case(server, name)
    folder = evidence / identifier
    (folder / "Dated.csv").write_text(
        "Date,Message\n2026-04-04T08:00:00Z,first evidence\n2026-04-06T10:00:00Z,second evidence\n"
    )
    (folder / "Other.csv").write_text("Date,Message\n2026-08-08T11:00:00Z,other evidence\n")
    (folder / "Untimed.csv").write_text("Device,State\nLaptop,offline\n")
    httpx.post(
        f"{base}/api/cases/{identifier}/import",
        json={"source": str(folder), "organization": "files"},
        timeout=60,
    ).raise_for_status()
    detail = httpx.get(f"{base}/api/cases/{identifier}").raise_for_status().json()
    analyses = {item["label"]: item for item in detail["analyses"]}
    with browser_page(base, name) as page:
        page.locator("#tree [data-analysis]", has_text="Dated.csv").click()
        expect(page.locator("#body")).to_contain_text("second evidence")
        timeline = page.get_by_role("region", name="Analysis timeline")
        expect(timeline).to_be_hidden()
        page.locator("#grid-timeline-toggle").click()
        expect(timeline).to_be_visible()
        expect(page.locator("#grid-timeline-status")).to_contain_text("2 dated record(s)")
        expect(page.locator("#grid-timeline-axis")).not_to_contain_text("08-08")
        assert timeline.bounding_box()["y"] < page.locator("#gridbody").bounding_box()["y"]
        timeline.locator("#grid-timeline-bars button").last.click()
        expect(page.locator("#grid-timeline-row option")).to_have_count(1)
        page.locator("#grid-timeline-jump").click()
        expect(page.locator("#body tr.sel")).to_contain_text("second evidence")
        page.locator("#tree [data-analysis]", has_text="Other.csv").click()
        expect(page.locator("#grid-timeline-status")).to_contain_text("1 dated record(s)")
        expect(page.locator("#grid-timeline-axis")).to_contain_text("08-08")
        page.locator("#tree [data-analysis]", has_text="Untimed.csv").click()
        expect(page.locator("#grid-timeline-status")).to_contain_text("No usable timestamps")
        expect(page.locator("#grid-timeline-bars")).to_be_hidden()
        page.locator("#grid-timeline-toggle").click()
        expect(timeline).to_be_hidden()

    stale = httpx.get(
        f"{base}/api/cases/{identifier}/analyses/{analyses['Dated.csv']['index']}/timeline",
        params={"recorded_path": analyses["Other.csv"]["recorded_path"]},
    )
    assert stale.status_code == 400
