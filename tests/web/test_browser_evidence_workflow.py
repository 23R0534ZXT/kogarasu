"""End-to-end navigation, case reasoning and reviewed client exports."""

from urllib.parse import parse_qs, urlsplit

import httpx
from _browser import browser_page
from conftest import make_case


def test_jump_dialog_can_select_an_identifier_among_145363_columns(server):
    name = "Wide identifier chooser"
    make_case(server, name, "Host\nLAB\n")
    with browser_page(server[0], name) as page:
        page.evaluate("""() => {
            state.columns = ["Row", ...Array.from({length: 145362}, (_, i) => "column-" + i), "EventRecordID"];
        }""")
        page.click("#grid-tools")
        page.click("#grid-go-to")
        assert page.locator("#grid-go-modal").is_visible()
        assert page.locator("#grid-go-column option").count() == 0
        page.select_option("#grid-go-mode", "event")
        assert page.locator("#grid-go-column").input_value() == "145362"
        assert page.locator("#grid-go-column option").count() <= 101
        page.get_by_role("button", name="Next identifier columns").click()
        assert page.locator("#grid-go-column option").count() == 100
        search = page.get_by_role("searchbox", name="Find an identifier column")
        search.fill("column-145361")
        assert page.locator("#grid-go-column").input_value() == "145361"
        search.fill("absent-test-column")
        assert page.locator("#grid-go-submit").is_disabled()
        page.select_option("#grid-go-mode", "position")
        assert page.locator("#grid-go-submit").is_enabled()


def test_jump_to_sorted_rows_and_open_a_copied_link_after_relayout(server):
    base = server[0]
    name = "Evidence navigation"
    csv = "EventRecordID,Host,Description\n" + "".join(
        f"EV-{i:04d},LAB,Entry {i}\n" for i in range(1, 271)
    )
    identifier = make_case(server, name, csv)
    case_url = f"{base}/api/cases/{identifier}"
    with browser_page(base, name) as page:
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        # Two clicks produce the descending order.
        sort = page.locator('#head th[data-column="1"]')
        sort.click()
        sort.click()
        page.wait_for_function("state.descending && rowsRequest === null")
        page.click("#grid-tools")
        page.click("#grid-go-to")
        page.fill("#grid-go-value", "205")
        page.click("#grid-go-submit")
        page.wait_for_function("state.selected === 66")
        # A located record near a window edge starts a second request for the
        # neighbouring rows. The new window contains the same selected record.
        page.wait_for_function("state.offset === 70 && rowsRequest === null")
        assert "sel" in page.locator('#body tr[data-row="66"]').get_attribute("class").split()
        assert page.evaluate("state.selected") == 66
        # A second Go to supersedes the pending scroll to the start. Release
        # that older response after locating the event to exercise the race.
        page.evaluate("""() => {
            const fetchPage = window.fetch;
            window.fetch = async (path, options) => {
                const url = new URL(path, location.href);
                if (!window.releaseScroll && url.pathname.endsWith("/rows")
                    && url.searchParams.get("offset") === "0") {
                    window.scrollSignal = options.signal;
                    await new Promise(resolve => { window.releaseScroll = resolve; });
                }
                return fetchPage(path, options);
            };
            document.getElementById("gridbody").scrollTop = 0;
        }""")
        page.wait_for_function("Boolean(window.releaseScroll)")
        page.click("#grid-tools")
        page.click("#grid-go-to")
        page.select_option("#grid-go-mode", "event")
        assert page.locator("#grid-go-column").input_value() == "0"
        page.fill("#grid-go-value", "EV-0230")
        page.click("#grid-go-submit")
        row = page.locator('#body [data-row="230"]')
        row.wait_for()
        assert page.evaluate("window.scrollSignal.aborted")
        page.evaluate("window.releaseScroll()")
        row.locator("td[data-cell]").first.click(button="right")
        page.locator('#row-menu [data-act="copy-row-link"]').click()
        page.wait_for_function(
            "document.getElementById('status').textContent.includes('Evidence link copied')"
        )
        link = page.evaluate("navigator.clipboard.readText()")
        assert parse_qs(urlsplit(link).fragment)["line"] == ["230"]

        before = httpx.get(case_url).raise_for_status().json()["analyses"][0]["path"]
        httpx.post(case_url + "/reorganize", json={"mode": "combined"}).raise_for_status()
        after = httpx.get(case_url).raise_for_status().json()["analyses"][0]["path"]
        assert before != after
        page.goto("about:blank")
        page.goto(link)
        dialog = page.locator("#source-row-modal")
        dialog.get_by_text("EV-0230", exact=True).wait_for()
        assert dialog.get_by_text("Entry 230", exact=True).is_visible()


