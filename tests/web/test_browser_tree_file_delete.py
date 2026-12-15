"""Delete the right-clicked imported copy, with cancellation and shared-grid coverage."""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import httpx
import pytest
from _browser import browser_page
from playwright.sync_api import expect


@pytest.mark.parametrize("layout", ["files", "artifacts"])
def test_tree_delete_confirms_the_clicked_file_and_preserves_siblings(server, layout):
    base = server[0]
    name = f"Tree deletion {layout}"
    case = httpx.post(base + "/api/cases", json={"name": name}).json()["id"]
    archive = BytesIO()
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("chosen.csv", "Name,Value\nChosen,001\n")
        bundle.writestr("sibling.csv", "Name,Value\nSibling,002\n")
    reply = httpx.post(
        f"{base}/api/cases/{case}/upload?organization={layout}",
        files={"file": ("files.zip", archive.getvalue())},
        timeout=30,
    )
    reply.raise_for_status()
    inventory = httpx.get(f"{base}/api/cases/{case}/collection-files").json()["files"]
    chosen = next(item for item in inventory if item["path"].endswith("chosen.csv"))
    sibling = next(item for item in inventory if item["path"].endswith("sibling.csv"))
    sibling_bytes = Path(sibling["path"]).read_bytes()
    with browser_page(base, name) as page:
        page.fill("#tree-search", "sibling.csv")
        page.locator("#tree [data-tree-match], #tree [data-analysis]").filter(
            has_text="sibling.csv"
        ).first.click()
        expect(page.locator("#body")).to_contain_text("Sibling")
        active = page.evaluate("currentAnalysis().recorded_path")
        page.fill("#tree-search", "chosen.csv")
        target = (
            page.locator("#tree [data-tree-match], #tree [data-analysis]")
            .filter(has_text="chosen.csv")
            .first
        )
        expect(target).to_be_visible()
        target.click(button="right")
        remove = page.locator("#tree-menu").get_by_role(
            "button", name="Delete imported file…", exact=True
        )
        expect(remove).to_be_visible()
        dialogs = []

        def cancel(dialog):
            dialogs.append(dialog.message)
            dialog.dismiss()

        page.on("dialog", cancel)
        remove.click()
        assert "chosen.csv" in dialogs[-1]
        assert Path(chosen["path"]).exists()
        page.remove_listener("dialog", cancel)
        page.on("dialog", lambda dialog: dialog.accept())
        target.click(button="right")
        with page.expect_response(
            lambda response: response.url.endswith("/collection-files/remove")
        ) as deleted:
            remove.click()
        assert deleted.value.ok
        expect(page.locator("#status")).to_contain_text("Deleted: chosen.csv")
        assert not Path(chosen["path"]).exists()
        assert Path(sibling["path"]).read_bytes() == sibling_bytes
        assert page.evaluate("currentAnalysis().recorded_path") == active
        summary = httpx.get(f"{base}/api/cases/{case}").json()
        assert len(summary["analyses"]) == 1
        if layout == "files":
            assert summary["analyses"][0]["label"] == "sibling.csv"
        else:
            assert any(item.get("deleted") for item in summary["analyses"][0]["tree_source_files"])
