"""Create and use a local detection rule from the catalogue."""

import os

import pytest
from _audit import command

from fireblade.web.service import Library


@pytest.mark.skipif(
    bool(os.environ.get("FIREBLADE_TEST_IMAGE")), reason="substitutes in-process rule directories"
)
def test_new_rule_can_be_reviewed_disabled_reopened_and_removed(page, tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    monkeypatch.setattr(Library, "_hayabusa_rules_dir", lambda self: folder)
    monkeypatch.setattr(Library, "_rules_base", lambda self: tmp_path / "local")
    page.evaluate(
        "Object.defineProperty(crypto, 'randomUUID', {value: undefined, configurable: true})"
    )
    command(page, "detrules-open")
    page.get_by_role("button", name="New rule").click()
    import uuid

    import yaml

    template = yaml.safe_load(page.get_by_label("Detection rule source").input_value())
    assert template["author"] and template["date"]
    assert uuid.UUID(template["id"]).version == 4
    page.get_by_label("Rule file name").fill("training.yml")
    page.locator("#detrules-save").click()
    page.wait_for_function(
        "document.getElementById('detrules-note').textContent.includes('created')"
    )
    assert "Local service installation" in page.locator("#detrules-rows").inner_text()
    page.locator("#detrules-toggle").click()
    page.wait_for_function("document.getElementById('detrules-toggle').textContent === 'Enable'")
    page.keyboard.press("Escape")
    command(page, "detrules-open")
    page.locator('tr[data-rule="training.yml"]').click()
    page.wait_for_function(
        "document.getElementById('detrules-name').textContent === 'training.yml'"
    )
    assert "condition: selection" in page.get_by_label("Detection rule source").input_value()
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Delete custom rule").click()
    page.wait_for_function(
        "document.getElementById('detrules-note').textContent === 'Custom rule deleted.'"
    )
    assert not (tmp_path / "local" / "overrides" / "training.yml").exists()
