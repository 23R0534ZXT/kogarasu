"""Case navigation keeps the analyst's unsaved diagram until they agree to discard it."""

from _audit import command, import_more
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def _open_graph(page):
    command(page, "show-graph", menu="findings")
    page.get_by_label("Graph scope").select_option(label="My graphs")
    expect(page.locator("#analyst-workspace")).not_to_have_attribute("inert", "")


def _draft(page):
    _open_graph(page)
    page.get_by_role("button", name="Investigation flow template").click()
    expect(page.locator("#diagram-status")).to_have_text("Unsaved changes")


def _respond(page, approve):
    prompts = []

    def answer(dialog):
        if dialog.type == "beforeunload":
            dialog.accept()
            return
        prompts.append(dialog.message)
        if approve(dialog.message):
            dialog.accept()
        else:
            dialog.dismiss()

    page.on("dialog", answer)
    return prompts


def test_closing_a_case_gives_the_analyst_a_chance_to_keep_the_draft(server):
    title = "Draft before case close"
    make_case(server, title, "Host\nA\n")
    with browser_page(server[0], title) as page:
        _draft(page)
        discard = False
        prompts = _respond(page, lambda _: discard)
        command(page, "close-case")
        expect(page.locator("#casecombo-label")).to_have_text(title, timeout=1000)
        expect(page.get_by_label("Graph name")).to_have_value("Investigation flow")
        discard = True
        command(page, "close-case")
        expect(page.locator("#casecombo-label")).to_have_text("No case open")
        assert len(prompts) == 2 and all("unsaved" in message.lower() for message in prompts)


def test_switch_case_keeps_the_first_draft_on_cancel_and_the_cases_separate_on_discard(server):
    first, second = "Draft before case switch", "Next graph case"
    make_case(server, first, "Host\nA\n")
    make_case(server, second, "Host\nB\n")
    with browser_page(server[0], first) as page:
        _draft(page)
        discard = False
        prompts = _respond(page, lambda _: discard)
        page.get_by_role("tab", name="Cases", exact=True).click()
        row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=second, exact=True))
        with page.expect_event("dialog", timeout=2500):
            row.dblclick()
        _open_graph(page)
        expect(page.locator("#casecombo-label")).to_have_text(first, timeout=1000)
        expect(page.get_by_label("Graph name")).to_have_value("Investigation flow")
        assert len(prompts) == 1
        discard = True
        page.get_by_role("tab", name="Cases", exact=True).click()
        row.dblclick()
        expect(page.locator("#casecombo-label")).to_have_text(second)
        _open_graph(page)
        expect(page.get_by_label("Graph name")).to_have_value("")
        assert len(prompts) == 2


def test_reloading_the_same_case_after_closing_an_analysis_keeps_the_draft_and_undo(server):
    title = "Draft during analysis refresh"
    make_case(server, title, "Host\nA\n")
    with browser_page(server[0], title) as page:
        import_more(page, server, "gates.csv", "Host\nB\n")
        _draft(page)
        prompts = _respond(page, lambda _: False)
        command(page, "open-analyses")
        page.locator("[data-analysis-close]").first.click()
        expect(page.locator("#status")).to_contain_text("Analysis closed")
        _open_graph(page)
        expect(page.get_by_label("Graph name")).to_have_value("Investigation flow", timeout=1000)
        expect(page.locator("#diagram-nodes .diagram-node")).to_have_count(4)
        page.get_by_role("button", name="Undo", exact=True).click()
        expect(page.locator("#diagram-nodes .diagram-node")).to_have_count(0)
        assert prompts == []


