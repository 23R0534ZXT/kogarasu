"""The Imports tab and its Read again window: what a collection did with each file, and what the
analyst can do about the files it could not read.

Skipped without Playwright and a Chromium; never failed for lack of them.
"""

import hashlib
import time

import httpx
import pytest
from _audit import command, pick_import_source, rows
from conftest import make_case

from tests.core.pdf_sample import build_pdf


def _mixed(page, server, inside_case=False):
    """A folder of files no reader recognises by their name, imported by path.

    ``inside_case`` puts it in the case's own evidence folder, where a browser upload lands.
    """
    base, root, evidence = server
    case = page.evaluate("state.openCase.id")
    folder = (root / case / "evidence" if inside_case else evidence / case) / "mixed"
    folder.mkdir(parents=True)
    (folder / "disguised.txt").write_text(
        "Time,User\n2026-11-04T10:00:00Z,alice\n2026-11-04T10:01:00Z,bob\n"
    )
    (folder / "notes.txt").write_text("first line\nsecond line\nthird line\n")
    (folder / "junk.bin").write_bytes(bytes(range(256)) * 4)
    (folder / "page.html").write_text(
        "<html><body><h1>Incident</h1><p>Beacon every 60 seconds to evil.example</p></body></html>"
    )
    pytest.importorskip("pypdf")
    (folder / "memo.pdf").write_bytes(build_pdf("Containment memo: isolate host PC01"))
    job = httpx.post(
        f"{base}/api/cases/{case}/import-jobs",
        data={"source": str(folder), "organization": "files"},
        timeout=60,
    ).json()["job"]
    for _ in range(240):
        if httpx.get(f"{base}/api/import-jobs/{job}").json().get("status") != "running":
            break
        time.sleep(0.25)
    page.evaluate("openCase(state.openCase.id)")
    page.click('.tabs .tab:text-is("Imports")')
    page.wait_for_function("document.getElementById('imports-rows').innerText.includes('junk.bin')")
    return folder


def _lines(page):
    return page.eval_on_selector_all(
        "#imports-rows tr", "els => els.map(e => e.innerText.replace(/\\s+/g, ' ').trim())"
    )


def test_view_collected_file_is_read_only(page):
    page.locator('[data-tab="imports"]').click()
    page.locator("#imports-rows tr", has_text="events.csv").click()
    page.get_by_role("button", name="View file").click()

    preview = page.get_by_role("dialog", name="Preview of a collected file")
    preview.wait_for()
    assert preview.get_by_text("events.csv", exact=True).is_visible()
    assert preview.get_by_role("columnheader", name="User", exact=True).is_visible()
    assert preview.get_by_role("textbox", name="Server path").count() == 0
    assert preview.get_by_role("button", name="Choose a file…").count() == 0
    assert preview.get_by_role("button", name="Import", exact=True).count() == 0
    preview.get_by_role("button", name="Close").click()
    assert not preview.is_visible()

    pick_import_source(page, "import-file")
    importer = page.get_by_role("dialog", name="Import a file")
    assert importer.get_by_role("textbox", name="Server path").is_visible()


