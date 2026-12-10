"""A heterogeneous collection stays one grid, with bounded cells and real far-field values."""

import csv
import time

import httpx
import pytest
from _browser import browser_page, serving
from playwright.sync_api import expect

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.service import Library


@pytest.fixture()
def wide_case(tmp_path):
    root = tmp_path / "cases"
    root.mkdir()
    source = tmp_path / "evidence"
    source.mkdir()
    for number in range(4):
        with (source / f"source{number}.csv").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["Timestamp"] + [f"field{number}_{i}" for i in range(800)])
            writer.writerow(
                ["2026-11-01T10:00:00Z"]
                + [
                    ""
                    if number == 2 and i == 798
                    else " \t\r\n"
                    if number == 2 and i == 797
                    else f"value-{number}-{i}"
                    for i in range(800)
                ]
            )
    identifier = InvestigationLibrary(root).create("Wide combined", "", "windows")["id"]
    library = Library(root)
    try:
        library.import_source(identifier, source, organization="combined")
        assert len(library.case(identifier)["analyses"]) == 1
    finally:
        library.close()
    yield root, identifier


def test_wide_rows_are_projected_without_losing_far_fields(wide_case):
    root, identifier = wide_case
    with serving(root) as base:
        endpoint = f"{base}/api/cases/{identifier}/analyses/0/rows"
        page = httpx.get(endpoint).json()
        assert page["total"] == 4
        assert len(page["columns"]) == 3206
        assert len(page["projection"]) == 64
        assert all(len(row) == 64 for row in page["rows"])
        first = httpx.get(endpoint, params={"initial_columns": 24}).json()
        assert first["columns"] == page["columns"]
        assert first["projection"] == list(range(24))
        assert first["rows"] == [row[:24] for row in page["rows"]]
        cached = httpx.get(
            endpoint, params={"column_schema": page["column_schema"], "column": 3205}
        ).json()
        assert "columns" not in cached
        assert cached["column_schema"] == page["column_schema"]
        assert cached["projection"] == [0, 3205]
        assert cached["rows"][-1] == [4, "value-3-799"]
        stale = httpx.get(endpoint, params={"column_schema": "obsolete"}).json()
        assert stale["columns"] == page["columns"]
        large_window = httpx.get(endpoint, params=[("column", i) for i in range(300)]).json()
        assert large_window["projection"] == list(range(300))
        assert all(len(row) == 300 for row in large_window["rows"])
        far = page["columns"].index("field3_799")
        selected = httpx.get(
            endpoint, params={"column": far, "filter": f"{far - 1}:eq:value-3-799"}
        ).json()
        assert selected["total"] == 1
        assert selected["projection"] == [0, far]
        assert selected["rows"] == [[4, "value-3-799"]]
        full = httpx.get(f"{base}/api/cases/{identifier}/timeline/row/0/4").json()
        assert full["values"][far - 1] == "value-3-799"
        empty = httpx.get(endpoint.rsplit("/", 1)[0] + "/empty-columns").json()
        assert set(empty["columns"]) == {
            page["columns"].index("field2_797"),
            page["columns"].index("field2_798"),
        }
        filtered_empty = httpx.post(
            endpoint.rsplit("/", 1)[0] + "/empty-columns",
            json={"filters": [[far - 1, "eq", "value-3-799"]]},
        )
        assert filtered_empty.is_success, filtered_empty.text
        assert page["columns"].index("field0_0") in filtered_empty.json()["columns"]
        assert far not in filtered_empty.json()["columns"]
        exported = httpx.post(
            endpoint.rsplit("/", 1)[0] + "/export",
            json={
                "column": list(reversed(range(len(page["columns"]) - 1))),
                "filter": [f"{far - 1}:eq:value-3-799"],
            },
        )
        assert exported.status_code == 200, exported.text[:500]
        import io

        records = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
        assert len(records) == 2 and len(records[0]) == len(page["columns"]) - 1
        assert records[0][0] == "field3_799" and records[1][0] == "value-3-799"


