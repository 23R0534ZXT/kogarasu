"""Navigation through a real grid while nonessential metadata is slow or unavailable."""

import os
import threading

import httpx
import pytest
from _audit import answer, pick_import_source
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect

from fireblade.core import case_workspace as ws
from fireblade.core.engine import Case
from fireblade.core.investigations import InvestigationLibrary
from fireblade.core.models import AnalysisSnapshot, View


def _evidence_with_bookmarks(server, name):
    _, root, evidence = server
    library = InvestigationLibrary(root)
    metadata = library.create(name, "", "windows")
    identifier = metadata["id"]
    source = evidence / f"{identifier}.csv"
    source.write_text("Event,Private\n" + "".join(f"Evidence {i},hidden\n" for i in range(1, 5204)))
    database = library.folder(identifier) / "analysis.duckdb"
    case = Case(database)
    try:
        case.import_csv(source)
        case.bookmark_many(range(201, 5203), "Reviewed evidence. " * 24, "replace")
        case.bookmark(5203, "End of evidence")
        snapshot = AnalysisSnapshot(str(database), dict(case.info), View(), b"")
    finally:
        case.close()
    library.save(identifier, [snapshot], 0, [], None, metadata["revision"])
    return identifier


def _wait_for_tree_search(page, term):
    # Large trees apply the input in a deferred render. Wait for that render's
    # requested term before asserting the complete set of mounted leaves.
    page.wait_for_function(
        "term => treeSearchTimer === null && treeState.term === term", arg=term.lower()
    )


def test_large_collection_tree_shows_all_grids_without_rebuilding_on_selection(server):
    name = "Complete collection tree"
    make_case(server, name, "Label\nEvidence\n")
    with browser_page(server[0], name) as page:
        # Exercise the browser with the shape of a large files-layout collection
        # without spending the test's time creating thousands of small databases.
        mounted = page.evaluate("""() => {
          const template = state.openCase.analyses[0];
          const collection = {key: "collection", name: "Collection"};
          state.openCase.analyses = Array.from({length: 50000}, (_, index) => ({
            ...template, index, collection, family: "Event logs",
            label: `Grid ${index}`, tree_label: `Grid ${index}`,
            source: `/evidence/Grid ${index}.evtx`, path: `/data/grid-${index}`,
            recorded_path: `grid-${index}`, tree_sources: [], tree_source_files: []
          }));
          renderTree();
          const original = document.querySelector('#tree [data-analysis="0"]');
          state.analysis = 1;
          renderTreeSelection();
          return {
            count: document.querySelectorAll("#tree [data-analysis]").length,
            retained: original === document.querySelector('#tree [data-analysis="0"]'),
            selected: document.querySelector("#tree .sel")?.dataset.analysis
          };
        }""")
        assert mounted == {"count": 50000, "retained": True, "selected": "1"}
        expect(page.locator('#tree [data-analysis="49999"]')).to_be_visible()
        expect(page.locator("#tree [data-tree-more], #tree [data-tree-prev]")).to_have_count(0)
        page.fill("#tree-search", "Grid 49999.evtx")
        _wait_for_tree_search(page, "Grid 49999.evtx")
        expect(page.locator("#tree [data-analysis]")).to_have_count(1)
        expect(page.locator("#tree [data-analysis]")).to_contain_text("Grid 49999")
        page.fill("#tree-search", "")
        _wait_for_tree_search(page, "")
        expect(page.locator("#tree [data-analysis]")).to_have_count(50000)
        page.evaluate("""() => {
          state.analysis = 49999;
          renderTreeSelection();
        }""")
        expect(page.locator("#tree .sel")).to_contain_text("Grid 49999")
        expect(page.locator("#tree [data-analysis]")).to_have_count(50000)


