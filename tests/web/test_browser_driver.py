"""The Host behind the per-case driver, driven by a real browser.

In the container edition the analyst never talks to the case's service directly: the driver
serves ``/case/<id>/`` and forwards everything below it. Every path the page builds has to carry
that prefix, and the driver has to forward every verb the page uses. Docker is a fake here
(the driver's decisions are tested in test_agency.py); the case's service is the real one, on
the case's volume, started when the driver opens the case.

Skipped without Playwright and a Chromium; never failed for lack of them.
"""

import contextlib
import os
import sys
import types
from pathlib import Path

import httpx
import pytest
from _audit import command
from _browser import dismiss_feedback, serving  # noqa: E402

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402

from fireblade.web import agency  # noqa: E402

FAKE = Path(__file__).with_name("_fake_docker.py")


class LiveAgency(agency.Agency):
    """The driver's own decisions, with the case container replaced by an in-process service."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stack = contextlib.ExitStack()
        self.live = {}
        self.erasure_receipts = {}
        self.erasure_calls = []
        self.removed_cases = set()
        # Only catalogue availability changes in the erasure UI fixture.
        # Every physical file stays in place; never delegate destruction to
        # the real driver from this browser suite.
        physical_has = self.volumes.has
        self.volumes.has = lambda identifier: (
            identifier not in self.removed_cases and physical_has(identifier)
        )

    def open(self, identifier):
        if not self.volumes.has(identifier):
            raise KeyError(identifier)
        if identifier not in self.live:
            self.live[identifier] = self.stack.enter_context(
                serving(self.volumes.library(identifier))
            )
        return types.SimpleNamespace(url=self.live[identifier])

    def cases(self):
        catalogue = super().cases()
        catalogue["cases"] = [
            item for item in catalogue["cases"] if item["id"] not in self.removed_cases
        ]
        return catalogue

    def stub_erasure(self, identifier, *, partial=False, folder_removed=True):
        certificate = self.certificates / f"fixture-{identifier}.html"
        certificate.write_text(
            "<h1>Evidence destruction certificate — simulated receipt</h1>",
            encoding="utf-8",
        )
        volume = self.volumes.folder(identifier)
        self.erasure_receipts[identifier] = {
            "id": "fixture-receipt",
            "status": "partial" if partial else "complete",
            "method": "dod3",
            "files": 3,
            "deleted_files": 3,
            "verified_files": 3,
            "outside": 0,
            "certificate": str(certificate),
            "volume_removed": not partial,
            "folder_removed": folder_removed,
            "volume_error": "The case volume still contains residual files." if partial else None,
            "residue": [str(volume)] if partial else [],
            "journal": str(self.certificates / f"fixture-{identifier}.jsonl"),
        }
        return self.erasure_receipts[identifier]

    def destroy(self, identifier, payload=None, *, on_progress=None):
        """Exercise actual driver job routes with a non-destructive outcome fixture."""
        if identifier not in self.erasure_receipts:
            raise AssertionError("Erasure must be explicitly stubbed in this browser suite.")
        self.erasure_calls.append((identifier, dict(payload or {})))
        if on_progress:
            on_progress("Preparing simulated receipt", percent=95)
        receipt = dict(self.erasure_receipts[identifier])
        if receipt["folder_removed"]:
            self.removed_cases.add(identifier)
        return receipt


@pytest.fixture()
def driver(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(tmp_path / "docker.json"))
    live = LiveAgency(
        tmp_path / "volumes",
        tmp_path / "certificates",
        docker=agency.Docker([sys.executable, str(FAKE)]),
        max_open=3,
    )
    identifier = live.create("Container case", "one container per case", "linux")["id"]
    evidence = live.volumes.library(identifier) / "evidence"
    evidence.mkdir(exist_ok=True)
    (evidence / "access.log").write_text(
        "".join(
            f'10.0.0.{i % 4} - - [01/Nov/2026:10:{i % 60:02d}:00 +0000] "GET /p{i % 5} HTTP/1.1" {200 + (i % 3) * 100} 512 "-" "curl"\n'
            for i in range(60)
        )
    )
    with serving_app(live) as base:
        yield base, live, identifier, tmp_path
    live.stack.close()


@contextlib.contextmanager
def serving_app(live):
    """The driver's app on a free port (the shared helper serves a case service)."""
    import threading
    import time

    import uvicorn
    from _browser import free_port

    port = free_port()
    app = agency.create_app(live.volumes.root, live.certificates, agency=live)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture()
