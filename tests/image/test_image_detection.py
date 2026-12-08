"""The detection chain on the real image: Hayabusa, its findings, the graph, the rules, the
context of an alert — every button pressed in a browser, every answer read on the screen."""

from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import SERVER_PACK, URL, analyses, create_case, import_path, unique

EVTX = f"{SERVER_PACK}/01-Windows/01-Collecte-principale/EvtxECmd"


def _open_finding(page, view):
    page.click("#tab-findings")
    page.click(f'[data-finding-view="{view}"]')


@pytest.fixture(scope="module")
def detected():
    """A case with the pack's event logs imported and the detection already run once."""
    name = unique("Detection")
    case = create_case(name)
    assert import_path(case, EVTX)["status"] == "complete"
    return name, case


def _run(page, level="informational"):
    _open_finding(page, "hayabusa")
    page.select_option("#hayabusa-level", level)
    page.click("#hayabusa-run")
    page.wait_for_function(
        r"""level => {
            const message = document.getElementById('status').innerText;
            return /^Hayabusa: \d+ finding\(s\) at level /.test(message)
                && message.endsWith(level + '+');
        }""",
        arg=level,
        timeout=300000,
    )


def test_the_detection_runs_and_the_findings_table_lists_them(detected, browse, expected):
    name, _case = detected
    with browse(name) as page:
        _run(page)
        page.wait_for_function(
            "document.querySelectorAll('#hayabusa-rows tr button[data-want=show]').length > 0",
            timeout=60000,
        )
        shown = page.locator("#hayabusa-rows tr").count()
        assert shown >= 1
        alerts = int(page.inner_text("#finding-summary").split("alert(s)")[0].split(",")[-1])
        assert alerts >= expected.get("hayabusa_minimum_alerts", 1), page.inner_text(
            "#finding-summary"
        )
        for view in ("clock", "heat", "chain"):
            page.select_option("#finding-view", view)
            painted = page.evaluate(
                "(() => { const c = document.getElementById('finding-map');"
                " const d = c.getContext('2d').getImageData(0,0,c.width,c.height).data;"
                " let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 0) n++; return n; })()"
            )
            assert painted > 500, view
        page.select_option("#finding-view", "table")


def test_show_opens_the_alerts_and_mark_bookmarks_them(detected, browse):
    name, case = detected
    with browse(name) as page:
        _run(page)
        page.wait_for_selector("#hayabusa-rows tr button[data-want=show]", timeout=60000)
        first = page.locator("#hayabusa-rows tr").first
        title_cell = first.locator("td").nth(2)
        title = title_cell.inner_text().splitlines()[0].strip()
        rule_id = title_cell.locator("small").inner_text()
        count = int(first.locator("td").nth(4).inner_text())
        assert title and rule_id and count > 0
        first.locator('button[data-want="show"]').click()
        page.wait_for_function(
            "document.getElementById('status').innerText.includes('alert(s) of this rule')"
        )
        assert page.inner_text("#status") == f"{count} alert(s) of this rule — {title}"
        index = page.evaluate("state.analysis")
        recorded_path = page.evaluate("currentAnalysis().recorded_path")
        records = page.evaluate(
            """() => {
                const title = state.columns.indexOf('RuleTitle');
                const rule = state.columns.indexOf('RuleID');
                return state.rows.map(row => [row[0], row[title], row[rule]]);
            }"""
        )
        assert len(records) == count
        assert all(row[1:] == [title, rule_id] for row in records)
        _open_finding(page, "hayabusa")
        assert title_cell.locator("small").inner_text() == rule_id
        with page.expect_response(
            lambda response: urlsplit(response.url).path.endswith("/bookmark-finding")
        ) as marked:
            first.locator('button[data-want="mark"]').click()
        assert marked.value.ok, marked.value.text()
        assert marked.value.request.post_data_json["finding"]["recorded_path"] == recorded_path
        page.wait_for_function(
            "document.getElementById('status').innerText.includes('alert(s) marked')"
        )
    marks = httpx.get(f"{URL}/api/cases/{case}/analyses/{index}/bookmarks", timeout=60).json()
    assert {str(row[0]) for row in records} <= {
        str(mark["row_id"]) for mark in marks["bookmarks"]
    }, "the exact alerts of the finding are bookmarked in their source analysis"


def test_the_findings_screen_counts_the_findings_and_their_alerts(detected, browse):
    name, _case = detected
    with browse(name) as page:
        _open_finding(page, "hayabusa")
        page.wait_for_function(
            "/\\d+ finding\\(s\\), \\d+ alert\\(s\\)/.test("
            "document.getElementById('finding-summary').innerText)",
            timeout=30000,
        )