def test_wide_grid_scroll_search_details_and_switch_to_narrow(wide_case):
    root, _identifier = wide_case
    with (
        serving(root) as base,
        browser_page(base, "Wide combined", width=1920, height=1080) as page,
    ):
        page.wait_for_function("rowsRequest === null")
        assert page.locator("#head th[data-column]").count() < 30
        assert page.locator("#body td").count() < 160
        page.evaluate("openGroupPicker()")
        group_choices = page.locator("#group-levels [data-group-level]")
        assert group_choices.count() <= 101
        page.locator("#group-fields-search").fill("field3_799")
        page.locator("#group-levels").get_by_role("checkbox", name="field3_799", exact=True).check()
        page.locator("#group-fields-search").fill("field0_0")
        expect(
            page.locator("#group-levels").get_by_role("checkbox", name="field3_799", exact=True)
        ).to_be_checked()
        page.locator("#group-modal").get_by_role("button", name="Cancel").click()
        page.evaluate("pinActiveColumn('left')")
        assert 0 < page.locator("#pin-field option").count() <= 100
        page.locator("#pin-fields-search").fill("field3_799")
        assert page.locator("#pin-field option").all_text_contents() == ["field3_799"]
        page.locator("#pin-field-modal").get_by_role("button", name="Cancel").click()
        page.evaluate("openColumnManager()")
        assert page.locator("#columns-list input[data-col]").count() == 100
        page.fill("#column-search", "field3_799")
        page.click("#columns-list [data-jump-column]")
        page.wait_for_function(
            "rowsRequest === null && state.rows.some(row => row[state.columns.indexOf('field3_799')] === 'value-3-799')"
        )
        far = page.evaluate("state.columns.indexOf('field3_799')")
        assert page.locator(f"#head th[data-column='{far}']").count() == 1
        page.locator(f"#body tr[data-row='4'] td[data-cell='{far - 1}']").click()
        page.wait_for_selector("#details :text-is('value-3-799')")
        assert "undefined" not in page.inner_text("#details")
        page.fill(f"#head input[data-filter='{far - 1}']", "value-3-799")
        page.locator(f"#head input[data-filter='{far - 1}']").press("Enter")
        page.wait_for_function("state.total === 1 && rowsRequest === null")
        assert "value-3-799" in page.inner_text("#body")
        page.locator(f"#body tr[data-row='4'] td[data-cell='{far - 1}']").click()
        page.wait_for_selector("#note-input")
        page.fill("#note-input", "Follow this source record")
        with page.expect_response(lambda response: response.url.endswith("/bookmark")):
            page.click("#note-save")
        page.select_option("#import-layout", "files")
        page.wait_for_function("state.openCase.analyses.length === 4 && rowsRequest === null")
        assert len(page.evaluate("state.columns")) == 802
        assert page.evaluate("state.total") == 1
        assert page.locator("#note-input").count() == 0, (
            "stale note editors must close with the old grid"
        )
        page.locator("#tree [data-analysis]").filter(has_text="source3.csv").click()
        page.wait_for_function("rowsRequest === null")
        page.locator("#body tr[data-row='1'] td[data-cell]").first.click()
        page.wait_for_selector("#note-input")
        assert page.input_value("#note-input") == "Follow this source record"


def test_reopening_wide_grid_reuses_server_confirmed_labels(wide_case):
    root, _ = wide_case
    with serving(root) as base, browser_page(base, "Wide combined") as page:
        page.wait_for_function("!rowsRequest && !!state.payload?.column_schema")
        digest = page.evaluate("state.payload.column_schema")
        page.select_option("#import-layout", "files")
        page.wait_for_function(
            "state.openCase.analyses.length === 4 && !rowsRequest && state.rows.length"
        )
        with page.expect_response(
            lambda response: "/rows?" in response.url and digest in response.url
        ) as reply:
            page.select_option("#import-layout", "combined")
        response = reply.value.json()
        assert response["column_schema"] == digest and "columns" not in response
        page.wait_for_function(
            "state.openCase.analyses.length === 1 && !rowsRequest && state.columns.length === 3206"
        )
        assert page.evaluate("state.columns.at(-1)") == "field3_799"


