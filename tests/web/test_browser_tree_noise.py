"""Keep generic configuration shapes out of the main forensic navigation."""

import json
from pathlib import Path

from _audit import pick_import_source
from playwright.sync_api import expect


def test_wide_configuration_documents_are_named_and_collapsed_behind_the_artifacts(
    empty_page, server
):
    page = empty_page
    folder = server[2] / "configuration-heavy-collection"
    folder.mkdir()
    (folder / "events.csv").write_text(
        "Time,Host\n2026-11-01T12:00:00Z,PC01\n2026-11-02T12:00:00Z,PC02\n"
    )
    for prefix in ["alpha", "beta"]:
        (folder / f"config-{prefix}.json").write_text(
            json.dumps({f"{prefix}_setting_{i}": i for i in range(1600)})
        )
    page.select_option("#import-layout", "artifacts")
    pick_import_source(page, "import-file")
    page.fill("#preview-server", str(folder))
    page.click('[data-act="preview-path"]')
    page.wait_for_selector("#preview-body .preview-card")
    page.click("#preview-import")
    # Wide supporting JSON schemas now share a sparse grid rather than
    # fragmenting the requested artifact-family layout by schema.
    page.wait_for_function(
        "state.openCase.analyses.length === 2 && rowsRequest === null", timeout=60000
    )
    children = page.locator("#tree .node.child")
    expect(children).to_have_count(1)
    expect(children.first).to_have_text("Exports CSV")
    assert page.evaluate("currentAnalysis().family") == "Exports CSV"
    support = page.locator("#tree .node.grp", has_text="Supporting files (1)")
    assert support.get_attribute("aria-expanded") == "false"
    assert page.locator("#tree .node.grp", has_text="Exports CSV").count() == 0
    support.click()
    expect(children).to_have_count(2)
    assert not any("setting_" in name for name in children.all_inner_texts())
    merged = page.evaluate(
        "state.openCase.analyses.find(item => item.family === 'Supporting files')"
    )
    assert merged["source_info"]["rows"] == 2
    assert {Path(file["path"]) for file in merged["tree_source_files"]} == {
        folder / "config-alpha.json",
        folder / "config-beta.json",
    }
    support.click()
    for prefix in ("alpha", "beta"):
        page.fill("#tree-search", f"config-{prefix}.json")
        expect(children).to_have_count(1)
        expect(children.first).to_contain_text(f"config-{prefix}.json")
        children.first.click()
        page.wait_for_function(
            "filename => state.total === 1 && rowsRequest === null "
            "&& state.filters.some(filter => String(filter.value).includes(filename))",
            arg=f"config-{prefix}.json",
        )
        # The original member is still selectable and its far-offscreen field
        # has the exact source value, not the other file's sparse placeholder.
        column = f"{prefix}_setting_1599"
        page.evaluate("openColumnManager()")
        page.fill("#column-search", column)
        page.click("#columns-list [data-jump-column]")
        page.wait_for_function(
            "name => rowsRequest === null && String(state.rows[0]?.[state.columns.indexOf(name)]) === '1599'",
            arg=column,
        )
    page.fill("#tree-search", "")
    expect(children).to_have_count(1)  # searching did not change the analyst's collapsed state
    page.click("#tree-expand")
    expect(children).to_have_count(2)
    page.select_option("#tree-mode", "flat")
    expect(children).to_have_count(2)
    assert page.locator("#tree .node.grp").count() == 1
    page.select_option("#tree-mode", "families")
    expect(children).to_have_count(2)