def test_combined_grid_source_search_shows_all_matches(server):
    name = "Complete collection source matches"
    make_case(server, name, "Label\nEvidence\n")
    with browser_page(server[0], name) as page:
        page.evaluate("""() => {
          const item = state.openCase.analyses[0];
          item.tree_source_files = Array.from({length: 50000}, (_, index) => ({
            path: `/evidence/Source-${index}.evtx`, label: `Source-${index}.evtx`, rows: 1
          }));
          item.tree_sources = item.tree_source_files.map(file => file.path);
          renderTree();
        }""")
        assert len(page.locator("#tree [data-analysis]").get_attribute("title")) < 2000
        page.fill("#tree-search", "Source-")
        _wait_for_tree_search(page, "Source-")
        expect(page.locator("#tree [data-tree-match]")).to_have_count(50000)
        expect(page.locator("#tree [data-tree-match]").last).to_contain_text("Source-49999.evtx")
        page.fill("#tree-search", "Source-49999.evtx")
        _wait_for_tree_search(page, "Source-49999.evtx")
        expect(page.locator("#tree [data-tree-match]")).to_have_count(1)
        expect(page.locator("#tree [data-tree-match]")).to_contain_text("Source-49999.evtx")


def test_expanding_many_collections_and_families_shows_each_grid(server):
    name = "50k grids across many collections"
    make_case(server, name, "Label\nEvidence\n")
    with browser_page(server[0], name) as page:
        page.evaluate("""() => {
          const template = state.openCase.analyses[0];
          state.openCase.analyses = Array.from({length: 50000}, (_, index) => ({
            ...template, index,
            collection: {key: `c-${Math.floor(index/1000)}`, name: `Collection ${Math.floor(index/1000)}`},
            family: `Family ${Math.floor(index%1000/20)}`,
            label: `Grid ${index}`, tree_label: `Grid ${index}`, source: `/evidence/Grid ${index}.evtx`,
            path: `/data/grid-${index}`, recorded_path: `grid-${index}`,
            tree_sources: [], tree_source_files: [], family_layout: null,
          }));
          renderTree();
        }""")
        expect(page.locator('#tree [data-group-key^="c|"]')).to_have_count(50)
        expect(page.locator("#tree [data-analysis]")).to_have_count(20)
        page.click("#tree-expand")
        expect(page.locator("#tree [data-analysis]")).to_have_count(50000)
        page.fill("#tree-search", "Grid 49999.evtx")
        expect(page.locator("#tree [data-analysis]")).to_have_count(1)
        expect(page.locator("#tree [data-analysis]")).to_contain_text("Grid 49999")
        page.fill("#tree-search", "")
        page.wait_for_function("treeState.term === ''")
        page.evaluate("state.analysis = 49999; renderTreeSelection()")
        expect(page.locator("#tree .sel")).to_contain_text("Grid 49999")
        expect(page.locator("#tree [data-analysis]")).to_have_count(50000)


def test_slow_empty_column_scan_does_not_block_grid_or_paint_a_stale_view(server):
    base, _, evidence = server
    name = "Fast first paint with automatic empty columns"
    case = make_case(server, name)
    folder = evidence / case
    (folder / "Alpha.csv").write_text("Event,AlphaEmpty\nAlpha record,\n")
    (folder / "Bravo.csv").write_text("Event,BravoEmpty\nBravo record,\n")
    endpoint = f"{base}/api/cases/{case}"
    httpx.post(
        endpoint + "/import", json={"source": str(folder), "organization": "files"}, timeout=60
    ).raise_for_status()
    httpx.patch(endpoint, json={"hide_empty_columns": True}).raise_for_status()
    analyses = httpx.get(endpoint).raise_for_status().json()["analyses"]
    indices = {
        entry["source"].replace("\\", "/").rsplit("/", 1)[-1]: entry["index"] for entry in analyses
    }
    with browser_page(base, name) as page:
        alpha, bravo = indices["Alpha.csv"], indices["Bravo.csv"]
        page.locator(f'#tree [data-analysis="{alpha}"]').click()
        expect(page.locator("#body")).to_contain_text("Alpha record")
        page.wait_for_function("backgroundEmptyScan === null")
        page.evaluate(
            """bravo => {
          const original = window.fetch;
          window.fetch = async (path, options) => {
            const response = await original(path, options);
            if (String(path).endsWith(`/analyses/${bravo}/empty-columns`)) {
              await new Promise(resolve => { window.releaseEmptyScan = resolve; });
            }
            return response;
          };
        }""",
            bravo,
        )
        page.locator(f'#tree [data-analysis="{bravo}"]').click()
        page.wait_for_function("Boolean(window.releaseEmptyScan)")
        expect(page.locator("#body")).to_contain_text("Bravo record", timeout=3000)
        expect(page.locator("#grid-loading")).to_be_hidden()
        assert not page.locator("#gridbody").evaluate("node => node.inert")
        page.locator(f'#tree [data-analysis="{alpha}"]').click()
        expect(page.locator("#body")).to_contain_text("Alpha record")
        page.evaluate("window.releaseEmptyScan()")
        page.wait_for_function("rowsRequest === null && backgroundEmptyScan === null")
        expect(page.get_by_role("button", name="Sort by AlphaEmpty")).to_have_count(0)
        expect(page.locator("#body")).not_to_contain_text("Bravo record")