def page(driver):
    base, _live, identifier, _tmp = driver
    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None
        )
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no Chromium available: {exc}")
    page = browser.new_page(viewport={"width": 1400, "height": 850}, accept_downloads=True)
    page.errors, page.failed = [], []
    page.on("pageerror", lambda error: page.errors.append(str(error)))
    page.on(
        "response",
        lambda r: page.failed.append(f"{r.status} {r.request.method} {r.url}")
        if r.status >= 400 and "/api/" in r.url
        else None,
    )
    page.goto(f"{base}/case/{identifier}/")
    page.wait_for_selector("#menubar")
    dismiss_feedback(page)
    yield page
    assert not page.errors, page.errors
    browser.close()
    playwright.stop()


def _import_evidence(base, live, identifier):
    started = httpx.post(
        f"{base}/case/{identifier}/api/cases/{identifier}/import-jobs",
        data={
            "source": str(live.volumes.library(identifier) / "evidence"),
            "organization": "files",
        },
        timeout=30,
    )
    assert started.status_code == 200, started.text
    job = started.json()["job"]
    for _ in range(240):
        state = httpx.get(f"{base}/case/{identifier}/api/import-jobs/{job}").json()
        if state.get("status") not in ("running", "pending", "queued"):
            break
    assert state.get("status") == "complete", state