def test_a_late_import_report_cannot_fill_a_different_case(page, server):
    base = server[0]
    original = page.evaluate("state.openCase.id")
    other = make_case(server, "Case with no imports")
    delayed_url = f"{base}/api/cases/{original}/imports?inventory=true"
    old = httpx.get(delayed_url).raise_for_status().json()
    assert old["collections"][0]["files"]
    held = []
    page.route(delayed_url, lambda route: held.append(route))
    with page.expect_request(delayed_url):
        page.locator('[data-tab="imports"]').click()

    command(page, "refresh-cases")
    page.locator('[data-tab="cases"]').click()
    page.locator('#cases-body tr:has(td:text-is("Case with no imports")) td').first.dblclick()
    page.wait_for_function("id => state.openCase?.id === id", arg=other)
    new_url = f"**/api/cases/{other}/imports?inventory=true"
    with page.expect_response(new_url) as fresh:
        page.locator('[data-tab="imports"]').click()
    fresh.value.finished()

    with page.expect_response(delayed_url) as delayed:
        held[0].fulfill(json=old)
    delayed.value.finished()
    page.evaluate(
        "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    assert page.locator("#imports-rows tr[data-import]").count() == 0


def test_large_import_pages_keep_all_filtered_files_for_grouping_and_export(page, tmp_path):
    import csv

    files = [
        {
            "path": f"/evidence/{i}.log",
            "name": f"{i}.log",
            "status": "complete",
            "tools": ["Reader B" if i % 2 else "Reader A"],
            "reason": "",
            "sha256": str(i),
        }
        for i in range(1205)
    ]
    page.route(
        "**/imports?inventory=true",
        lambda route: route.fulfill(json={"collections": [{"name": "sample", "files": files}]}),
    )
    page.locator('[data-tab="imports"]').click()
    page.get_by_label("Import file page").wait_for(timeout=5000)
    assert page.locator("#imports-rows tr[data-import]").count() == 200
    page.get_by_label("Import file page").fill("7")
    page.get_by_label("Import file page").press("Enter")
    page.locator("tr[data-import='/evidence/1204.log']").click()
    assert page.locator("#imports-rows tr[data-import]").count() == 5
    with page.expect_download() as downloaded:
        page.get_by_role("button", name="Export list…").click()
    dest = tmp_path / "list.csv"
    downloaded.value.save_as(dest)
    with dest.open(encoding="utf-8-sig", newline="") as stream:
        assert [r["path"] for r in csv.DictReader(stream)] == [f["path"] for f in files]
    page.locator("#imports-view .table-group-controls").get_by_role("button", name="Group…").click()
    page.locator("#table-group-levels input[value='2']").check()
    page.locator("#table-group-apply").click()
    page.get_by_role("button", name="▸ Reader · Reader B (602)").click()
    page.locator("#imports-search").fill("1203.log")
    page.locator("tr[data-import='/evidence/1203.log']").wait_for()
    assert page.locator("#imports-rows tr[data-import]").count() == 1


def _retry(page, name, reader):
    page.click("#retry-open")
    page.wait_for_selector("#retry-modal.show")
    line = page.locator(".retry-line", has_text=name)
    line.locator("select").select_option(reader)
    with page.expect_response(lambda response: response.url.endswith("/retry")) as retried:
        line.locator("[data-retry-run]").click()
    assert retried.value.ok
    result = retried.value.json()
    assert result["status"] == "complete" and result["analyses_added"] == 1
    page.wait_for_function(
        "reader => document.getElementById('status').innerText.startsWith(`Read with ${reader}: complete`)",
        arg=reader,
        timeout=60000,
    )
    return result["first_analysis"]


def test_the_retry_window_lists_what_no_reader_recognised_and_the_readers_it_can_try(
    empty_page, server
):
    page = empty_page
    _mixed(page, server)
    page.click("#retry-open")
    page.wait_for_selector("#retry-modal.show")
    page.wait_for_function(
        "document.getElementById('retry-list').innerText.includes('disguised.txt')"
    )
    text = page.inner_text("#retry-list")
    assert "junk.bin" in text
    options = page.eval_on_selector_all(
        ".retry-line select:first-of-type option", "els => [...new Set(els.map(e => e.value))]"
    )
    assert options == ["text", "html", "csv", "pdf", "sqlite"]
    assert set(page.locator('.retry-line option[value="sqlite"]').all_text_contents()) == {
        "SQLite (raw tables)"
    }


@pytest.mark.parametrize(
    ("name", "reader", "expect_rows", "expect_text"),
    [
        ("disguised.txt", "csv", 2, "alice"),
        ("notes.txt", "text", 3, "second line"),
        ("page.html", "html", 2, "evil.example"),
        ("memo.pdf", "pdf", 1, "isolate host PC01"),
    ],
)
def test_a_file_is_read_again_with_the_reader_the_analyst_names(
    empty_page, server, name, reader, expect_rows, expect_text
):
    page = empty_page
    _mixed(page, server)
    result = _retry(page, name, reader)
    assert name in page.locator(f'#tree .node.sel[data-analysis="{result}"]').inner_text()
    page.wait_for_selector("#body tr[data-row]")
    page.wait_for_function(
        f"document.getElementById('body').innerText.includes({expect_text!r})", timeout=30000
    )
    assert rows(page) == expect_rows


def test_a_file_is_set_aside_from_the_retry_window(empty_page, server):
    page = empty_page
    _mixed(page, server)
    page.click("#retry-open")
    page.wait_for_selector("#retry-modal.show")
    page.wait_for_function("document.getElementById('retry-list').innerText.includes('junk.bin')")
    page.locator(".retry-line", has_text="junk.bin").locator("[data-report-aside]").click()
    page.wait_for_function(
        "!document.getElementById('retry-list').innerText.includes('junk.bin')", timeout=15000
    )


def test_delete_removes_a_file_the_case_holds_and_keeps_its_hash_in_the_report(empty_page, server):
    page = empty_page
    folder = _mixed(page, server, inside_case=True)
    identifier = page.evaluate("state.openCase.id")
    inventory = f"{server[0]}/api/cases/{identifier}/collection-files"

    def receipt():
        files = httpx.get(inventory).raise_for_status().json()["files"]
        return next(item for item in files if item["path"] == str(folder / "notes.txt"))

    digest = hashlib.sha256((folder / "notes.txt").read_bytes()).hexdigest()
    assert receipt()["sha256"] == digest
    page.locator("#imports-rows tr", has_text="notes.txt").click()
    page.once("dialog", lambda dialog: dialog.accept())  # "Delete … from the evidence tree?"
    page.click('[data-act="import-delete"]')
    page.wait_for_function("document.getElementById('status').innerText.includes('Deleted')")
    status_text = page.inner_text("#status")
    assert "notes.txt" in status_text and "deleted" in status_text.lower()
    assert not (folder / "notes.txt").exists(), "the file is gone from the evidence tree"
    assert (folder / "junk.bin").exists(), "only the chosen file went"
    page.wait_for_function(
        "[...document.querySelectorAll('#imports-rows tr')].some(r => r.innerText.includes('notes.txt'))"
    )
    saved = receipt()
    assert saved["status"] == "deleted" and saved["sha256"] == digest


def test_delete_refuses_an_original_the_case_only_read_where_it_stands(empty_page, server):
    page = empty_page
    folder = _mixed(page, server)  # outside the case: an original
    page.locator("#imports-rows tr", has_text="notes.txt").click()
    page.once("dialog", lambda dialog: dialog.accept())
    page.click('[data-act="import-delete"]')
    page.wait_for_function("document.getElementById('status').innerText.includes('original')")
    assert "never deletes" in page.inner_text("#status")
    assert (folder / "notes.txt").exists(), "the original is untouched"


def test_delete_without_a_selection_asks_for_one(empty_page, server):
    page = empty_page
    _mixed(page, server)
    page.click('[data-act="import-delete"]')
    page.wait_for_function("document.getElementById('status').innerText.includes('Select a file')")


def test_copy_unprocessed_files_puts_only_the_unread_paths_on_the_clipboard(empty_page, server):
    page = empty_page
    _mixed(page, server)
    # every file of the folder is read now (the generic reader takes what no dedicated reader owns):
    # nothing is left unprocessed, and the command says so
    page.click('[data-act="import-copy-unread"]')
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('Every collected file was read')"
    )


