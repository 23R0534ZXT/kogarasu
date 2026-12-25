"""A copied library item must remain editable and saveable after its write."""

import os

import pytest
from _browser import browser_page, requires_posix_host_store
from conftest import make_case
from playwright.sync_api import expect

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.memory_artifacts import MemoryArtifacts

pytestmark = pytest.mark.skipif(
    bool(os.environ.get("FIREBLADE_TEST_IMAGE")), reason="substitutes the in-process YARA compiler"
)


@requires_posix_host_store
@pytest.mark.parametrize("kind", ["rules", "sets"])
def test_copied_yara_item_can_be_edited_and_saved_without_reselecting(server, monkeypatch, kind):
    monkeypatch.setattr("fireblade.web.memory_jobs.MemoryRuns._need_worker", lambda self: None)
    monkeypatch.setattr(
        "fireblade.web.memory_artifacts.worker_yara_compiler", lambda command: lambda text: None
    )
    name = "YARA copy then edit " + kind
    identifier = make_case(server, name, "Code,Message\n001,Original evidence\n")
    store = MemoryArtifacts(InvestigationLibrary(server[1]).folder(identifier))
    original_text = "rule OriginalRule { condition: true }"
    rule = store.save_rules("Original rule", original_text)
    item = rule if kind == "rules" else store.save_rule_set("Original set", [rule["id"]])
    with browser_page(server[0], name) as page:
        page.click("#tab-memory")
        page.locator("#memory-image-menu > summary").click()
        page.click("#memory-yara-library-open")
        page.select_option("#memory-yara-kind", kind)
        page.select_option("#memory-yara-item", item["id"])
        expect(page.locator("#memory-yara-save")).to_be_enabled()
        page.click("#memory-yara-copy")
        page.get_by_label("New name", exact=True).fill("Copied item")
        page.locator("#ask-modal").get_by_role("button", name="OK", exact=True).click()
        expect(page.locator("#memory-yara-library-status")).to_have_text("Copy saved.")
        copied_id = page.locator("#memory-yara-item").input_value()
        assert copied_id and copied_id != item["id"]
        expect(page.locator("#memory-yara-save")).to_be_enabled(timeout=1500)
        page.locator("#memory-yara-name").fill("Edited copy")
        updated_text = "rule EditedRule { condition: false }"
        if kind == "rules":
            page.locator("#memory-yara-source").fill(updated_text)
        endpoint = f"{server[0]}/api/cases/{identifier}/memory/yara-{kind}"
        with page.expect_response(
            lambda response: response.url == endpoint and response.request.method == "POST"
        ) as received:
            page.click("#memory-yara-save")
        saved = received.value.json()
        assert received.value.status == 200
        assert saved["id"] == copied_id and saved["name"] == "Edited copy"
        assert store.export_rules(rule["id"]) == original_text
        if kind == "rules":
            assert store.export_rules(copied_id) == updated_text


@requires_posix_host_store
def test_imported_github_set_can_be_reviewed_and_saved_immediately(server, monkeypatch):
    monkeypatch.setattr("fireblade.web.memory_jobs.MemoryRuns._need_worker", lambda self: None)
    monkeypatch.setattr(
        "fireblade.web.memory_artifacts.worker_yara_compiler", lambda command: lambda text: None
    )
    expected = "rule ImportedRule { condition: true }"
    monkeypatch.setattr(
        "fireblade.web.memory_artifacts._read_github", lambda client, url, limit: expected.encode()
    )
    name = "YARA imported rule review"
    identifier = make_case(server, name, "Code,Message\n001,Original evidence\n")
    store = MemoryArtifacts(InvestigationLibrary(server[1]).folder(identifier))
    with browser_page(server[0], name) as page:
        page.click("#tab-memory")
        page.locator("#memory-image-menu > summary").click()
        page.click("#memory-yara-library-open")
        page.click("#memory-yara-github")
        page.get_by_label("Public GitHub URL", exact=True).fill(
            "https://github.com/example/training-rules/blob/main/training.yar"
        )
        page.locator("#ask-modal").get_by_role("button", name="OK", exact=True).click()
        expect(page.locator("#memory-yara-library-status")).to_contain_text("1 rule imported")
        expect(page.locator("#memory-yara-save")).to_be_enabled(timeout=1500)
        imported_set = page.locator("#memory-yara-item").input_value()
        assert page.locator("#memory-yara-kind").input_value() == "sets"
        [imported_rule] = store.list_rules()
        page.locator("#memory-yara-name").fill("Reviewed imported rule")
        endpoint = f"{server[0]}/api/cases/{identifier}/memory/yara-sets"
        with page.expect_response(
            lambda response: response.url == endpoint and response.request.method == "POST"
        ) as received:
            page.click("#memory-yara-save")
        assert received.value.status == 200
        assert received.value.json()["id"] == imported_set
        assert received.value.json()["name"] == "Reviewed imported rule"
        assert store.export_rules(imported_rule["id"]) == expected