def test_wide_grid_can_open_with_a_saved_pin_outside_initial_projection(wide_case):
    root, identifier = wide_case
    with serving(root) as base:
        endpoint = f"{base}/api/cases/{identifier}/analyses/0"
        initial = httpx.get(endpoint + "/rows").raise_for_status().json()
        far = initial["columns"].index("field3_799")
        assert far not in initial["projection"]
        httpx.post(endpoint + "/display", json={"pinned_right": [far - 1]}).raise_for_status()
        with browser_page(base, "Wide combined") as page:
            page.wait_for_function(
                "(far) => rowsRequest === null && state.rows.some(row => row[far] === 'value-3-799')",
                arg=far,
            )
            assert not page.locator("#gridbody").evaluate("node => node.inert")
            # Opening a grid should succeed even when painting the saved layout
            # needs a second projection request for a far-offscreen pinned column.
            assert page.evaluate("selectReviewAnalysis(state.analysis)")
            page.wait_for_function(
                "(far) => rowsRequest === null && state.rows.some(row => row[far] === 'value-3-799')",
                arg=far,
            )
            assert page.locator(f"#head th[data-column='{far}']").count() == 1
            assert (
                page.locator(f"#body tr[data-row='4'] td[data-cell='{far - 1}']").inner_text()
                == "value-3-799"
            )


def test_sparse_50k_row_collection_repeated_layouts_keep_far_evidence(tmp_path):
    root = tmp_path / "cases"
    root.mkdir()
    source = tmp_path / "evidence"
    source.mkdir()
    rows_per_source = 6250
    fields = 160
    for number in range(8):
        family = "amcache" if number < 4 else "prefetch"
        with (source / f"{family}-{number}.csv").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(
                ["Timestamp", "Message"] + [f"Field_{number}_{i}" for i in range(fields)]
            )
            for index in range(rows_per_source):
                values = [""] * fields
                values[0] = f"head-{number}-{index}"
                values[-1] = f"tail-{number}-{index}"
                writer.writerow(["2026-11-01T10:00:00Z", f"Evidence {number}/{index}"] + values)
    identifier = InvestigationLibrary(root).create("Sparse 50k", "", "windows")["id"]
    library = Library(root)
    try:
        started = time.perf_counter()
        library.import_source(identifier, source, organization="combined")
        print(f"Sparse 50k actual folder import: {time.perf_counter() - started:.2f}s")
        assert len(library.case(identifier)["analyses"]) == 1
    finally:
        library.close()

    with serving(root) as base, browser_page(base, "Sparse 50k") as page:
        assert page.evaluate("state.total") == 50000
        assert page.evaluate("state.columns.length") > 1280
        assert page.locator("#head th[data-column]").count() < 35
        assert page.locator("#body td").count() < 8000
        for mode, count in (
            ("artifacts", 2),
            ("files", 8),
            ("combined", 1),
            ("artifacts", 2),
            ("combined", 1),
        ):
            started = time.perf_counter()
            page.select_option("#import-layout", mode)
            page.wait_for_function(
                "([mode, count]) => state.openCase.layout === mode && state.openCase.analyses.length === count "
                "&& rowsRequest === null && !document.getElementById('import-layout').disabled",
                arg=[mode, count],
                timeout=120000,
            )
            assert (
                page.evaluate(
                    "state.openCase.analyses.reduce((sum, entry) => sum + Number(entry.source_info.rows), 0)"
                )
                == 50000
            )
            assert page.locator("#body td").count() < 8000
            expect(page.locator("#grid-loading")).to_be_hidden()
            print(f"Sparse 50k browser layout {mode}: {time.perf_counter() - started:.2f}s")

        # Jump to the very last source record, then project a far field without
        # losing the original evidence value in the sparse union.
        page.click("#grid-tools")
        page.click("#grid-go-to")
        page.fill("#grid-go-value", "50000")
        page.click("#grid-go-submit")
        expect(page.locator("#grid-go-modal")).to_be_hidden()
        page.wait_for_function("state.selected === 50000 && rowsRequest === null")
        page.evaluate("openColumnManager()")
        page.fill("#column-search", "Field_7_159")
        page.click("#columns-list [data-jump-column]")
        page.wait_for_function(
            "rowsRequest === null && state.rows.some(row => row[state.columns.indexOf('Field_7_159')] === 'tail-7-6249')",
            timeout=20000,
        )
        far = page.evaluate("state.columns.indexOf('Field_7_159')")
        expect(page.locator(f"#body td[data-cell='{far - 1}']").last).to_have_text("tail-7-6249")
        assert page.locator("#body td").count() < 8000


