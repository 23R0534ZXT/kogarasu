"""Navigation through a real grid while nonessential metadata is slow or unavailable."""

import httpx
import pytest
from _audit import answer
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
