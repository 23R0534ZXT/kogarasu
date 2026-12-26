"""The IOC hunt, as the desktop's panel runs it: the core's hunt, its counters, its pages, its export."""

import httpx
import pytest
from _audit import command
from _browser import browser_page
from conftest import make_case


@pytest.fixture()
def hunted(page):
    command(page, "show-ioc", menu="findings")
    page.fill("#ioc-input", "10.0.0.1\n10[.]0[.]0[.]2\nhxxp://nowhere[.]example/x\nalice")
    page.click("#ioc-scan")
    page.wait_for_function("iocState.list.length > 0", timeout=60000)
    return page


def test_the_hunt_normalises_each_indicator_and_counts_its_fields_and_rows(hunted):
    page = hunted
    rows = page.eval_on_selector_all(
        "#ioc-list-rows tr", "els => els.map(e => [...e.children].map(c => c.innerText))"
    )
    by_original = {row[1]: row for row in rows}
    assert by_original["10[.]0[.]0[.]2"][2] == "10.0.0.2"  # the defanged form is read as an address
    assert by_original["hxxp://nowhere[.]example/x"][2].startswith("http://nowhere.example")
    assert int(by_original["10.0.0.1"][4]) > 0 and int(by_original["10.0.0.1"][5]) > 0
    assert int(by_original["hxxp://nowhere[.]example/x"][4]) == 0
    summary = page.inner_text("#ioc-summary")
    assert "rows read" in summary and "matching fields" in summary and "details kept" in summary


def test_opening_a_different_case_clears_ioc_results_and_history(hunted, server):
    page = hunted
    other = make_case(server, "Case without IOC hunts")
    assert page.locator("#ioc-rows tr[data-hit]").count() > 0
    command(page, "refresh-cases")
    page.locator('[data-tab="cases"]').click()
    page.locator('#cases-body tr:has(td:text-is("Case without IOC hunts")) td').first.dblclick()
    page.wait_for_function(
        "document.getElementById('casecombo-label').textContent === 'Case without IOC hunts'"
    )
    command(page, "show-ioc", menu="findings")
    assert page.locator("#ioc-input").input_value() == ""
    assert page.locator("#ioc-rows tr[data-hit]").count() == 0
    with page.expect_response(f"**/api/cases/{other}/hunts") as history:
        page.locator("#ioc-history").focus()
    assert history.value.ok and history.value.json()["hunts"] == []


def test_a_detail_has_its_source_date_its_excerpt_and_its_rule(hunted):
    page = hunted
    first = page.eval_on_selector("#ioc-rows tr", "e => [...e.children].map(c => c.innerText)")
    assert first[0].startswith("2026-")  # the source date
    assert first[6] and first[7]  # the excerpt and the rule
    assert "IP address" in first[7]


def test_narrow_hunt_keeps_the_detail_count_and_excerpt_readable(hunted):
    page = hunted
    page.set_viewport_size({"width": 390, "height": 844})
    clipped = []
    for heading in ("Details", "Excerpt"):
        column = page.get_by_role("columnheader", name=heading, exact=True)
        column.scroll_into_view_if_needed()
        if column.evaluate("cell => cell.scrollWidth > cell.clientWidth"):
            clipped.append(heading)
    count = page.locator('#ioc-list-rows tr[data-ioc="1"] td').last
    assert count.inner_text() == "12"
    assert not clipped
    assert count.evaluate("cell => cell.scrollWidth <= cell.clientWidth")
    page.locator("#ioc-rows tr[data-hit]").first.get_by_role(
        "button", name="Open in Analyses"
    ).click()
    page.locator("#body tr.sel").first.wait_for()


def test_choosing_an_indicator_shows_only_its_details_and_all_iocs_shows_them_again(hunted):
    page = hunted
    total = page.evaluate("iocState.count")
    page.click('#ioc-list-rows tr[data-ioc="1"]')
    page.wait_for_function(f"iocState.selected === 1 && iocState.count < {total}")
    assert set(
        page.eval_on_selector_all("#ioc-rows tr", "els => els.map(e => e.children[1].innerText)")
    ) == {"10.0.0.1"}
    page.click("#ioc-all-iocs")
    page.wait_for_function(f"iocState.selected === null && iocState.count === {total}")


def test_details_come_in_pages_of_250(server):
    name = "IOC exact page boundary"
    make_case(server, name, "Timestamp,IP\n" + "2026-11-01T10:00:00Z,192.0.2.1\n" * 260)
    with browser_page(server[0], name) as page:
        command(page, "show-ioc", menu="findings")
        page.fill("#ioc-input", "192.0.2.1")
        page.click("#ioc-scan")
        page.wait_for_function("iocState.hits.length === 250", timeout=60000)
        assert page.evaluate("iocState.pageSize") == 250
        first = page.evaluate("iocState.hits.map(hit => hit.row_id)")
        page.click("#ioc-next")
        page.wait_for_function("iocState.offset === 250 && iocState.hits.length === 10")
        second = page.evaluate("iocState.hits.map(hit => hit.row_id)")
        assert first + second == list(range(1, 261))


def test_a_double_click_opens_the_source_row(hunted):
    page = hunted
    page.locator("#ioc-rows tr").first.dblclick()
    page.wait_for_selector("#source-row-modal.show", timeout=30000)
    page.wait_for_function(
        "document.getElementById('source-row-title').innerText.toLowerCase().includes('row')",
        timeout=30000,
    )