def test_medium_width_large_grid_keeps_mounted_cells_bounded(server):
    name = "Medium width large grid"
    headers = [f"Field{i}" for i in range(90)]
    csv = (
        ",".join(headers)
        + "\n"
        + "".join(
            ",".join(f"value-{row}-{column}" for column in range(len(headers))) + "\n"
            for row in range(400)
        )
    )
    make_case(server, name, csv)
    with browser_page(server[0], name) as page:
        assert page.locator("#head th[data-column]").count() < 30
        assert page.locator("#body td").count() < 6500
        page.locator("#gridbody").evaluate("box => {box.scrollLeft = box.scrollWidth}")
        expect(page.get_by_role("button", name="Sort by Field89", exact=True)).to_be_visible()
        page.locator("#gridbody").evaluate("box => {box.scrollTop = box.scrollHeight}")
        page.wait_for_function("state.rows.at(-1)?.[0] === 400 && rowsRequest === null")
        expect(page.locator("#body tr[data-row='400']")).to_contain_text("value-399-89")
        assert page.locator("#body td").count() < 6500


@pytest.mark.skipif(
    bool(os.environ.get("FIREBLADE_TEST_IMAGE")), reason="holds the in-process parser checkpoint"
)
def test_layout_controls_are_case_scoped_while_a_real_import_runs(server, monkeypatch):
    from fireblade.core.collection import Collection

    base, _, evidence = server
    names = ("Existing evidence while importing", "Other case layout switching")
    cases = []
    for name in names:
        identifier = make_case(server, name)
        folder = evidence / identifier
        for item in ("amcache-a.csv", "amcache-b.csv", "prefetch-a.csv"):
            (folder / item).write_text(f"Host,Message\nPC,record {item}\n")
        httpx.post(
            f"{base}/api/cases/{identifier}/import",
            json={"source": str(folder), "organization": "artifacts"},
            timeout=60,
        ).raise_for_status()
        cases.append(identifier)
    incoming = evidence / "incoming-large"
    incoming.mkdir()
    for number in range(200):
        (incoming / f"event-{number}.csv").write_text("Host,Message\n" + "PC,New record\n" * 200)

    # Hold the real collection worker at a deterministic parser checkpoint, not
    # a mocked success response. The existing evidence and another case must
    # remain navigable until this job is stopped.
    entered, release = threading.Event(), threading.Event()
    original = Collection.parse

    def slow_parse(self, **kwargs):
        entered.set()
        if not release.wait(90):
            raise RuntimeError("Test parser checkpoint timed out")
        return original(self, **kwargs)

    monkeypatch.setattr(Collection, "parse", slow_parse)
    try:
        with browser_page(base, names[0]) as page:
            pick_import_source(page, "import-folder")
            page.fill("#preview-server", str(incoming))
            page.click('[data-act="preview-path"]')
            expect(page.locator("#preview-import")).to_be_enabled(timeout=20000)
            page.click("#preview-import")
            assert entered.wait(30), "the import worker did not reach its parser checkpoint"
            expect(page.locator("#import-progress-stop")).to_be_enabled()
            page.keyboard.press("Escape")
            expect(page.locator("#background-jobs")).to_have_text("Jobs (1)")
            expect(page.locator("#import-layout")).to_be_disabled()
            assert "import is running" in page.locator("#import-layout").get_attribute("title")
            expect(page.locator("#tree [data-family-layout]").first).to_be_disabled()
            # Existing grids still work without waiting for the incoming folder.
            for grid in ("Prefetch", "Amcache", "Prefetch"):
                page.locator("#tree [data-analysis]").filter(has_text=grid).first.click()
                expect(page.locator("#body")).to_contain_text("record ")
                expect(page.locator("#grid-loading")).to_be_hidden()
            # The operation belongs to its case, not the globally shared selector.
            page.click("#tab-cases")
            page.get_by_role("cell", name=names[1], exact=True).dblclick()
            expect(page.locator("#import-layout")).to_be_enabled()
            for mode, grids in (("combined", 1), ("files", 3), ("artifacts", 2)):
                page.select_option("#import-layout", mode)
                page.wait_for_function(
                    "([mode, grids]) => state.openCase.layout === mode && state.openCase.analyses.length === grids "
                    "&& rowsRequest === null && !document.getElementById('import-layout').disabled",
                    arg=[mode, grids],
                    timeout=60000,
                )
                expect(page.locator("#background-jobs")).to_have_text("Jobs (1)")
            page.click("#tab-cases")
            page.get_by_role("cell", name=names[0], exact=True).dblclick()
            expect(page.locator("#import-layout")).to_be_disabled()
            page.click("#background-jobs")
            page.locator("#background-job-list button").filter(has_text=names[0]).click()
            expect(page.locator("#import-progress-case")).to_have_text(f"Case: {names[0]}")
            page.click("#import-progress-stop")
            page.wait_for_function(
                "[...activeOperations.values()].some(operation => operation.stopRequested)"
            )
            release.set()
            expect(page.locator("#background-jobs")).to_be_hidden(timeout=60000)
            expect(page.locator("#import-layout")).to_be_enabled()
            expect(page.locator("#tree [data-analysis]").first).to_be_visible()
    finally:
        release.set()


