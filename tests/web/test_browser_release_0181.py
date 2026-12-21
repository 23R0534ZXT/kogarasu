"""Independent regressions found while qualifying the 0.18.1 Host GUI."""

import base64
import json
from contextlib import contextmanager

import httpx
import pytest
from _browser import browser_page, requires_posix_host_store
from conftest import make_case
from playwright.sync_api import expect

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.memory_artifacts import MemoryArtifacts


@pytest.fixture
def yara_save_backend(monkeypatch):
    # Exercise the real HTTP/storage save contract without invoking a memory worker.
    monkeypatch.setattr("fireblade.web.memory_jobs.MemoryRuns._need_worker", lambda self: None)
    monkeypatch.setattr(
        "fireblade.web.memory_artifacts.worker_yara_compiler", lambda command: lambda text: None
    )


@contextmanager
def pending_yara_source(server, name):
    identifier = make_case(server, name, "Host,Message\nLAB,Training evidence\n")
    store = MemoryArtifacts(InvestigationLibrary(server[1]).folder(identifier))
    original = "rule StoredRule { condition: true }"
    rule = store.save_rules("Stored rule", original)
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"
    pending = []

    with browser_page(server[0], name) as page:

        def hold_source(route):
            pending.append(route)
            page.evaluate("window.heldRuleRequests = (window.heldRuleRequests || 0) + 1")

        page.route(f"{endpoint}/yara-rules/{rule['id']}/download", hold_source)
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="YARA library…", exact=True).click()
        page.locator("#memory-yara-item").select_option(rule["id"])
        page.wait_for_function("window.heldRuleRequests === 1")
        try:
            yield page, pending, store, rule
        finally:
            for route in pending:
                route.abort()


@requires_posix_host_store
def test_yara_rule_download_preserves_edits_entered_while_loading(server):
    edited = "rule AnalystEdit { condition: false }"
    with pending_yara_source(server, "Review YARA pending source edits") as (page, pending, _, _):
        page.locator("#memory-yara-source").fill(edited)
        route = pending.pop()
        response = route.fetch()
        with page.expect_response(response.url) as received:
            route.fulfill(response=response)
        received.value.finished()
        page.evaluate(
            "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
        )
        expect(page.locator("#memory-yara-source")).to_have_value(edited, timeout=1000)


@requires_posix_host_store
def test_yara_rule_cannot_save_before_its_source_has_loaded(server):
    with pending_yara_source(server, "Review YARA pending save") as (page, pending, store, rule):
        writes = []
        page.on(
            "request",
            lambda request: writes.append(request)
            if request.method == "POST" and request.url.endswith("/memory/yara-rules")
            else None,
        )
        page.locator("#memory-yara-source").fill("rule AnalystEdit { condition: false }")
        # A form submission must also be refused if a caller bypasses the disabled button.
        page.locator("#memory-yara-library-form").evaluate(
            "form => form.dispatchEvent(new Event('submit', {bubbles:true, cancelable:true}))"
        )
        expect(page.locator("#memory-yara-save")).to_be_disabled()
        route = pending.pop()
        response = route.fetch()
        route.fulfill(response=response)
        expect(page.locator("#memory-yara-save")).to_be_enabled()
        assert not writes
        assert store.export_rules(rule["id"]) == "rule StoredRule { condition: true }"


@requires_posix_host_store
def test_yara_rule_failed_download_preserves_text_and_does_not_allow_save(server):
    edited = "rule AnalystEdit { condition: false }"
    with pending_yara_source(server, "Review YARA interrupted source") as (
        page,
        pending,
        store,
        rule,
    ):
        page.locator("#memory-yara-source").fill(edited)
        route = pending.pop()
        route.fulfill(status=503, json={"detail": "Rule download interrupted"})
        expect(page.locator("#memory-yara-library-status")).to_contain_text(
            "Rule download interrupted"
        )
        expect(page.locator("#memory-yara-source")).to_have_value(edited)
        expect(page.locator("#memory-yara-save")).to_be_disabled()
        assert store.export_rules(rule["id"]) == "rule StoredRule { condition: true }"