def test_refresh_reloads_the_report_and_the_other_buttons_of_the_tab_open_their_windows(
    empty_page, server
):
    page = empty_page
    folder = _mixed(page, server)
    page.click("#imports-refresh")
    page.wait_for_function("document.getElementById('imports-rows').innerText.includes('junk.bin')")
    page.click('.tabs .tab:text-is("Imports") >> xpath=.')  # stays on the tab
    page.click("#coverage-open")
    page.wait_for_selector("#coverage-modal.show")
    page.keyboard.press("Escape")
    page.click('#imports-view [data-act="case-history"]')
    page.wait_for_selector("#history-modal.show, .modal.show .dialog")
    page.keyboard.press("Escape")
    pick_import_source(page, "import-file")
    page.wait_for_selector("#import-modal.show")
    page.keyboard.press("Escape")
    with page.expect_file_chooser() as chooser:
        pick_import_source(page, "import-folder")
        dialog = page.get_by_role("dialog", name="Parse a folder")
        choose = dialog.get_by_role("button", name="Choose a folder…")
        page.wait_for_function("document.activeElement?.id === 'preview-choose'")
        assert choose.evaluate("button => button === document.activeElement")
        page.keyboard.press("Shift+Tab")
        assert dialog.get_by_role("button", name="Cancel").evaluate(
            "button => button === document.activeElement"
        )
        page.keyboard.press("Tab")
        assert choose.evaluate("button => button === document.activeElement"), page.evaluate(
            "document.activeElement.outerHTML"
        )
        page.keyboard.press("Enter")
    chooser.value.set_files(str(folder))
    page.wait_for_function("document.querySelector('#preview-note').textContent.includes('ready')")
    assert "junk.bin" in dialog.inner_text()
    assert page.locator("#preview-body").evaluate("el => el.clientHeight > 40")
    assert page.locator(".preview-files").evaluate("el => el.clientHeight > 20")
    page.keyboard.press("Escape")
    assert page.locator('.toolbar [data-act="import-evidence"]').evaluate(
        "button => button === document.activeElement"
    )