@pytest.mark.parametrize("full_bookmarks", ["held", "unavailable"])
def test_open_and_scroll_before_optional_metadata(server, full_bookmarks):
    base = server[0]
    start = f"Grid navigation start {full_bookmarks}"
    make_case(server, start, "Label\nStart\n")
    name = f"Grid navigation evidence {full_bookmarks}"
    identifier = _evidence_with_bookmarks(server, name)
    api = f"{base}/api/cases/{identifier}/analyses/0"
    httpx.post(api + "/display", json={"hidden": [2]}).raise_for_status()
    full_bytes = len(httpx.get(api + "/bookmarks").raise_for_status().content)
    first_page = httpx.get(api + "/rows", params={"include_display": True}).raise_for_status()
    assert first_page.json()["bookmark_count"] == 5003
    assert first_page.json()["row_bookmarks"] == {}
    assert len(first_page.content) < full_bytes / 10
    with browser_page(base, start) as page:
        pending, full_requests = [], []

        def intercept_full(route):
            full_requests.append(route.request.url)
            if full_bookmarks == "held":
                pending.append(route)
            else:
                route.fulfill(status=503, json={"detail": "Unavailable for this test"})

        page.route(api + "/bookmarks", intercept_full)
        page.route(api + "/rules?resolve=false", lambda route: pending.append(route))
        page.route(api + "/display", lambda route: pending.append(route))
        page.route(f"{base}/api/cases/{identifier}/closed", lambda route: pending.append(route))
        page.click("#tab-cases")
        page.evaluate("""() => {
          document.addEventListener("dblclick", () => { window.gridOpened = performance.now(); },
            { once: true, capture: true });
          window.gridPaints = [];
          new MutationObserver(() => {
            if (document.querySelector("#body")?.textContent.includes("Evidence ")) {
              if (!gridPaints.length) requestAnimationFrame(() => requestAnimationFrame(() => {
                window.firstGridFrame = performance.now() - gridOpened;
              }));
              gridPaints.push({
                privateHeader: Boolean(document.querySelector('#head [aria-label="Sort by Private"]')) });
            }
          }).observe(document.querySelector("#grid"), { childList: true, subtree: true });
        }""")
        try:
            page.get_by_role("cell", name=name, exact=True).dblclick()
            first = page.locator("#body tr[data-row='1']")
            expect(first).to_contain_text("Evidence 1", timeout=3500)
            assert page.evaluate("gridPaints.length && gridPaints.every(p => !p.privateHeader)")
            page.wait_for_function("window.firstGridFrame > 0")
            elapsed = page.evaluate("firstGridFrame")
            print(
                f"5,203 rows, 5,003 bookmarks ({full_bookmarks}): first grid frame {elapsed:.0f} ms; "
                f"first page {len(first_page.content):,} bytes; full bookmarks {full_bytes:,} bytes"
            )
            first.locator("td[data-cell='0']").click(button="right")
            expect(page.locator('#row-menu [data-act="track-bookmarks"]')).to_be_visible()
            page.keyboard.press("Escape")
            page.locator("#gridbody").hover()
            page.mouse.wheel(0, 1000000)
            late = page.locator("#body tr[data-row='5203']")
            expect(late.get_by_role("button", name="Edit row note")).to_have_text(
                "End of evidence", timeout=3500
            )
            page.fill("#search", "Evidence 5203")
            page.locator("#search").press("Enter")
            expect(page.locator("#body tr[data-row]")).to_have_count(1)
            late.get_by_role("button", name="Edit row note").click()
            page.get_by_role("textbox", name="Bookmark note", exact=True).fill("Edited late row")
            page.get_by_role("button", name="Save note", exact=True).click()
            expect(late.get_by_role("button", name="Edit row note")).to_have_text("Edited late row")
            page.click("#clear")
            page.click("#bookmarks-only")
            page.click("#case-bookmark-current-filter")
            expect(page.locator("#body tr[data-row='201']")).to_be_visible()
            page.fill("#search", "Evidence 5203")
            page.locator("#search").press("Enter")
            expect(page.locator("#body tr[data-row]")).to_have_count(1)
            expect(late).to_contain_text("Edited late row")
            assert not full_requests
        finally:
            for route in pending:
                route.continue_()