def test_open_in_analyses_selects_the_exact_match_and_keeps_the_hunt(hunted):
    page = hunted
    result = page.locator("#ioc-rows tr[data-hit]").first
    hit = page.evaluate("iocState.hits[0]")
    result.get_by_role("button", name="Open in Analyses").click(timeout=3000)
    page.locator('#tab-analyses[aria-selected="true"]').wait_for()
    row = page.locator(f'#body tr.sel[data-row="{hit["row_id"]}"]')
    row.wait_for()
    assert hit["indicator"] in row.inner_text()
    assert page.evaluate("state.analysis") == hit["analysis"]
    assert page.locator("#source-row-modal.show").count() == 0

    page.click("#workspace-back")
    result.wait_for()
    assert page.evaluate("iocState.hits[0].id") == hit["id"]


def test_a_saved_match_opens_its_original_record_in_a_combined_grid(server):
    base, _, evidence = server
    name = "IOC after merging sources"
    case = make_case(server, name)
    source = evidence / case
    (source / "first.csv").write_text("Host,Address,Record\nLAB,192.0.2.1,First source\n")
    (source / "second.csv").write_text(
        "Host,Address,Record\nLAB,192.0.2.58,Exact original record\n"
    )
    case_url = f"{base}/api/cases/{case}"
    httpx.post(
        case_url + "/import", json={"source": str(source), "organization": "files"}, timeout=30
    ).raise_for_status()
    hunt = (
        httpx.post(case_url + "/ioc-scan", json={"text": "192.0.2.58", "all": True}, timeout=30)
        .raise_for_status()
        .json()
    )
    assert len(hunt["hits"]) == 1 and hunt["hits"][0]["row_id"] == 1
    httpx.post(case_url + "/reorganize", json={"mode": "combined"}, timeout=30).raise_for_status()

    with browser_page(base, name, wait_rows=False) as page:
        command(page, "show-ioc", menu="findings")
        history = page.locator("#ioc-history")
        history.focus()
        history.select_option(hunt["hunt"])
        match = page.locator("#ioc-rows tr[data-hit]")
        match.get_by_role("button", name="Open in Analyses").click(timeout=5000)
        row = page.locator("#body tr.sel[data-row]")
        row.get_by_text("Exact original record", exact=True).wait_for(timeout=5000)
        assert row.get_attribute("data-row") == "2"
        assert page.locator("#source-row-modal.show").count() == 0


def test_the_hunt_exports_in_english_with_the_desktops_columns(hunted, tmp_path):
    page = hunted
    with page.expect_download(timeout=30000) as download:
        page.evaluate("void exportIocMatches()")
    target = tmp_path / "details.csv"
    download.value.save_as(str(target))
    header = target.read_text(encoding="utf-8-sig").splitlines()[0]
    assert "Normalized_IOC" in header and "Excerpt" in header and "Source_row" in header
    assert "Libellé" not in header and "Extrait" not in header
    with page.expect_download(timeout=30000) as summary:
        page.evaluate("void exportIocSummary()")
    other = tmp_path / "summary.csv"
    summary.value.save_as(str(other))
    text = other.read_text(encoding="utf-8-sig")
    assert "Matching_rows" in text.splitlines()[0] and "Found" in text


def test_importing_a_list_fills_the_box_and_hunts_nothing(page, tmp_path):
    command(page, "show-ioc", menu="findings")
    source = tmp_path / "list.csv"
    source.write_text("type,value,label\nip,10.0.0.3,jump host\nip,not-an-address,bad\n")
    page.set_input_files("#ioc-file", str(source))
    page.wait_for_function("document.getElementById('ioc-input').value.includes('10.0.0.3')")
    assert page.evaluate("iocState.hunt") is None  # nothing was hunted
    assert "valid IOC" in page.inner_text("#ioc-summary")
    assert "rejected" in page.inner_text("#ioc-summary")


def test_a_short_indicator_list_leaves_room_for_details_and_a_long_list_scrolls(hunted):
    page = hunted
    page.set_viewport_size({"width": 1920, "height": 1080})
    summary = page.locator(".ioc-summary-grid")
    details = page.locator("#ioc-rows").locator("xpath=ancestor::div[@class='gridwrap']")
    assert summary.bounding_box()["height"] < 150
    assert details.bounding_box()["height"] > summary.bounding_box()["height"] * 2
    page.fill("#ioc-input", "\n".join(f"10.0.0.{i}" for i in range(1, 121)))
    page.click("#ioc-scan")
    page.wait_for_function("iocState.list.length === 120", timeout=60000)
    assert summary.locator(".gridbody").evaluate("n => n.scrollHeight > n.clientHeight")
    assert details.bounding_box()["height"] > summary.bounding_box()["height"]


def test_grouped_matches_drill_to_a_source_and_return(hunted):
    page = hunted
    page.click("#ioc-group")
    page.locator("#table-group-levels input[value='indicator']").check()
    page.locator("#table-group-levels input[value='source']").check()
    page.click("#table-group-apply")
    page.locator("#ioc-rows [data-group-depth='0']").filter(has_text="10.0.0.1").click()
    page.locator("#ioc-rows [data-group-depth='1']").first.click()
    page.wait_for_selector("#ioc-rows [data-hit]")
    assert {row.inner_text() for row in page.locator("#ioc-rows tr td:nth-child(2)").all()} == {
        "10.0.0.1",
    }
    page.locator("#ioc-group-path").get_by_role("button", name="All groups").click()
    page.wait_for_selector("#ioc-rows [data-group-depth='0']")