@requires_posix_host_store
def test_yara_late_failed_selection_does_not_affect_a_reselected_rule(server):
    edited = "rule AnalystEdit { condition: false }"
    with pending_yara_source(server, "Review YARA reselected rule") as (page, pending, _, rule):
        page.select_option("#memory-yara-item", "")
        page.select_option("#memory-yara-item", rule["id"])
        page.wait_for_function("window.heldRuleRequests === 2")
        old_route = pending.pop(0)
        new_route = pending.pop()
        response = new_route.fetch()
        new_route.fulfill(response=response)
        expect(page.locator("#memory-yara-source")).to_have_value(
            "rule StoredRule { condition: true }"
        )
        page.locator("#memory-yara-source").fill(edited)
        with page.expect_response(response.url) as received:
            old_route.fulfill(status=503, json={"detail": "Obsolete rule download failed"})
        received.value.finished()
        page.evaluate(
            "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
        )
        expect(page.locator("#memory-yara-library-status")).not_to_contain_text(
            "Obsolete rule download failed"
        )
        expect(page.locator("#memory-yara-source")).to_have_value(edited)
        expect(page.locator("#memory-yara-save")).to_be_enabled()


@requires_posix_host_store
@pytest.mark.parametrize("outcome", ["success", "error"])
def test_yara_delayed_save_does_not_discard_further_edits(server, yara_save_backend, outcome):
    first = "rule FirstEdit { condition: false }"
    further = "rule FurtherEdit { condition: true }"
    with pending_yara_source(server, f"Review YARA slow save {outcome}") as (
        page,
        pending,
        store,
        rule,
    ):
        source_route = pending.pop()
        source_response = source_route.fetch()
        source_route.fulfill(response=source_response)
        expect(page.locator("#memory-yara-source")).to_have_value(
            "rule StoredRule { condition: true }"
        )
        page.unroute(source_response.url)
        saves = []

        def hold_save(route):
            if route.request.method != "POST":
                route.continue_()
                return
            response = route.fetch() if outcome == "success" else None
            saves.append((route, response))
            page.evaluate("window.ruleSaveHeld = true")

        page.route(source_response.url.rsplit("/", 2)[0], hold_save)
        source = page.locator("#memory-yara-source")
        name = page.locator("#memory-yara-name")
        source.fill(first)
        name.fill("First name")
        page.click("#memory-yara-save")
        page.wait_for_function("window.ruleSaveHeld")
        # If editing is permitted while a write is pending, those edits must survive it.
        expected_source = further if source.is_enabled() else first
        expected_name = "Further name" if name.is_enabled() else "First name"
        if source.is_enabled():
            source.fill(further)
        if name.is_enabled():
            name.fill("Further name")
        route, response = saves.pop()
        if outcome == "success":
            route.fulfill(response=response)
        else:
            route.fulfill(status=503, json={"detail": "Rule save interrupted"})
            expect(page.locator("#memory-yara-library-status")).to_contain_text(
                "Rule save interrupted"
            )
        expect(page.locator("#memory-yara-save")).to_be_enabled()
        expect(source).to_be_enabled()
        expect(name).to_be_enabled()
        expect(source).to_have_value(expected_source)
        expect(name).to_have_value(expected_name)
        assert store.export_rules(rule["id"]) == (
            first if outcome == "success" else "rule StoredRule { condition: true }"
        )


@requires_posix_host_store
def test_yara_delayed_save_error_cannot_change_another_case_editor(server, yara_save_backend):
    other_name = "Review YARA save destination case"
    other = make_case(server, other_name, "Host,Message\nOTHER,Separate evidence\n")
    with pending_yara_source(server, "Review YARA old save case") as (page, pending, _, _):
        source_route = pending.pop()
        source_response = source_route.fetch()
        source_route.fulfill(response=source_response)
        expect(page.locator("#memory-yara-source")).to_have_value(
            "rule StoredRule { condition: true }"
        )
        saves = []

        def hold_save(route):
            if route.request.method != "POST":
                route.continue_()
                return
            saves.append(route)
            page.evaluate("window.ruleSaveHeld = true")

        page.route(source_response.url.rsplit("/", 2)[0], hold_save)
        page.locator("#memory-yara-source").fill("rule OldCaseEdit { condition: true }")
        page.click("#memory-yara-save")
        page.wait_for_function("window.ruleSaveHeld")
        page.locator('#memory-yara-library-modal [data-act="settings-close"]').click()
        page.click("#tab-cases")
        page.get_by_role("cell", name=other_name, exact=True).dblclick()
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="YARA library…", exact=True).click()
        page.locator("#memory-yara-name").fill("Other case draft")
        page.locator("#memory-yara-source").fill("rule OtherCase { condition: false }")
        with page.expect_response(source_response.url.rsplit("/", 2)[0]) as received:
            saves.pop().fulfill(status=503, json={"detail": "Previous case save failed"})
        received.value.finished()
        page.evaluate(
            "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
        )
        expect(page.locator("#memory-yara-name")).to_have_value("Other case draft")
        expect(page.locator("#memory-yara-source")).to_have_value(
            "rule OtherCase { condition: false }"
        )
        expect(page.locator("#memory-yara-source")).to_be_enabled()
        expect(page.locator("#memory-yara-save")).to_be_enabled()
        expect(page.locator("#memory-yara-library-status")).not_to_contain_text(
            "Previous case save failed"
        )
        assert page.evaluate("state.openCase.id") == other
        assert MemoryArtifacts(InvestigationLibrary(server[1]).folder(other)).list_rules() == []