def test_inline_note_survives_an_older_page_response(page):
    # The server has read this page before the edit, but the browser receives it afterwards.
    held = []

    def hold_response(route):
        held.append((route, route.fetch()))

    page.route("**/analyses/0/rows?**", hold_response, times=1)
    with page.expect_request("**/analyses/0/rows?**"):
        page.get_by_role("button", name="Sort by User", exact=True).click()
    row = page.locator("#body tr[data-row='1']")
    note = row.get_by_role("button", name="Edit row note")
    note.click()
    page.get_by_role("textbox", name="Bookmark note", exact=True).fill("Updated during sorting")
    page.get_by_role("button", name="Save note", exact=True).click()
    expect(note).to_have_text("Updated during sorting")
    route, response = held[0]
    route.fulfill(response=response)
    page.wait_for_function("rowsRequest === null")
    expect(note).to_have_text("Updated during sorting")


def test_cell_rule_added_before_editor_metadata_preserves_existing_rules(server):
    base = server[0]
    start, target = "Start before opening rules", "Rules saved in the selected source"
    make_case(server, start, "User\nstart\n")
    identifier = make_case(server, target, "User\nalice\nbob\n")
    api = f"{base}/api/cases/{identifier}/analyses/0"
    original = {"column": 0, "operator": "eq", "value": "alice", "background": "#ff0000"}
    httpx.post(api + "/rules", json={"rules": [original]}).raise_for_status()
    with browser_page(base, start) as page:
        pending = []
        page.route(api + "/rules?resolve=false", lambda route: pending.append(route), times=1)
        page.click("#tab-cases")
        with page.expect_request(api + "/rules?resolve=false"):
            page.get_by_role("cell", name=target, exact=True).dblclick()
        row = page.locator("#body tr[data-row='2']")
        row.locator("td[data-cell='0']").click(button="right")
        with page.expect_response(
            lambda reply: reply.url == api + "/rules" and reply.request.method == "POST"
        ):
            page.locator('#row-menu [data-act="rule-from-cell"]').click()
            pending[0].continue_()
        saved = httpx.get(api + "/rules").raise_for_status().json()["rules"]
        assert [rule["value"] for rule in saved] == ["alice", "bob"]