def test_wide_headers_follow_a_continuous_scroll_without_a_blank_viewport(wide_case):
    root, _identifier = wide_case
    with serving(root) as base, browser_page(base, "Wide combined") as page:
        page.wait_for_function("rowsRequest === null")
        grid = page.locator("#gridbody")
        grid.hover()
        page.mouse.wheel(540, 0)
        page.wait_for_function("document.getElementById('gridbody').scrollLeft > 400")
        assert grid.evaluate("box => getComputedStyle(box).overscrollBehaviorX") == "contain"
        visible = page.evaluate("""async () => {
          const wrap = document.getElementById('gridbody');
          for (let step = 0; step < 8; step++) {
            wrap.scrollLeft = 40000 + step * 200;
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          }
          const box = wrap.getBoundingClientRect();
          return [...document.querySelectorAll('#head th[data-column]')].filter(th => {
            const rect = th.getBoundingClientRect();
            return rect.right > box.left && rect.left < box.right;
          }).length;
        }""")
        assert visible > 0, "headers must render while scrolling, before the scroll stops"
        # A Windows file-family schema exceeded Chromium's 33,554,432px CSS
        # limit. Exercise the viewport math without constructing 145k DuckDB fields.
        geometry = page.evaluate("""() => {
          const names = state.columns, grid = document.getElementById('grid'), wrap = grid.parentElement;
          const original = grid.style.width, start = wrap.scrollLeft;
          try {
            state.columns = Array(145364).fill('A sufficiently wide real-world Windows field name');
            const viewport = document.getElementById('gridbody');
            viewport.scrollLeft = 0;
            const width = GRID_LEADING_WIDTH + columnWindow().reduce((n, item) => n + item.width, 0);
            grid.style.width = width + 'px';
            const last = state.columns.length - 1;
            viewport.scrollLeft = viewport.scrollWidth;
            const tail = columnWindow().filter(x => x.index !== undefined);
            viewport.scrollLeft = (viewport.scrollWidth - viewport.clientWidth) / 2;
            const middle = columnWindow().filter(x => x.index !== undefined);
            return {width, tail: tail.at(-1).index, last, middle: middle[0].index, mounted: tail.length};
          } finally {
            state.columns = names; grid.style.width = original; wrap.scrollLeft = start;
          }
        }""")
        assert geometry["width"] < 33_554_432 and geometry["mounted"] < 50
        assert geometry["tail"] == geometry["last"]
        assert abs(geometry["middle"] - geometry["last"] / 2) < 30


def test_wide_grid_fills_a_larger_desktop_after_resizing(wide_case):
    root, _identifier = wide_case
    with serving(root) as base, browser_page(base, "Wide combined", width=1280) as page:
        page.wait_for_function("rowsRequest === null")
        page.set_viewport_size({"width": 2560, "height": 1440})
        page.wait_for_function(
            """() => {
          const edge = document.getElementById('gridbody').getBoundingClientRect().right;
          return [...document.querySelectorAll('#head th[data-column]')].some(th => th.getBoundingClientRect().right >= edge);
        }""",
            timeout=10000,
        )
        assert page.locator("#head th[data-column]").count() < 40