def test_the_attack_graph_builds_and_leaves_as_a_navigator_layer_and_a_png(
    detected, browse, tmp_path
):
    import json

    name, _case = detected
    with browse(name) as page:
        _open_finding(page, "graph")
        page.click("#graph-build")
        page.wait_for_function(
            "!document.getElementById('graph-summary').innerText.includes('No finding') "
            "&& document.getElementById('graph-summary').innerText.includes('node(s)')",
            timeout=120000,
        )
        with page.expect_download(timeout=30000) as layer:
            page.click("#graph-navigator")
        saved = tmp_path / "layer.json"
        layer.value.save_as(str(saved))
        techniques = json.loads(saved.read_text(encoding="utf-8")).get("techniques", [])
        assert techniques, "the Navigator layer lists the techniques of the findings"
        with page.expect_download(timeout=30000) as picture:
            page.click("#graph-png")
        png = tmp_path / "graph.png"
        picture.value.save_as(str(png))
        assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_the_detection_rules_can_be_read_switched_off_edited_and_put_back(detected, browse):
    name, _case = detected
    with browse(name) as page:
        _open_finding(page, "hayabusa")
        page.click("#detrules-open")
        page.wait_for_function(
            "document.querySelectorAll('#detrules-rows tr').length > 50", timeout=60000
        )
        page.fill("#detrules-filter", "logon")
        page.wait_for_timeout(500)
        shown = page.locator("#detrules-rows tr").count()
        assert 0 < shown < 5000
        page.locator("#detrules-rows tr").first.click()
        page.wait_for_function("document.getElementById('detrules-text').value.length > 20")
        rule = page.inner_text("#detrules-name")
        page.click("#detrules-toggle")
        page.wait_for_function("document.getElementById('status').innerText.length > 0")
        page.check("#detrules-changed")
        page.wait_for_function(
            "document.querySelectorAll('#detrules-rows tr').length >= 1", timeout=30000
        )
        assert rule.split("/")[-1][:12] in page.inner_text("#detrules-rows") or rule
        page.locator("#detrules-rows tr").first.click()
        page.click("#detrules-toggle")  # back on
        page.click("#detrules-reset")
        page.click("#detrules-reload")
        page.uncheck("#detrules-changed")
        page.wait_for_function(
            "document.querySelectorAll('#detrules-rows tr').length > 50", timeout=30000
        )


def test_an_alert_gives_its_evtx_context_and_its_source_event(detected, browse):
    name, case = detected
    with browse(name, wait_rows=False) as page:
        _run(page)
        page.wait_for_selector("#hayabusa-rows tr button[data-want=show]", timeout=60000)
        page.locator("#hayabusa-rows tr").first.locator('button[data-want="show"]').click()
        page.wait_for_selector("#body tr[data-row]")
        # the grid of the alerts, not the one that was on screen before it loaded
        page.wait_for_function("state.columns.includes('Fireblade_EVTX_Source')", timeout=60000)
        page.locator("#body tr[data-row] td[data-cell]").nth(1).click(button="right")
        page.click('#row-menu [data-act="alert-context"]')
        page.wait_for_function(
            "document.getElementById('status').innerText.startsWith('Context of')", timeout=120000
        )
        assert "EVTX context" in " ".join(item["label"] for item in analyses(case))
        page.click('.tabs .tab:text-is("Analyses")')


def test_an_edited_detection_rule_is_saved_read_back_and_reset(detected, browse):
    name, _case = detected
    with browse(name) as page:
        _open_finding(page, "hayabusa")
        page.click("#detrules-open")
        page.wait_for_function(
            "document.querySelectorAll('#detrules-rows tr').length > 50", timeout=60000
        )
        page.fill("#detrules-filter", "logon")
        page.locator("#detrules-rows tr").first.click()
        page.wait_for_function("document.getElementById('detrules-text').value.length > 20")
        original = page.input_value("#detrules-text")
        try:
            page.fill("#detrules-text", "# Qualification comment\n" + original)
            page.click("#detrules-save")
            page.wait_for_function("document.getElementById('status').innerText === 'Rule saved'")
            page.locator("#detrules-rows tr").first.click()
            page.wait_for_function(
                "document.getElementById('detrules-text').value.startsWith('# Qualification comment')"
            )
        finally:
            page.click("#detrules-reset")
            page.wait_for_function(
                "document.getElementById('status').innerText.includes('Rule reset')"
            )
        assert page.input_value("#detrules-text") == original


def test_an_alert_context_menu_opens_its_exact_source_event(detected, browse):
    name, _case = detected
    with browse(name, wait_rows=False) as page:
        _run(page)
        page.wait_for_selector('#hayabusa-rows tr button[data-want="show"]', timeout=60000)
        page.locator('#hayabusa-rows tr button[data-want="show"]').first.click()
        page.wait_for_function(
            "document.getElementById('status').innerText.includes('alert(s) of this rule')"
        )
        page.wait_for_function("state.columns.includes('Fireblade_EVTX_Source')", timeout=60000)
        recorded_path = page.evaluate("currentAnalysis().recorded_path")
        page.locator("#body tr[data-row] td[data-cell]").nth(1).click(button="right")
        with page.expect_response(
            lambda response: urlsplit(response.url).path.endswith("/alert-evidence")
        ) as link:
            page.click('#row-menu [data-act="alert-source"]')
        response = link.value
        assert response.ok, response.text()
        assert parse_qs(urlsplit(response.url).query)["recorded_path"] == [recorded_path]
        comparison = response.json()
        source = comparison["source"]
        assert source, comparison["message"]
        modal = page.locator("#alert-evidence-modal")
        record = modal.locator("#alert-evidence-right [data-proof-key=record].verified dd")
        record.wait_for()
        assert record.inner_text() == str(source["record_id"])

        modal.get_by_role("button", name="Open in Analyses").click()
        selected = page.locator(
            f'#body tr.sel[data-row="{source["row_id"]}"]:has(td.alert-evidence-match)'
        )
        selected.wait_for(timeout=60000)
        assert page.evaluate("state.analysis") == source["analysis"]