def test_hypothesis_links_observations_and_retains_pending_checks(server):
    base = server[0]
    name = "Reasoning workspace"
    identifier = make_case(server, name, "Host,Description\nLAB,One\nLAB,Two\n")
    case_url = f"{base}/api/cases/{identifier}"
    observations = []
    for row, text in enumerate(["Supports the question", "Contradicts the question"], 1):
        observations.append(
            httpx.post(
                case_url + "/tracking/events",
                json={
                    "analysis": 0,
                    "row": row,
                    "description": text,
                },
            )
            .raise_for_status()
            .json()
        )
    with browser_page(base, name) as page:
        page.click("#tab-actions")
        page.click('[data-sub="tracking"]')
        page.click("#hypotheses-open")
        page.click("#hypothesis-new")
        page.fill("#hypothesis-question", "Did the timeline establish the sequence?")
        for observation, stance in zip(observations, ["supports", "contradicts"], strict=True):
            page.select_option("#hypothesis-observation", observation["id"])
            page.select_option("#hypothesis-stance", stance)
            page.click("#hypothesis-link")
        page.fill("#hypothesis-check", "Confirm the source clock")
        page.click("#hypothesis-add-check")
        page.locator("#hypothesis-checks").get_by_role("checkbox").check()
        page.fill("#hypothesis-check", "Review the second record")
        page.click("#hypothesis-add-check")
        page.select_option("#hypothesis-verdict", "inconclusive")
        page.get_by_role("button", name="Save hypothesis").click()
        page.get_by_text("Inconclusive · 1 remaining check(s)").wait_for()
        page.keyboard.press("Escape")
        page.click("#hypotheses-open")
        page.get_by_role("button", name="Did the timeline establish the sequence?").click()
        assert page.locator("#hypothesis-links a").count() == 2
        assert page.locator('[data-hypothesis-stance="1"]').input_value() == "contradicts"
        assert page.locator("#hypothesis-checks").get_by_role("checkbox").first.is_checked()

    entry = httpx.get(case_url + "/hypotheses").raise_for_status().json()["hypotheses"][0]
    httpx.delete(case_url + f"/tracking/events/{observations[1]['id']}").raise_for_status()
    stale = httpx.post(case_url + "/hypotheses", json={**entry, "links": entry["links"][:1]})
    assert stale.status_code == 400 and "changed" in stale.text
    links = httpx.get(case_url + "/hypotheses").raise_for_status().json()["hypotheses"][0]["links"]
    assert links == entry["links"][:1]


def test_report_exports_the_exact_masked_preview(server):
    base = server[0]
    name = "Report review"
    identifier = make_case(server, name, "Host,Record\nLAB,One\n")
    case_url = f"{base}/api/cases/{identifier}"
    with browser_page(base, name) as page:
        page.click('[data-menu="case"]')
        page.locator('[data-for="case"] [data-act="report"]').click()
        page.select_option("#report-type", "client")
        page.fill("#client-title", "Report for LAB-PRIVATE")
        page.fill("#client-analyst", "Alice & Bob")
        page.fill("#client-redactions", "lab-private => Workstation A\nAlice & Bob")
        page.select_option("#client-language", "fr")
        page.click("#client-preview-button")
        page.locator("#report-result").get_by_text("3 replacement(s)", exact=False).wait_for()
        markup = page.locator("#client-preview-frame").get_attribute("srcdoc")
        assert 'lang="fr"' in markup and "Résumé exécutif" in markup
        assert "Workstation A" in markup and "***" in markup
        assert "LAB-PRIVATE" not in markup and "Alice &amp; Bob" not in markup
        page.locator('[data-act="report-build"]').click()
        link = page.locator("#report-result a")
        link.wait_for()
        assert httpx.get(base + link.get_attribute("href")).raise_for_status().text == markup
        page.locator('[data-act="report-build-word"]').click()
        word = page.locator('#report-result a[href$=".docx"]')
        word.wait_for()
        from io import BytesIO

        from docx import Document

        doc = Document(
            BytesIO(httpx.get(base + word.get_attribute("href")).raise_for_status().content)
        )
        assert "Résumé exécutif" in doc.element.xml and "LAB-PRIVATE" not in doc.element.xml

    params = {
        "title": "LAB-PRIVATE",
        "analyst": "Alice & Bob",
        "redactions": [
            {"value": "lab-private", "replacement": "Workstation A"},
            {"value": "Alice & Bob"},
        ],
        "preview": True,
    }
    draft = httpx.post(case_url + "/client-report", json=params).raise_for_status().json()
    exported = (
        httpx.post(
            case_url + "/client-report",
            json={"preview_token": draft["preview_token"], "pdf": True},
            timeout=180,
        )
        .raise_for_status()
        .json()
    )
    pdf = httpx.get(base + exported["url"]).raise_for_status().content
    from io import BytesIO

    import pytest

    pypdf = pytest.importorskip("pypdf")
    report = pypdf.PdfReader(BytesIO(pdf))
    assert report.metadata.title == "Workstation A"
    contents = " ".join(item.extract_text() for item in report.pages)
    assert "Alice" not in contents and "LAB-PRIVATE" not in contents


def test_client_word_report_uses_the_uploaded_template_until_reset(server, tmp_path):
    from io import BytesIO

    from docx import Document
    from docx.shared import Mm

    base = server[0]
    name = "Report template review"
    make_case(server, name, "Host,Record\nLAB,One\n")
    template = tmp_path / "sample-layout.docx"
    master = Document()
    master.sections[0].left_margin = Mm(17)
    master.add_paragraph("Old sample incident")
    master.save(template)

    with browser_page(base, name) as page:
        page.click('[data-menu="case"]')
        page.locator('[data-for="case"] [data-act="report"]').click()
        page.select_option("#report-type", "client")
        panel = page.locator("#report-template")
        panel.get_by_role("button", name="Import a template…").wait_for(timeout=3000)
        panel.locator('input[type="file"]').set_input_files(template)
        panel.get_by_text(template.name, exact=True).wait_for(timeout=5000)

        def generate_word():
            page.locator('[data-act="report-build-word"]').click()
            link = page.locator('#report-result a[href$=".docx"]')
            link.wait_for(timeout=10000)
            response = httpx.get(base + link.get_attribute("href")).raise_for_status()
            return Document(BytesIO(response.content))

        themed = generate_word()
        assert round(themed.sections[0].left_margin.mm) == 17
        assert "Old sample incident" not in themed.element.xml

        panel.get_by_role("button", name="Use generic").click()
        generic = generate_word()
        assert round(generic.sections[0].left_margin.mm) == 25