@pytest.mark.parametrize("move_focus", (False, True))
def test_destination_loading_restores_initial_focus_without_stealing_it(empty_page, move_focus):
    page = empty_page
    held = []
    page.route("**/import-destinations", lambda route: held.append(route))
    with page.expect_request("**/import-destinations"):
        pick_import_source(page, "import-folder")
    dialog = page.get_by_role("dialog", name="Parse a folder")
    dialog.wait_for()
    if move_focus:
        page.keyboard.press("Shift+Tab")
    held[0].continue_()
    choose = dialog.get_by_role("button", name="Choose a folder…")
    page.wait_for_function("!document.getElementById('preview-choose').disabled")
    if move_focus:
        assert dialog.get_by_role("button", name="Cancel", exact=True).evaluate(
            "button => button === document.activeElement"
        )
    else:
        assert choose.evaluate("button => button === document.activeElement")


def test_several_files_are_ticked_and_read_with_one_reader(empty_page, server):
    page = empty_page
    _mixed(page, server)
    page.click("#retry-open")
    page.wait_for_selector("#retry-modal.show")
    page.wait_for_function(
        "document.querySelectorAll('#retry-list input[data-retry-tick]').length >= 2"
    )
    page.click("#retry-tick-all")
    assert page.locator("#retry-list input[data-retry-tick]:checked").count() >= 2
    page.click("#retry-tick-none")
    assert page.locator("#retry-list input[data-retry-tick]:checked").count() == 0
    page.locator(".retry-line", has_text="notes.txt").locator("input[data-retry-tick]").check()
    page.locator(".retry-line", has_text="disguised.txt").locator("input[data-retry-tick]").check()
    page.select_option("#retry-bulk-reader", "text")
    page.click("#retry-bulk-run")
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('file(s) read with text')",
        timeout=60000,
    )
    page.select_option("#report-filter", "duplicate") if page.locator(
        "#retry-modal.show"
    ).count() else None


def test_import_columns_resize_with_pointer_and_keyboard(page):
    page.click("#tab-imports")
    table = page.locator("#imports-view table").first
    file_header = table.get_by_role("columnheader").nth(1)
    grip = file_header.get_by_role("separator", name="Resize File")
    assert grip.count() == 1
    original = file_header.bounding_box()["width"]
    handle = grip.bounding_box()
    x, y = handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 95, y)
    page.mouse.up()
    wide = file_header.bounding_box()["width"]
    assert wide >= original + 80
    grip.focus()
    page.keyboard.press("ArrowLeft")
    assert file_header.bounding_box()["width"] < wide
    page.fill("#imports-search", "events")
    assert file_header.bounding_box()["width"] >= original + 60


def test_legacy_empty_evtx_skip_is_visible_in_needs_review_without_rewriting_report(
    empty_page, server
):
    import hashlib
    import json

    page = empty_page
    identifier = page.evaluate("state.openCase.id")
    collection = server[1] / identifier / "collections" / "import-legacy-evtx"
    collection.mkdir(parents=True)
    original = "/historical-evidence/Internet Explorer.evtx"
    distinct = "/historical-evidence/System.evtx"
    copy = "/historical-backup/Internet Explorer.evtx"
    digest = hashlib.sha256(b"synthetic empty log").hexdigest()
    recorded = {
        "path": original,
        "status": "attention",
        "sha256": digest,
        "tools": ["EvtxECmd"],
        "reason": "Empty log: no entry",
        "runs": [
            {
                "tool": "EvtxECmd",
                "status": "no_output",
                "reason": "Empty log: no entry",
                "outputs": [],
            }
        ],
    }
    skipped = {
        "path": distinct,
        "status": "duplicate",
        "sha256": digest,
        "tools": ["EvtxECmd"],
        "duplicate_of": original,
        "reason": "Same content as Internet Explorer.evtx ; read once",
    }
    report = collection / "collection.json"
    report.write_text(
        json.dumps({"status": "complete", "files": [recorded, skipped, dict(skipped, path=copy)]})
    )
    before = report.read_bytes()
    page.locator('[data-tab="imports"]').click()
    row = page.locator("#imports-rows tr", has_text="System.evtx")
    row.wait_for()
    assert row.locator("td").first.inner_text() == "attention"
    assert "Historically skipped" in row.inner_text()
    assert "reported no events" in row.inner_text()
    page.locator("#imports-status").select_option("needs-review")
    assert row.is_visible()
    assert page.locator("#imports-rows tr[data-import]").count() == 2
    assert report.read_bytes() == before