def test_two_cell_note_edits_commit_in_click_order(page):
    row = page.locator("#body tr[data-row='1']")
    row.locator("td[data-cell='0']").click()
    pending = []
    page.route("**/analyses/0/cellnote", lambda route: pending.append(route), times=1)
    page.evaluate("""() => {
      const fetch = window.fetch;
      window.cellWrites = [];
      window.fetch = (path, options) => {
        if (String(path).endsWith("/cellnote")) cellWrites.push(JSON.parse(options.body).note);
        return fetch(path, options);
      };
    }""")
    button = page.locator('#details [data-cellnote="0"]')
    button.click()
    with page.expect_request("**/analyses/0/cellnote"):
        answer(page, "First edit")
    try:
        button.click()
        answer(page, "Final edit")
        assert page.evaluate("cellWrites") == ["First edit"]
    finally:
        pending[0].continue_()
    expect(page.locator("#details .cellnote")).to_have_text("Final edit")


def test_case_and_filter_paint_with_a_populated_review_workspace(server):
    base, root, _ = server
    start, target = "Navigation performance start", "Navigation performance evidence"
    make_case(server, start, "Label\nStart\n")
    identifier = _evidence_with_bookmarks(server, target)
    folder = InvestigationLibrary(root).folder(identifier)
    ws.mutate(
        folder,
        lambda data: data.update(
            row_marks={
                "analysis.duckdb": {
                    str(row): {
                        "code": "V",
                        "label": "Verify source",
                        "file": "evidence.csv",
                        "machine": "WK-1",
                    }
                    for row in range(201, 5204)
                }
            }
        ),
    )
    with browser_page(base, start) as page:
        page.click("#tab-cases")
        page.evaluate("""() => {
          const samples = window.gridFrameSamples = {};
          let pending, start;
          document.addEventListener("dblclick", () => { pending = "open"; start = performance.now(); },
            { once: true, capture: true });
          document.addEventListener("keydown", event => {
            if (event.target.id === "search" && event.key === "Enter") {
              pending = "filtered"; start = performance.now();
            }
          }, true);
          new MutationObserver(() => {
            const rows = document.querySelectorAll("#body tr[data-row]");
            const ready = pending === "open" ? rows[0]?.textContent.includes("Evidence 1")
              : pending === "filtered" && rows.length === 1 && rows[0].dataset.row === "5203";
            if (!ready) return;
            const key = pending, when = start;
            pending = null;
            requestAnimationFrame(() => requestAnimationFrame(() => {
              samples[key] = Math.round(performance.now() - when);
            }));
          }).observe(document.querySelector("#body"), { childList: true });
        }""")
        page.get_by_role("cell", name=target, exact=True).dblclick()
        page.wait_for_function("gridFrameSamples.open")
        page.fill("#search", "Evidence 5203")
        page.locator("#search").press("Enter")
        page.wait_for_function("gridFrameSamples.filtered")
        expect(page.locator("#body tr[data-row='5203']")).to_contain_text("End of evidence")
        print(
            "5,203 rows, 5,003 bookmarks and quick tags, milliseconds to frame:",
            page.evaluate("gridFrameSamples"),
        )