@pytest.mark.parametrize("workspace", ["search", "timeline"])
@pytest.mark.parametrize("saving", ["session", "case"])
def test_save_from_a_result_grid_keeps_a_persistent_analysis(server, workspace, saving):
    name = f"Review {saving} save from {workspace} result grid"
    identifier = make_case(
        server,
        name,
        "Date,Host,Message\n"
        "2026-04-04T08:00:00Z,LAB,Needle\n"
        "2026-04-05T08:00:00Z,LAB,Other evidence\n",
    )
    case = f"{server[0]}/api/cases/{identifier}"
    session = case + "/session"
    saved = httpx.post(session, json={}).raise_for_status().json()
    original = json.loads(base64.b64decode(saved["content"]))
    original["documents"][0]["view"]["search"] = "Needle"
    original["documents"][0]["web_display"] = {
        "hidden": [2],
        "widths": {"1": 211},
        "pinned": [1],
    }
    httpx.post(
        session + "/open",
        json={
            "content": base64.b64encode(json.dumps(original).encode()).decode(),
        },
    ).raise_for_status()
    baseline = json.loads(base64.b64decode(httpx.post(session, json={}).json()["content"]))
    with browser_page(server[0], name) as page:
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        expect(page.get_by_role("button", name="Sort by Host", exact=True)).to_have_count(0)
        assert page.evaluate("state.search") == "Needle"
        if workspace == "search":
            page.select_option("#search-scope", "case")
            page.fill("#search", "Needle")
            page.click("#search-submit")
            expect(page.locator("#global-summary")).to_contain_text("1 hit(s)")
            page.locator("#search-modal [data-act='settings-close']").click()
            page.select_option("#search-result-source", "")
        else:
            page.click("#tab-timeline")
            page.click("#timeline-native-toggle")
        page.wait_for_function("state.analysis >= 2 ** 31 && rowsRequest === null && state.payload")
        page.locator("#head input[data-filter]").first.fill("Scratch filter without a match")
        page.wait_for_function(
            "state.total === 0 && rowsRequest === null && state.filters.length === 1"
        )
        page.locator("#head .column-sort").first.click(button="right")
        page.locator('#row-menu [data-act="hide-column"]').click()
        assert page.evaluate("state.hidden.has(1)")
        menu = "exporter" if saving == "session" else "case"
        endpoint = "session" if saving == "session" else "save"
        page.click(f'[data-menu="{menu}"]')
        with page.expect_response(f"{server[0]}/api/cases/{identifier}/{endpoint}") as response:
            page.locator(f'[data-for="{menu}"] [data-act="{saving}-save"]').click()
        assert response.value.status == 200, response.value.text()
        if saving == "session":
            exported = json.loads(base64.b64decode(response.value.json()["content"]))
            assert exported["active"] == 0
            assert len(exported["documents"]) == 1
            assert exported["documents"][0]["view"] == baseline["documents"][0]["view"]
            # Host reapplication tokens are renewed when a session is opened;
            # a native export retains the functional display, not those tokens.
            original_display = {
                key: value
                for key, value in baseline["documents"][0]["web_display"].items()
                if key not in {"restore_id", "session_view"}
            }
            assert exported["documents"][0]["web_display"] == original_display
        persisted = json.loads(base64.b64decode(httpx.post(session, json={}).json()["content"]))
        assert persisted["active"] == 0
        assert len(persisted["documents"]) == 1
        assert persisted["documents"][0]["path"] == baseline["documents"][0]["path"]
        assert persisted["documents"][0]["view"] == baseline["documents"][0]["view"]
        assert persisted["documents"][0]["web_display"] == baseline["documents"][0]["web_display"]
        page.click("#tab-analyses")
        page.wait_for_function(
            "state.analysis === 0 && rowsRequest === null && state.columnContext === gridSourceKey()"
        )
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        expect(page.locator("#body")).to_contain_text("Needle")
        expect(page.locator("#body")).not_to_contain_text("Other evidence")
        assert page.evaluate("state.search") == "Needle"
        assert page.evaluate("state.filters") == []
        assert page.evaluate("[...state.hidden]") == [2]
        assert page.evaluate("currentAnalysis().recorded_path") == baseline["documents"][0]["path"]