def test_reorganizing_evidence_keeps_the_open_diagram(server):
    title = "Draft during evidence reorganization"
    make_case(server, title, "Host\nA\n")
    with browser_page(server[0], title) as page:
        _draft(page)
        prompts = _respond(page, lambda _: False)
        page.get_by_role("tab", name="Analyses", exact=True).click()
        page.get_by_label("Analysis layout").select_option("combined")
        expect(page.locator("#status")).to_contain_text("Layout changed", timeout=30000)
        _open_graph(page)
        expect(page.get_by_label("Graph name")).to_have_value("Investigation flow", timeout=1000)
        assert prompts == []


def test_archive_respects_a_canceled_graph_discard_before_packing_the_case(server):
    title = "Draft before packing"
    identifier = make_case(server, title, "Host\nA\n")
    with browser_page(server[0], title) as page:
        _draft(page)
        prompts = _respond(page, lambda message: "unsaved" not in message.lower())
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.locator("#cases-view [data-act='free-space']").click()
        assert any("unsaved" in message.lower() for message in prompts)
        expect(page.locator("#casecombo-label")).to_have_text(title)
        assert not any(url.endswith(f"/{identifier}/archive") for url in requests)
        _open_graph(page)
        expect(page.get_by_label("Graph name")).to_have_value("Investigation flow")


def test_refused_archive_keeps_the_open_case_and_its_graph_draft(server):
    title = "Draft after a refused archive"
    identifier = make_case(server, title, "Host\nA\n")
    with browser_page(server[0], title) as page:
        # A case containing an original acquisition cannot release its working folder.
        url, root, _ = server
        import_more(page, (url, root, root), "original.csv", "Host\nB\n")
        _draft(page)
        _respond(page, lambda _: True)
        page.get_by_role("tab", name="Cases", exact=True).click()
        with page.expect_response(f"**/{identifier}/archive") as response:
            page.locator("#cases-view [data-act='free-space']").click()
        assert not response.value.ok
        expect(page.locator("#casecombo-label")).to_have_text(title, timeout=1000)
        _open_graph(page)
        expect(page.get_by_label("Graph name")).to_have_value("Investigation flow")


def test_erasure_checks_the_graph_before_starting_the_job_and_only_once(server, tmp_path):
    title = "Draft on a disposable case"
    identifier = make_case(server, title, "Host\nA\n")
    with browser_page(server[0], title) as page:
        _draft(page)
        discard = False
        prompts = _respond(page, lambda _: discard)
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        command(page, "destroy-case")
        expect(page.locator("#destroy-certificate")).not_to_have_value("")
        page.locator("#destroy-certificate").fill(str(tmp_path / "certificates"))
        page.locator("#destroy-method").select_option("quick")
        page.locator("#destroy-operator").fill("Test operator")
        page.locator("#destroy-confirm").fill(title)
        button = page.locator("#destroy-modal [data-act='destroy-run']")
        button.click()
        expect(page.locator("#destroy-modal")).to_be_visible(timeout=1000)
        assert len(prompts) == 1 and "unsaved" in prompts[0].lower()
        assert not any(url.endswith(f"/{identifier}/destruction/jobs") for url in requests)
        discard = True
        button.click()
        expect(page.locator("#status")).to_contain_text("Case erased", timeout=30000)
        expect(page.locator("#casecombo-label")).to_have_text("No case open")
        assert len(prompts) == 2


def test_canceling_back_to_a_closed_case_keeps_its_navigation_history(server):
    title = "Draft before returning to library"
    make_case(server, title, "Host\nA\n")
    with browser_page(server[0], title) as page:
        _draft(page)
        prompts = _respond(page, lambda _: False)
        back = page.locator("#workspace-back")
        # Opening the case from the library recorded a visit without an open case.
        while page.evaluate("Boolean(reviewHistory.at(-1)?.caseId)"):
            back.click()
        expect(back).to_be_enabled()
        history_size = page.evaluate("reviewHistory.length")
        back.click()
        assert len(prompts) == 1
        expect(page.locator("#casecombo-label")).to_have_text(title)
        assert page.evaluate("reviewHistory.length") == history_size
        expect(back).to_be_enabled()