def test_the_driver_forwards_the_grid_page_requested_by_the_browser(driver):
    base, live, identifier, _tmp = driver
    _import_evidence(base, live, identifier)
    response = httpx.get(
        f"{base}/case/{identifier}/api/cases/{identifier}/analyses/0/rows",
        params={"offset": 4, "limit": 3},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    assert payload["offset"] == 4
    assert len(payload["rows"]) == 3


def test_the_driver_link_opens_the_requested_case(page):
    expect(page.locator("#casecombo-label")).to_have_text("Container case", timeout=5000)
    assert page.locator("#analysis-view").is_visible()


def test_the_page_under_the_prefix_opens_its_case_and_reads_its_evidence(page, driver):
    base, _live, identifier, _tmp = driver
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Container case")) td >> nth=0')
    page.wait_for_selector("#casecombo-label:has-text('Container case')", timeout=20000)
    # An import by server path, the way the Host reads a case's own evidence folder.
    _import_evidence(base, _live, identifier)
    command(page, "refresh-cases")
    page.click('.tabs .tab:text-is("Analyses")')
    page.wait_for_selector("#body tr[data-row]", timeout=20000)
    assert not page.failed, page.failed


def test_a_report_link_and_an_export_carry_the_case_prefix(page, driver):
    base, live, identifier, _tmp = driver
    _import_evidence(base, live, identifier)
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Container case")) td >> nth=0')
    page.wait_for_selector("#body tr[data-row]", timeout=30000)
    # The report is offered as a link under the prefix, and the link answers.
    page.evaluate("document.querySelector('.menu [data-act=\"report\"]').click()")
    page.wait_for_selector("#report-modal.show")
    page.select_option("#report-type", "client")
    page.click('#report-modal [data-act="report-build"]')
    page.wait_for_selector("#report-result a", timeout=60000)
    href = page.get_attribute("#report-result a", "href")
    assert href.startswith(f"/case/{identifier}/api/"), href
    assert httpx.get(base + href).status_code == 200
    # The export of the grid downloads through the prefix as well.
    page.click("#report-modal [data-act='settings-close']")
    with page.expect_download(timeout=20000) as download:
        page.evaluate("document.querySelector('.menu [data-act=\"export-csv\"]').click()")
    assert (
        download.value.path().stat().st_size > 0 if hasattr(download.value.path(), "stat") else True
    )
    assert not page.failed, page.failed


@pytest.mark.parametrize("follow_up", ["back", "refresh"])
def test_erasing_through_the_prefix_reaches_the_driver_and_leaves_only_the_certificate(
    page, driver, follow_up
):
    """Completed logical receipt, real UI and prefixed job routing; no actual erasure."""
    base, live, identifier, _tmp = driver
    receipt = live.stub_erasure(identifier)
    source = live.volumes.folder(identifier) / "evidence" / "access.log"
    before = source.read_bytes()
    requested = []
    page.on("request", lambda request: requested.append((request.method, request.url)))
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Container case")) td >> nth=0')
    page.wait_for_selector("#casecombo-label:has-text('Container case')", timeout=20000)
    page.evaluate("document.querySelector('.menu [data-act=\"destroy-case\"]').click()")
    page.wait_for_selector("#destroy-modal.show")
    page.fill("#destroy-operator", "A. Analyst")
    page.fill("#destroy-confirm", "Container case")
    page.click('#destroy-modal [data-act="destroy-run"]')
    page.wait_for_function(
        "document.getElementById('status').innerText.startsWith('Case erased')", timeout=60000
    )
    expect(page.locator("#status")).to_contain_text("3/3 file(s) verified and removed")
    expect(page.locator("#status")).to_contain_text(receipt["certificate"])
    expect(page.locator(f'#cases-body tr[data-case="{identifier}"]')).to_have_count(0)
    assert not page.failed, page.failed
    assert not live.volumes.has(identifier), "the simulated completed case is no longer routable"
    assert source.read_bytes() == before, "there is no physical erasure in this UI test"
    assert Path(receipt["certificate"]).is_file()
    _assert_driver_erasure_request(base, live, identifier, requested)
    if follow_up == "back":
        page.locator("#workspace-back").click()
        expect(page.get_by_role("tab", name="Analyses")).to_have_attribute("aria-selected", "true")
        case_api = f"{base}/case/{identifier}/api/cases/{identifier}"
        with (
            pytest.raises(PlaywrightTimeoutError),
            page.expect_request(lambda request: request.url.startswith(case_api), timeout=1000),
        ):
            page.keyboard.press("Alt+ArrowLeft")
    else:
        command(page, "refresh-cases")
        expect(page).to_have_url(base + "/")
        expect(page.get_by_role("heading", name="Case library")).to_be_visible()
        expect(page.get_by_role("link", name="Container case", exact=True)).to_have_count(0)
    assert not page.failed, page.failed


def _assert_driver_erasure_request(base, live, identifier, requested):
    ((owner, body),) = live.erasure_calls
    assert owner == identifier
    assert body["confirmation"] == "Container case"
    assert body["operator"] == "A. Analyst"
    assert body["method"] == "dod3"
    endpoint = f"{base}/case/{identifier}/api/cases/{identifier}/destruction/jobs"
    assert requested.count(("POST", endpoint)) == 1
    assert any(method == "GET" and path.startswith(endpoint + "/") for method, path in requested)


@pytest.mark.parametrize("folder_removed", [True, False], ids=["outer-residue", "case-retained"])
def test_partial_erasure_reports_preserved_residue_and_truthful_navigation(
    page, driver, folder_removed
):
    """Unclaimed residual files remain; never navigate a removed case's prefix."""
    base, live, identifier, _tmp = driver
    receipt = live.stub_erasure(identifier, partial=True, folder_removed=folder_removed)
    source = live.volumes.folder(identifier) / "evidence" / "access.log"
    before = source.read_bytes()
    requested = []
    page.on("request", lambda request: requested.append((request.method, request.url)))
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Container case")) td >> nth=0')
    page.wait_for_selector("#casecombo-label:has-text('Container case')", timeout=20000)
    page.evaluate("document.querySelector('.menu [data-act=\"destroy-case\"]').click()")
    page.wait_for_selector("#destroy-modal.show")
    page.fill("#destroy-operator", "A. Analyst")
    page.fill("#destroy-confirm", "Container case")
    page.click('#destroy-modal [data-act="destroy-run"]')
    expect(page.locator("#status")).to_contain_text("Erasure incomplete", timeout=60000)
    expect(page.locator("#status")).to_contain_text(receipt["certificate"])
    assert "Case erased" not in page.locator("#status").inner_text()
    assert source.read_bytes() == before
    assert live.volumes.has(identifier) is not folder_removed
    _assert_driver_erasure_request(base, live, identifier, requested)
    expect(page.locator(f'#cases-body tr[data-case="{identifier}"]')).to_have_count(
        0 if folder_removed else 1
    )
    assert not page.failed, page.failed
    expect(page.locator("#status")).to_contain_text(receipt["volume_error"])
    expect(page.locator("#status")).to_contain_text(receipt["residue"][0])
    command(page, "refresh-cases")
    if folder_removed:
        expect(page).to_have_url(base + "/")
        expect(page.get_by_role("link", name="Container case", exact=True)).to_have_count(0)
    else:
        expect(page).to_have_url(f"{base}/case/{identifier}/")
        expect(page.locator(f'#cases-body tr[data-case="{identifier}"]')).to_have_count(1)
    assert not page.failed, page.failed


def test_driver_library_discloses_erasure_controls_on_demand_at_compact_width(page, driver):
    base, _live, identifier, _tmp = driver
    page.set_viewport_size({"width": 390, "height": 660})
    page.goto(base)
    expect(page.get_by_role("heading", name="Case library")).to_be_visible()
    expect(page.get_by_role("link", name="Container case")).to_have_attribute(
        "href", f"/case/{identifier}/"
    )
    field = page.get_by_label("Confirm case name")
    expect(field).to_be_hidden()
    disclosure = page.locator("summary")
    disclosure.focus()
    page.keyboard.press("Enter")
    expect(field).to_be_visible()
    page.keyboard.press("Tab")
    expect(field).to_be_focused()
    assert page.get_by_label("Erasure method").bounding_box()["width"] >= 220
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator(".caseswrap").evaluate("el => el.scrollWidth <= el.clientWidth")


def test_new_case_from_the_workspace_opens_in_its_own_driver_volume(page, driver):
    base, live, original, _tmp = driver
    expect(page.locator("#casecombo-label")).to_have_text("Container case")

    page.locator('.menubar [data-menu="case"]').click()
    page.locator('.menu.show [data-act="new-case"]').click()
    expect(page.locator("#case-modal")).to_be_visible()
    page.locator("#case-name").fill("Draft from case workspace")
    page.locator("#case-description").fill("A separate forensic draft")
    page.locator("#case-environment").select_option("linux")
    page.locator("#case-confirm").click()
    expect(page.locator("#casecombo-label")).to_have_text("Draft from case workspace")

    catalogue = httpx.get(f"{base}/api/cases").json()["cases"]
    assert {item["name"] for item in catalogue} == {"Container case", "Draft from case workspace"}
    draft = next(item["id"] for item in catalogue if item["name"] == "Draft from case workspace")
    assert draft != original
    assert live.volumes.has(draft)
    expect(page).to_have_url(f"{base}/case/{draft}/")
    assert page.request.get(f"{base}/case/{draft}/api/cases/{draft}").json()["description"] == (
        "A separate forensic draft"
    )
    for case_id in (original, draft):
        scoped = httpx.get(f"{base}/case/{case_id}/api/cases").json()["cases"]
        assert [item["id"] for item in scoped] == [case_id]


def test_the_driver_explains_where_to_import_a_portable_case(page):
    page.get_by_role("tab", name="Cases").click()
    page.locator('.case-library-actions [data-act="import-portable"]').click()
    expect(page.locator("#status")).to_contain_text("standalone Host")


def test_slow_initial_case_load_keeps_the_tab_chosen_after_the_invitation(page, driver):
    base, _live, identifier, _tmp = driver
    fresh = page.context.browser.new_page()
    detail_url = f"{base}/case/{identifier}/api/cases/{identifier}?include_headers=false"
    held = []
    fresh.route(detail_url, lambda route: held.append(route))
    fresh.goto(f"{base}/case/{identifier}/")
    with fresh.expect_request(detail_url):
        dismiss_feedback(fresh)
    fresh.get_by_role("tab", name="Cases", exact=True).click()
    expect(fresh.locator("#tab-cases")).to_have_attribute("aria-selected", "true")
    assert len(held) == 1
    with fresh.expect_response(detail_url):
        held[0].continue_()
    expect(fresh.locator("#casecombo-label")).to_have_text("Container case")
    expect(fresh.locator("#tab-cases")).to_have_attribute("aria-selected", "true")


@pytest.mark.parametrize(
    ("endpoint", "body"),
    [
        ("", {"json": {"name": "Unexpected local case"}}),
        ("/import-package", {"files": {"file": ("sample.fireblade", b"fixture")}}),
        ("/{identifier}/archive", {"json": {}}),
        ("/{identifier}/restore", {"json": {}}),
    ],
)
def test_driver_rejects_case_lifecycle_requests_that_belong_in_a_library(driver, endpoint, body):
    base, live, identifier, _tmp = driver
    path = f"/api/cases{endpoint.format(identifier=identifier)}"
    response = httpx.post(f"{base}/case/{identifier}{path}", **body)
    assert response.status_code == 409, response.text
    assert [item["id"] for item in live.cases()["cases"]] == [identifier]


def test_feature_help_in_the_library_and_under_its_case_prefix(page, driver):
    base, _, identifier, _ = driver
    page.goto(base)
    query = page.get_by_role("searchbox", name="Search all features")
    query.fill("empreinte")
    query.press("Enter")
    dialog = page.get_by_role("dialog", name="Feature directory")
    expect(dialog.get_by_role("heading", name="Provenance and SHA-256", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(query).to_be_focused()
    page.goto(f"{base}/case/{identifier}/")
    page.get_by_role("button", name="Help", exact=True).click()
    page.get_by_role("searchbox", name="Search all features").fill("signet")
    with page.expect_response(f"{base}/case/{identifier}/api/features") as response:
        page.get_by_role("searchbox", name="Search all features").press("Enter")
    assert response.value.ok
    expect(dialog.get_by_role("heading", name="Case bookmarks", exact=True)).to_be_visible()


def test_library_form_creates_a_case_in_its_display_zone(page, driver):
    base, live, _, _ = driver
    page.goto(base)
    page.get_by_role("textbox", name="New case name").fill("Paris response")
    page.get_by_label("Display time zone").fill("Europe/Paris")
    with page.expect_response(lambda response: response.url == f"{base}/new") as created:
        page.get_by_role("button", name="Create case").click()
    assert created.value.status == 303
    link = page.get_by_role("link", name="Paris response")
    expect(link).to_be_visible()
    case = next(item for item in live.cases()["cases"] if item["name"] == "Paris response")
    assert case["display_timezone"] == "Europe/Paris"
    expect(link).to_have_attribute("href", f"/case/{case['id']}/")


def test_feedback_submission_uses_the_driver_case_prefix(page, driver):
    base, _live, identifier, _tmp = driver
    target = f"{base}/case/{identifier}/api/feedback"
    sent = []

    def receive(route):
        sent.append((route.request.url, route.request.post_data_json))
        route.fulfill(status=201, json={"id": "b" * 32, "received": True})

    page.route(target, receive)
    page.locator("#feedback-button").click()
    page.get_by_label("Your message", exact=True).fill("A Driver feedback message")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator("#feedback-result")).to_contain_text("was received")
    assert len(sent) == 1 and sent[0][0] == target
    assert sent[0][1]["message"] == "A Driver feedback message"
    assert set(sent[0][1]) == {"kind", "message", "contact", "submission_id"}
    assert not page.failed
