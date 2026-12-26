"""Every way into a case, pressed in a real browser: the file chooser, a path on the server, the
CSV options, the sheets of a workbook, a folder sent from the browser, and a Stop.

Skipped without Playwright and a Chromium; never failed for lack of them.
"""

import json
import re
import zipfile
from pathlib import Path

import pytest
from _audit import column_values, pick_import_source, rows, status

# the hidden controls of the toolbar open the browser's own chooser; a test hands it files


def _open_import(page):
    pick_import_source(page, "import-file")
    page.wait_for_selector("#import-modal.show")


def _case_folder(page, server):
    base, _root, evidence = server
    folder = evidence / page.evaluate("state.openCase.id")
    folder.mkdir(exist_ok=True)
    return folder


def _preview_card(page):
    page.wait_for_selector("#preview-body .preview-card")
    return page.inner_text("#preview-body")


def test_a_partial_disk_import_reports_the_affected_partition(empty_page, server):
    from _audit import command

    from tests.core.test_disk import fat_image, two_partition_image

    folder = server[2]
    volume = fat_image(folder / "disk-volume.img").read_bytes()
    image = two_partition_image(folder / "partial-disk.raw", (volume, volume))
    # Keep both FAT directories readable, but cut the second volume's log data.
    with image.open("r+b") as stream:
        stream.truncate(2048 * 512 + len(volume) + 35 * 512 + 40)

    page = empty_page
    pick_import_source(page, "disk-open")
    page.fill("#disk-source", str(image))
    page.select_option("#disk-kind", "image")
    with page.expect_response(lambda response: response.url.endswith("/disk-jobs")) as started:
        page.click("#disk-start")
    assert started.value.ok, started.value.text()
    page.wait_for_function(
        "document.getElementById('status').innerText.startsWith('Disk analysed:')",
        timeout=30000,
    )
    status = page.locator("#status").inner_text()
    assert "1 analysis(es) added" in status and "warnings" in status
    command(page, "messages")
    error = page.locator("#messages-list .message.bad").filter(has_text="/VAR/LOG/AUTH.LOG")
    assert error.count() == 1, "Messages must name the failed file"
    assert "partition-2" in error.inner_text()
    assert "Truncated copy: its size differs from the source" in error.inner_text()


def test_a_path_on_the_server_is_previewed_then_imported(empty_page, server):
    page = empty_page
    source = _case_folder(page, server) / "served.csv"
    source.write_text("Time,Host\n2026-11-01T10:00:00Z,PC01\n2026-11-01T10:01:00Z,PC02\n")
    _open_import(page)
    page.fill("#preview-server", str(source))
    page.click('[data-act="preview-path"]')
    text = _preview_card(page)
    assert "served.csv" in text and "Time" in text and "Host" in text
    assert "Nothing has been read" in page.inner_text("#preview-note")
    page.click("#preview-import")
    page.wait_for_selector("#body tr[data-row]", timeout=30000)
    assert rows(page) == 2


def test_a_path_that_is_not_there_is_refused_with_a_reason(empty_page):
    page = empty_page
    _open_import(page)
    page.click('[data-act="preview-path"]')  # nothing typed
    assert "Give a path" in page.inner_text("#preview-note")
    page.fill("#preview-server", "/no/such/place/evidence.csv")
    page.click('[data-act="preview-path"]')
    page.wait_for_function("document.getElementById('preview-note').classList.contains('err')")
    assert page.inner_text("#preview-note").strip(), "the refusal says why"
    assert page.locator("#preview-import").is_disabled()


def test_choose_a_file_opens_the_browsers_chooser_and_previews_what_it_hands_over(
    empty_page, tmp_path
):
    page = empty_page
    sample = tmp_path / "picked.csv"
    sample.write_text("Time,User\n2026-11-02T08:00:00Z,alice\n")
    _open_import(page)
    with page.expect_file_chooser() as chooser:
        page.click('[data-act="preview-choose"]')
    assert chooser.value.is_multiple(), "several files can be chosen at once"
    chooser.value.set_files(str(sample))
    assert "picked.csv" in _preview_card(page)


def test_dismissing_a_file_preview_stops_the_batch_and_keeps_the_next_dialog_clean(
    empty_page, tmp_path
):
    page = empty_page
    files = [tmp_path / name for name in ("first.csv", "second.csv")]
    for path in files:
        path.write_text("Time,Host\n2026-11-02T08:00:00Z,PC01\n")
    held = []
    page.route("**/upload-folder", lambda route: held.append(route))
    page.evaluate(
        """() => {
            const original = previewFiles;
            previewFiles = async files => {
                try { await original(files); } finally { window.previewFinished = true; }
            };
        }"""
    )
    _open_import(page)
    with page.expect_request("**/upload-folder"):
        page.set_input_files("#preview-input", files)
    page.keyboard.press("Escape")
    _open_import(page)
    held[0].continue_()
    page.wait_for_function("window.previewFinished === true")
    assert len(held) == 1
    assert page.locator("#preview-body .preview-card").count() == 0
    assert page.locator("#preview-import").is_disabled()


def test_the_delimiter_and_the_encoding_decide_how_a_file_is_read(empty_page, tmp_path):
    page = empty_page
    sample = tmp_path / "accents.csv"
    sample.write_bytes("Nom;Ville\nRené;Genève\n".encode("latin-1"))
    _open_import(page)
    page.set_input_files("#preview-input", str(sample))
    first = _preview_card(page)
    # An unmarked file is read as UTF-8, never guessed at: the preview says what will happen.
    assert "Ren�" in first and "not valid UTF-8" in first, first
    page.select_option("#preview-encoding", "cp1252")
    page.wait_for_function("document.getElementById('preview-body').innerText.includes('René')")
    assert "not valid UTF-8" not in page.inner_text("#preview-body")
    # a comma where the file has semicolons: one column that holds the whole header
    page.select_option("#preview-delimiter", ",")
    page.wait_for_function(
        "document.getElementById('preview-body').innerText.includes('Nom;Ville')"
    )
    page.select_option("#preview-delimiter", ";")
    page.wait_for_function(
        "!document.getElementById('preview-body').innerText.includes('Nom;Ville')"
    )
    # the encoding it was told stays: the accents come back when it is the right one
    page.select_option("#preview-encoding", "latin-1")
    page.wait_for_function("document.getElementById('preview-body').innerText.includes('Genève')")


def test_a_workbook_offers_its_sheets_and_imports_the_one_chosen(empty_page, tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    first = workbook.active
    first.title = "Summary"
    first.append(["Quarter", "Total"])
    first.append(["Q1", 10])
    second = workbook.create_sheet("Logins")
    second.append(["Time", "User"])
    second.append(["2026-11-03T09:00:00Z", "alice"])
    second.append(["2026-11-03T09:05:00Z", "bob"])
    path = tmp_path / "book.xlsx"
    workbook.save(path)
    page = empty_page
    _open_import(page)
    page.set_input_files("#preview-input", str(path))
    page.wait_for_function("document.getElementById('preview-sheet-row').style.display !== 'none'")
    options = page.eval_on_selector_all("#preview-sheet option", "els => els.map(e => e.value)")
    assert options == ["Summary", "Logins"]
    page.select_option("#preview-sheet", "Logins")
    page.click("#preview-import")
    page.wait_for_selector("#body tr[data-row]", timeout=30000)
    assert rows(page) == 2
    assert "Logins" in page.inner_text("#pane-tabs, #tree")


def test_a_folder_sent_from_the_browser_is_rebuilt_in_the_case_and_imported(empty_page, tmp_path):
    folder = tmp_path / "evidence-folder"
    (folder / "logs").mkdir(parents=True)
    (folder / "a.csv").write_text("Time,Host\n2026-11-01T10:00:00Z,PC01\n")
    (folder / "logs" / "b.csv").write_text("Time,Host\n2026-11-01T10:01:00Z,PC02\n")
    page = empty_page
    assert page.locator("#import-layout").input_value() == "artifacts"
    pick_import_source(page, "import-folder")
    page.set_input_files("#folder-input", str(folder))
    page.wait_for_function(
        "document.getElementById('preview-note').innerText.includes('file(s) ready')", timeout=30000
    )
    assert "2 file(s)" in page.inner_text("#preview-note")
    first = page.evaluate("previewState.items[0].payload.path")
    page.click("#preview-import")
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('imported')", timeout=60000
    )
    page.wait_for_selector("#body tr[data-row]")
    assert page.locator("#import-layout").input_value() == "artifacts"
    assert page.evaluate("state.openCase.analyses.length") == 1
    assert rows(page) == 2
    cells = page.locator("#body tr[data-row] td[data-cell]").all_text_contents()
    assert {str(Path(first, "a.csv")), str(Path(first, "logs", "b.csv"))} <= set(cells)

    # Another acquisition can carry the same directory and file names.
    # Both staged sources must stay available with their respective contents.
    original = (folder / "a.csv").read_bytes()
    replacement = b"Time,Host\n2026-11-02T12:00:00Z,PC03\n"
    (folder / "a.csv").write_bytes(replacement)
    pick_import_source(page, "import-folder")
    page.set_input_files("#folder-input", str(folder))
    page.wait_for_function("document.querySelector('#preview-note').textContent.includes('ready')")
    second = page.evaluate("previewState.items[0].payload.path")
    assert first != second
    assert (Path(first) / "a.csv").read_bytes() == original
    assert (Path(second) / "a.csv").read_bytes() == replacement
    assert (Path(second) / "logs" / "b.csv").read_bytes() == (
        folder / "logs" / "b.csv"
    ).read_bytes()


@pytest.mark.parametrize("drop", [False, True])
def test_destination_explains_case_storage_and_can_refresh_new_drive(empty_page, server, drop):
    from playwright.sync_api import expect

    page = empty_page
    case_id = page.evaluate("state.openCase.id")
    drive = server[1] / ".import-storage" / f"Invest-{case_id}"
    endpoint = f"**/api/cases/{case_id}/import-destinations"
    pending = []
    page.route(endpoint, lambda route: pending.append(route), times=1)
    with page.expect_request(endpoint):
        pick_import_source(page, "import-file")
    expect(page.locator("#preview-choose")).to_be_disabled()
    expect(page.get_by_role("dialog", name="Import a file")).to_be_focused(timeout=1000)
    [request] = pending
    response = request.fetch()
    # This first response represents a Host before any external mount is exposed.
    request.fulfill(response=response, json=[item for item in response.json() if not item["id"]])
    select = page.get_by_label("Destination", exact=True)
    expect(select).to_be_enabled(timeout=2000)
    expect(page.locator("#import-destination-note")).to_contain_text("only destination")
    expect(page.get_by_role("link", name="Add a disk or partition")).to_be_visible()

    drive.mkdir(parents=True, exist_ok=True)
    disconnected = drive.parent.parent / f"{drive.name}-disconnected"
    try:
        page.get_by_role("button", name="Refresh destinations").click()
        select.select_option(drive.name)
        drive.rename(disconnected)
        page.get_by_role("button", name="Refresh destinations").click()
        expect(page.locator("#import-destination-note")).to_contain_text(
            "This destination is unavailable"
        )
        expect(select).to_have_value(drive.name)
        expect(page.locator("#preview-choose")).to_be_disabled()
        disconnected.rename(drive)
        page.get_by_role("button", name="Refresh destinations").click()
        expect(page.locator("#preview-choose")).to_be_enabled()
        if drop:
            transfer = page.evaluate_handle(
                r"""() => {
                    const transfer = new DataTransfer();
                    transfer.items.add(new File(["Name,Value\nA,1\n"], "disk.csv", {type: "text/csv"}));
                    return transfer;
                }"""
            )
            page.dispatch_event("#import-modal", "drop", {"dataTransfer": transfer})
        else:
            page.set_input_files(
                "#preview-input",
                {"name": "disk.csv", "mimeType": "text/csv", "buffer": b"Name,Value\nA,1\n"},
            )
        expect(page.locator("#preview-import")).to_be_enabled()
        assert Path(page.evaluate("previewState.items[0].payload.path")).is_relative_to(drive)
        expect(page.locator("#import-destination-note")).to_contain_text("staged")
    finally:
        # This list fixture is shared with the module's other import dialogs.
        from shutil import rmtree

        rmtree(drive, ignore_errors=True)
        rmtree(disconnected, ignore_errors=True)


@pytest.mark.parametrize("viewport", [(1400, 850), (500, 360)])
def test_progress_dialog_keeps_its_size_as_log_lines_arrive(empty_page, viewport):
    page = empty_page
    page.set_viewport_size(dict(zip(("width", "height"), viewport)))
    page.evaluate("void createOperation('task', 'Timeline', state.openCase.id)")
    dialog = page.get_by_role("dialog", name="Timeline")
    initial = dialog.bounding_box()
    page.evaluate(
        """() => updateOperation(displayedOperation, {
            message: "Saving the timeline index: " + "/very-long-path".repeat(180),
            log: Array.from({length: 12}, (_, number) => `Stage ${number} — ${"detail ".repeat(150)}`),
            progress: {percent: 82, done: 8200, total: 10000, unit: "events"},
        })"""
    )
    assert dialog.bounding_box() == initial
    assert page.get_by_role("progressbar").get_attribute("aria-valuenow") == "82"
    dialog.get_by_role("button", name="Keep running in background").click()
    assert not dialog.is_visible()


@pytest.mark.parametrize("folder", [False, True])
def test_import_destination_holds_upload_and_analysis(empty_page, server, tmp_path, folder):
    page = empty_page
    _, cases, _ = server
    identifier = page.evaluate("state.openCase.id")
    # Other cases keep cached handles; detach only this parameter's own volume.
    drive = f"Invest-{int(folder)}"
    destination = cases / ".import-storage" / drive
    destination.mkdir(parents=True, exist_ok=True)
    if folder:
        source = tmp_path / "Collection"
        (source / "Logs").mkdir(parents=True)
        (source / "Logs" / "sample.csv").write_text("Name,Value\nAlice,001\n", encoding="utf-8")
    else:
        source = tmp_path / "Collection.zip"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("Collection/Logs/sample.csv", "Name,Value\nAlice,001\n")

    pick_import_source(page, "import-folder" if folder else "import-file")
    page.select_option("#import-destination", drive)
    page.wait_for_function(
        "document.getElementById('import-space').textContent.includes('Available destination:')"
    )
    page.set_input_files("#folder-input" if folder else "#preview-input", str(source))
    page.wait_for_selector("#preview-import:enabled")
    staged = Path(page.evaluate("previewState.items[0].payload.path"))
    assert staged.is_relative_to(destination / identifier / "evidence")
    page.click("#preview-import")
    page.wait_for_function("document.getElementById('status').innerText.includes('imported')")
    page.wait_for_selector("#body tr[data-row]")
    assert rows(page) == 1
    [grid] = page.evaluate("state.openCase.analyses.map(item => item.path)")
    assert Path(grid).is_relative_to(destination / identifier / "collections")
    assert not (cases / identifier / "collections").exists()

    if folder:
        from fireblade.core.investigations import InvestigationLibrary

        # NTFS refuses to rename a volume while its DuckDB handles are open.
        # The real export path releases them without changing this case's session.
        library = InvestigationLibrary(cases)
        record = library.read(identifier)
        session = library.session_path(record)
        saved_session = session.read_bytes()
        analyses = page.evaluate("state.openCase.analyses")
        exported = page.request.post(
            f"{server[0]}/api/cases/{identifier}/package", data={"include_sources": False}
        )
        assert exported.ok, exported.text()
        assert page.evaluate("state.openCase.id") == identifier
        assert page.evaluate("state.openCase.analyses") == analyses
        assert library.read(identifier) == record
        assert session.read_bytes() == saved_session
        detached = cases / f"offline-{identifier}"
        destination.rename(detached)
        (destination.parent / "Spare-Drive").mkdir(exist_ok=True)
        try:
            page.evaluate("openCase(state.openCase.id)")
            pick_import_source(page, "import-file")
            page.wait_for_selector(f"#import-destination option[value='{drive}']", state="attached")
            assert page.locator(f"#import-destination option[value='{drive}']").is_disabled()
            page.select_option("#import-destination", "Spare-Drive")
            page.set_input_files(
                "#preview-input",
                {
                    "name": "new-collection.csv",
                    "mimeType": "text/csv",
                    "buffer": b"Name,Value\nBob,002\n",
                },
            )
            page.click("#preview-import")
            page.wait_for_function(
                "state.openCase.analyses.length === 2 && state.openCase.analyses[1].found"
            )
            assert page.evaluate("state.openCase.analyses[0].unavailable_destination") == drive
            page.locator("#body").get_by_text("Bob", exact=True).wait_for()
        finally:
            detached.rename(destination)
        page.evaluate("openCase(state.openCase.id)")
        assert page.evaluate("state.openCase.analyses.every(item => item.found)")


def test_large_folder_member_streams_from_browser_and_preserves_bytes(empty_page, tmp_path):
    folder = tmp_path / "big-member"
    folder.mkdir()
    data = b"ordinary test data\n" * 80000
    member = folder / "Événements.txt"
    member.write_bytes(data)
    page = empty_page
    pick_import_source(page, "import-folder")
    with page.expect_response(lambda r: "/upload-folder-stream?" in r.url) as received:
        page.set_input_files("#folder-input", str(folder))
    result = received.value
    assert result.ok, result.text()
    page.wait_for_function("document.querySelector('#preview-note').textContent.includes('ready')")
    root = Path(page.evaluate("previewState.items[0].payload.path"))
    assert (root / member.name).read_bytes() == data


def test_large_standalone_archive_is_streamed_then_previewed(empty_page, tmp_path):
    from zipfile import ZIP_STORED, ZipFile

    source = tmp_path / "Collecte été.zip"
    with ZipFile(source, "w", compression=ZIP_STORED) as archive:
        archive.writestr("events.csv", b"time,message\n" + b"2025-06-02,event\n" * 70000)
    _open_import(empty_page)
    with empty_page.expect_response(lambda r: "/upload-folder-stream?" in r.url) as received:
        empty_page.set_input_files("#preview-input", str(source))
    assert received.value.ok, received.value.text()
    empty_page.wait_for_selector("#preview-import:enabled")
    payload = empty_page.evaluate("previewState.items[0].payload")
    staged = Path(payload["path"])
    assert payload["kind"] == "archive"
    assert staged.name == source.name and staged != source
    assert staged.read_bytes() == source.read_bytes()


def test_unreadable_reported_empty_folder_file_uses_the_host_path(empty_page, server, tmp_path):
    import hashlib
    import json
    import time

    root = tmp_path / "captured"
    (root / "long").mkdir(parents=True)
    (root / "short").mkdir()
    (root / "long/same.bin").write_bytes(b"\0actual nonempty content")
    (root / "short/same.bin").write_bytes(b"\0other file")
    (root / "empty.bin").write_bytes(b"")
    page = empty_page
    page.evaluate("""() => {
      const size = Object.getOwnPropertyDescriptor(Blob.prototype, 'size').get;
      const read = Blob.prototype.arrayBuffer;
      const missing = f => f.webkitRelativePath.endsWith('/long/same.bin');
      Object.defineProperty(File.prototype, 'size', {get() { return missing(this) ? 0 : size.call(this); }});
      File.prototype.arrayBuffer = function() {
        return missing(this) ? Promise.reject(new DOMException('Unavailable', 'NotFoundError')) : read.call(this);
      };
    }""")
    uploads = []
    page.on("request", lambda r: uploads.append(r) if "/upload-folder" in r.url else None)
    pick_import_source(page, "import-folder")
    page.set_input_files("#folder-input", str(root))
    fallback = page.get_by_role("button", name="Use Server path", exact=True)
    fallback.wait_for(timeout=5000)
    assert "captured/long/same.bin" in page.inner_text("#preview-note")
    assert not uploads and page.locator("#preview-import").is_disabled()
    fallback.click()
    assert page.locator("#preview-server").evaluate("el => el === document.activeElement")
    page.fill("#preview-server", str(root))
    page.click('[data-act="preview-path"]')
    page.wait_for_function("!document.querySelector('#preview-import').disabled")
    assert page.locator("#preview-body .preview-card").count() == 1
    preview = page.evaluate("previewState.items[0].payload")
    assert preview["count"] == 3 and preview["space"]["size"] == sum(
        p.stat().st_size for p in root.rglob("*.bin")
    )
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/import-jobs")
    ) as task:
        page.click("#preview-import")
    job_url = server[0] + "/api/import-jobs/" + task.value.json()["job"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        result = page.request.get(job_url).json()
        if result.get("finished"):
            break
        page.wait_for_timeout(100)
    assert result["status"] == "complete"
    saved = server[1] / page.evaluate("state.openCase.id")
    [report] = list(saved.rglob("collection.json"))
    members = {
        x["path"]: x["sha256"]
        for x in json.loads(report.read_bytes())["files"]
        if not x.get("generated")
    }
    assert members == {
        str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*.bin")
    }
    assert not uploads


def test_small_folder_members_batch_and_retry_a_partially_published_group(empty_page, tmp_path):
    folder = tmp_path / "collecté"
    sub = folder / "Logs"
    sub.mkdir(parents=True)
    for i in range(41):
        (sub / f"entrée-{i:02}.bin").write_bytes(bytes([i]) * (i + 1))
    (sub / "empty.bin").write_bytes(b"")
    (sub / "medium.bin").write_bytes(b"M" * (128 * 1024 + 1))
    (sub / "large.bin").write_bytes(b"L" * (1024 * 1024 + 1))
    page = empty_page
    page.evaluate("""() => {
      const original = window.fetch;
      window.groups = [];
      window.singleUploads = [];
      window.partial = [];
      window.fetch = async (path, options) => {
        const url = String(path);
        if (url.endsWith("/upload-folder"))
          singleUploads.push(options.body.get("relative"));
        if (!url.endsWith("/upload-folder-batch")) return original(path, options);
        const files = options.body.getAll("files"), paths = options.body.getAll("relatives");
        groups.push({sizes: files.map(f => f.size), paths, batch: options.body.get("batch")});
        if (groups.length !== 1) return original(path, options);
        const body = new FormData();
        body.append("batch", options.body.get("batch"));
        for (const i of [0, 1]) {
          body.append("files", files[i]);
          body.append("relatives", paths[i]);
        }
        const response = await original(path, {...options, body});
        if (!response.ok) return response;
        partial = paths.slice(0, 2);
        return new Response(JSON.stringify({detail: "Interrupted after two files."}), {
          status: 503, headers: {"Content-Type": "application/json"}
        });
      };
    }""")
    pick_import_source(page, "import-folder")
    page.set_input_files("#folder-input", str(folder))
    retry = page.locator("#preview-body [data-retry-folder]")
    retry.wait_for(timeout=10000)
    assert "Interrupted after two files." in page.inner_text("#preview-note")
    assert page.locator("#preview-import").is_disabled()
    before = page.evaluate("previewState.items[0].folderTransfer.root")
    for relative in page.evaluate("partial"):
        assert (Path(before).parent / relative).is_file()
    with page.expect_response(lambda r: r.url.endswith("/preview") and r.request.method == "POST"):
        retry.click()
    page.wait_for_function("!document.querySelector('#preview-import').disabled")
    root = Path(page.evaluate("previewState.items[0].payload.path"))
    assert str(root) == before and page.evaluate("previewState.items[0].payload.count") == 44
    groups, singles = page.evaluate("[groups, singleUploads]")
    assert max(len(g["sizes"]) for g in groups) == 42
    assert len({g["batch"] for g in groups}) == 1
    assert all(1 < len(g["sizes"]) <= 128 and sum(g["sizes"]) <= 4 * 1024**2 for g in groups)
    assert any(path.endswith("medium.bin") for g in groups for path in g["paths"])
    originals = {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*.bin")}
    assert {p.relative_to(root): p.read_bytes() for p in root.rglob("*.bin")} == originals


@pytest.mark.parametrize("grouped", [False, True])
def test_folder_upload_bootstraps_a_small_member_then_cancels_the_bounded_pool(
    empty_page, tmp_path, grouped
):
    folder = tmp_path / "large-folder-order"
    folder.mkdir()
    for index, size in enumerate([7, 5, 2, 6, 4, 1, 3]):
        (folder / f"{index}.txt").write_bytes(b"A" * (size * 1024))
    if grouped:
        for index in range(640):
            (folder / f"small-{index}.txt").write_bytes(b"B")
    page = empty_page
    page.evaluate("""() => {
      const original = window.fetch;
      window.uploadSizes = [];
      window.uploadCounts = [];
      window.uploadAborts = 0;
      window.fetch = async (path, options) => {
        if (!String(path).endsWith("/upload-folder") && !String(path).endsWith("/upload-folder-batch"))
          return original(path, options);
        const files = [...options.body.getAll("file"), ...options.body.getAll("files")];
        uploadSizes.push(files[0].size);
        uploadCounts.push(files.length);
        // Only the real bootstrap completes. Hold the four in-flight transfers
        // to observe the scheduling and ensure that closing aborts all of them.
        if (uploadSizes.length === 1) return original(path, options);
        await new Promise((resolve, reject) => {
          options.signal.addEventListener("abort", () => {
            uploadAborts++;
            reject(new DOMException("Upload stopped", "AbortError"));
          }, {once: true});
        });
      };
    }""")
    pick_import_source(page, "import-folder")
    page.set_input_files("#folder-input", str(folder))
    page.wait_for_function("uploadSizes.length === 5")
    if grouped:
        assert page.evaluate("uploadCounts") == [1, 128, 128, 128, 128]
        assert page.evaluate("uploadSizes[0]") == 1
    else:
        assert page.evaluate("uploadCounts") == [1] * 5
        assert page.evaluate("uploadSizes") == [1024, 7168, 6144, 5120, 4096]
    page.keyboard.press("Escape")
    page.wait_for_function("uploadAborts === 4 && previewState.reading === null")
    assert page.evaluate("uploadSizes.length") == 5


def test_stopping_an_import_ends_it_and_keeps_what_was_written(empty_page, server):
    page = empty_page
    folder = _case_folder(page, server) / "many"
    folder.mkdir()
    for number in range(400):
        (folder / f"f{number:03d}.csv").write_text(
            "Time,Host\n" + "".join(f"2026-11-01T10:{n:02d}:00Z,PC{n}\n" for n in range(40))
        )
    _open_import(page)
    page.fill("#preview-server", str(folder))
    page.click('[data-act="preview-path"]')
    _preview_card(page)
    page.click("#preview-import")
    page.wait_for_selector("#import-progress-modal.show")
    page.click("#import-progress-stop")
    page.wait_for_function(
        "!document.getElementById('import-progress-modal').classList.contains('show')",
        timeout=120000,
    )
    page.wait_for_function(
        "document.getElementById('status').innerText.startsWith('Import stopped — ')",
        timeout=60000,
    )
    message = status(page)
    # said as what it is: a stop, with what stays in the case — never "N file(s) imported"
    assert message.startswith("Import stopped — "), message
    assert re.search(r"no analysis grid was created|completed analysis grid", message), message
    if "no analysis grid was created" in message:
        return
    # the case still opens and lists whatever was written before the stop
    page.click('.tabs .tab:text-is("Imports")')
    page.wait_for_function("document.getElementById('imports-rows').innerText.length > 0")


def test_archive_scan_progress_and_stop_reach_the_browser(empty_page, server, monkeypatch):
    import os
    import threading
    import time

    from fireblade.core import collection

    if os.environ.get("FIREBLADE_TEST_IMAGE"):
        pytest.skip("This test holds the in-process Host at a scan progress update.")
    page = empty_page
    folder = _case_folder(page, server) / "opaque-files"
    folder.mkdir()
    for i in range(128):
        (folder / f"part-{i:03}.bin").write_bytes(b"\0" + bytes([i]))
    release = threading.Event()
    probe = collection._read_archive_prefix
    progress = collection.Collection.progress

    def scan(path):
        time.sleep(0.05)
        return probe(path)

    def report(job, text):
        progress(job, text)
        if re.search(r"Checking archive signatures: [1-9]", text):
            release.wait(timeout=12)

    monkeypatch.setattr(collection, "_read_archive_prefix", scan)
    monkeypatch.setattr(collection.Collection, "progress", report)
    _open_import(page)
    page.fill("#preview-server", str(folder))
    page.click('[data-act="preview-path"]')
    _preview_card(page)
    try:
        page.click("#preview-import")
        page.wait_for_function(
            "/Checking archive signatures: [1-9]/.test(document.querySelector('#import-progress-message').innerText)",
            timeout=10000,
        )
        with page.expect_response(
            lambda r: r.url.endswith("/cancel") and r.request.method == "POST"
        ):
            page.click("#import-progress-stop")
    finally:
        release.set()
    page.wait_for_function(
        "document.querySelector('#status').innerText.startsWith('Import stopped')", timeout=15000
    )
    assert not page.locator("#body tr[data-row]").count()


def test_sqlite_databases_import_with_a_read_only_reader_installation(empty_page, server):
    import sqlite3

    page = empty_page
    folder = _case_folder(page, server) / "databases"
    page.select_option("#import-layout", "files")
    folder.mkdir()
    expected = {"first.sqlite": 3, "second.sqlite": 5}
    for name, count in expected.items():
        with sqlite3.connect(folder / name) as connection:
            connection.execute("CREATE TABLE evidence (Id INTEGER, Marker TEXT)")
            connection.executemany(
                "INSERT INTO evidence VALUES (?, ?)",
                [(index, "synthetic-browser-record") for index in range(count)],
            )
        connection.close()
    original = {path: path.read_bytes() for path in folder.iterdir()}
    _open_import(page)
    page.fill("#preview-server", str(folder))
    page.click('[data-act="preview-path"]')
    _preview_card(page)
    page.click("#preview-import")
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('file(s) imported')", timeout=30000
    )
    assert page.evaluate("state.openCase.analyses.length") == 2
    # The actual generic fallback is labelled Files (not the missing SQLECmd).
    # Supporting files are intentionally collapsed; inspect both source grids
    # through the visible expand control instead of relying on an initial layout.
    page.click("#tree-expand")
    page.wait_for_function(
        "document.querySelectorAll('#tree .node.child[data-analysis]').length === 2"
    )
    for name, count in expected.items():
        page.locator("#tree .node.child[data-analysis]", has_text=name).click()
        page.wait_for_function(
            """({name, count}) => state.openCase?.analyses.find(item => item.index === state.analysis)?.label === name
                && document.querySelectorAll('#body tr[data-row]').length === count""",
            arg={"name": name, "count": count},
        )
        assert rows(page) == count
        assert column_values(page, "Id") == [str(index) for index in range(count)]
        assert column_values(page, "Marker") == ["synthetic-browser-record"] * count
    assert set(folder.iterdir()) == set(original)
    assert all(path.read_bytes() == data for path, data in original.items())


def test_committed_sqlite_wal_records_survive_generic_fallback_in_the_gui(
    empty_page, server, tmp_path
):
    import shutil
    import sqlite3

    folder = _case_folder(empty_page, server) / "wal-collection"
    folder.mkdir()
    live = tmp_path / "live.sqlite"
    connection = sqlite3.connect(live)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE evidence (Id INTEGER, Marker TEXT)")
        connection.commit()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute("INSERT INTO evidence VALUES (1, 'committed-only-in-wal')")
        connection.commit()
        source = folder / "collected.sqlite"
        shutil.copyfile(live, source)
        wal = source.with_name(source.name + "-wal")
        shutil.copyfile(live.with_name(live.name + "-wal"), wal)
    finally:
        connection.close()
    before = {path: path.read_bytes() for path in [source, wal]}
    page = empty_page
    page.select_option("#import-layout", "files")
    _open_import(page)
    page.fill("#preview-server", str(folder))
    page.click('[data-act="preview-path"]')
    _preview_card(page)
    page.click("#preview-import")
    page.wait_for_function(
        "document.getElementById('status').innerText.includes('file(s) imported')", timeout=30000
    )
    page.locator("#tree .node.child", has_text="collected.sqlite").click()
    page.wait_for_function(
        "document.getElementById('body').innerText.includes('committed-only-in-wal')"
    )
    assert rows(page) == 1
    assert all(path.read_bytes() == data for path, data in before.items())
    assert not source.with_name(source.name + "-shm").exists()


def test_import_thread_choices_are_sent_for_folder_and_disk(empty_page, server):
    page = empty_page
    folder = _case_folder(page, server) / "thread-test"
    folder.mkdir()
    (folder / "event.csv").write_text("Time,Host\n2026-11-01T10:00:00Z,PC01\n")
    page.route(
        "**/api/import-capacity",
        lambda route: route.fulfill(
            json={"max_threads": 4, "recommended_threads": 2, "cpu_threads": 8, "memory_mb": 8192}
        ),
    )
    page.click('.toolbar [data-act="import-evidence"]')
    page.click('#import-source-modal [data-act="import-file"]')
    assert page.locator("#import-capacity").is_hidden()
    page.locator('#import-modal [data-act="settings-close"]').click()
    pick_import_source(page, "import-folder")
    assert page.get_by_role("button", name="Choose a folder…").is_visible()
    slider = page.get_by_role("slider", name="Import threads")
    page.wait_for_function("document.querySelector('#import-threads').value === '2'")
    assert "2 of 4" in page.locator("#import-thread-count").inner_text()
    slider.press("Home")
    assert "1 of 4" in page.locator("#import-thread-count").inner_text()
    page.fill("#preview-server", str(folder))
    page.click('[data-act="preview-path"]')
    with page.expect_request(lambda request: request.url.endswith("/import-jobs")) as started:
        page.click("#preview-import")
    assert 'name="parsing_threads"\r\n\r\n1\r\n' in started.value.post_data
    page.wait_for_selector("#body tr[data-row]")

    page.route(
        "**/disk-jobs",
        lambda route: route.fulfill(status=400, json={"detail": "Synthetic disk response"}),
    )
    page.click('.toolbar [data-act="import-evidence"]')
    page.click('#import-source-modal [data-act="disk-open"]')
    page.fill("#disk-source", str(folder))
    page.wait_for_function("document.querySelector('#disk-threads').value === '2'")
    page.get_by_role("slider", name="Import threads").press("End")
    assert "4 of 4" in page.locator("#disk-thread-count").inner_text()
    with page.expect_request(lambda request: request.url.endswith("/disk-jobs")) as started:
        page.click("#disk-start")
    assert started.value.post_data_json == {
        "source": str(folder),
        "kind": "mounted",
        "parsing_threads": 4,
    }


def test_folder_and_disk_show_space_estimates_before_parsing(empty_page, tmp_path):
    page = empty_page
    folder = tmp_path / "space-check"
    folder.mkdir()
    source = folder / "event.csv"
    source.write_text("Time,Host\n2026-11-01T10:00:00Z,PC01\n")
    requests = []
    gib = 1024**3

    def estimate(route):
        fields = route.request.post_data_json
        requests.append(fields)
        route.fulfill(
            json={
                "free": 8 * gib,
                "recommended": (9 * gib if fields.get("kind") == "image" else 3 * gib)
                if "source" in fields or "size" in fields
                else None,
                "basis": "image-logical" if fields.get("kind") == "image" else "upload",
                "status": "tight" if fields.get("kind") == "image" else "ok",
            }
        )

    def observe_upload(route):
        assert requests[-1] == {"kind": "folder", "size": source.stat().st_size, "files": 1}
        route.continue_()

    page.route("**/import-space", estimate)
    page.route("**/upload-folder", observe_upload)
    pick_import_source(page, "import-folder")
    page.wait_for_function("document.querySelector('#import-space').textContent.includes('8 GiB')")
    page.set_input_files("#folder-input", str(folder))
    page.wait_for_function("document.querySelector('#preview-note').textContent.includes('ready')")
    assert {"kind": "folder", "size": source.stat().st_size, "files": 1} in requests
    page.locator('#import-modal [data-act="settings-close"]').click()

    pick_import_source(page, "disk-open")
    page.wait_for_function("document.querySelector('#disk-space').textContent.includes('8 GiB')")
    page.fill("#disk-source", "/images/evidence.E01")
    page.select_option("#disk-kind", "image")
    page.wait_for_function("document.querySelector('#disk-space').textContent.includes('9 GiB')")
    assert "Based on the full logical image size" in page.locator("#disk-space").inner_text()
    assert "Below the recommendation" in page.locator("#disk-space").inner_text()
    assert requests[-1] == {"kind": "image", "source": "/images/evidence.E01"}


@pytest.mark.parametrize("archive", [False, True])
def test_completed_import_opens_a_tree_of_folders(empty_page, tmp_path, archive):
    from zipfile import ZipFile

    page = empty_page
    data = "Computer,Event\nPC,Login\n"
    folder = tmp_path / "Capture"
    (folder / "Logs" / "Empty").mkdir(parents=True)
    (folder / "Logs" / "test.csv").write_text(data)
    if archive:
        source = tmp_path / "Capture.zip"
        with ZipFile(source, "w") as bundle:
            bundle.writestr("Logs/Empty/", "")
            bundle.writestr("Logs/test.csv", data)
            bundle.writestr("../refused.csv", data)
    else:
        source = folder
    pick_import_source(page, "import-file" if archive else "import-folder")
    if archive:
        page.set_input_files("#preview-input", str(source))
    else:
        page.fill("#preview-server", str(source))
        page.click('[data-act="preview-path"]')
    page.click("#preview-import")

    panel = page.get_by_role("dialog", name="Import directory tree")
    panel.wait_for(state="visible")
    if archive:
        panel.get_by_text("Capture.zip", exact=True).click()
    panel.get_by_text("Logs", exact=True).click()
    panel.get_by_text("Empty", exact=True).wait_for(state="visible")
    assert "test.csv" not in panel.inner_text()
    assert "1 read" in panel.inner_text()
    if archive:
        panel.get_by_label("Branches to review").check()
        assert "1 to review" in panel.inner_text()
        assert panel.get_by_text("Logs", exact=True).count() == 0
    panel.get_by_role("button", name="Close directory tree").click()
    assert panel.is_hidden()
    page.click("#tab-imports")
    page.get_by_role("button", name="Directory tree…").click()
    panel.wait_for(state="visible")


@pytest.mark.parametrize("keyboard", [False, True])
def test_import_tree_leaves_the_row_note_controls_accessible(empty_page, tmp_path, keyboard):
    from playwright.sync_api import expect

    page = empty_page
    page.set_viewport_size({"width": 1440, "height": 810})
    sample = tmp_path / "events.csv"
    sample.write_text("Time,User\n2026-11-02T08:00:00Z,alice\n")
    _open_import(page)
    page.set_input_files("#preview-input", str(sample))
    page.click("#preview-import")
    panel = page.get_by_role("dialog", name="Import directory tree")
    panel.wait_for(state="visible")
    edit = page.get_by_role("button", name="Edit row note", exact=True)
    if keyboard:
        edit.press("Enter")
    else:
        edit.click()
    note = page.get_by_role("textbox", name="Bookmark note", exact=True)
    expect(note).to_be_focused()
    note.fill("Checked the first login")
    page.get_by_role("button", name="Save note", exact=True).click(timeout=3000)
    expect(edit).to_have_text("Checked the first login")
    page.click("#tab-imports")
    page.get_by_role("button", name="Directory tree…").click()
    expect(panel).to_contain_text("1 read")


def test_artifacts_use_original_folders_and_filter_a_merged_grid(empty_page, tmp_path):
    from zipfile import ZipFile

    folder = tmp_path / "Collection"
    accounts = folder / "Workstation A" / "Users"
    accounts.mkdir(parents=True)
    (accounts / "results.csv").write_text("Computer,Event\nHostA,Login\n")
    other = folder / "Workstation B"
    other.mkdir()
    with ZipFile(other / "Capture.zip", "w") as archive:
        archive.writestr("Logs/results.csv", "Computer,Event\nHostB,Logoff\n")

    page = empty_page
    pick_import_source(page, "import-folder")
    page.fill("#preview-server", str(folder))
    page.click('[data-act="preview-path"]')
    page.click("#preview-import")
    page.get_by_role("dialog", name="Import directory tree").get_by_role(
        "button", name="Close directory tree"
    ).click()
    tree = page.locator("#tree")
    assert page.locator("#tree-mode").input_value() == "folders"
    assert tree.get_by_text("Workstation A", exact=True).is_visible()
    assert tree.get_by_text("Users", exact=True).is_visible()
    assert tree.get_by_text("Workstation B", exact=True).is_visible()
    assert tree.get_by_text("Capture.zip", exact=True).is_visible()
    logs = tree.get_by_text("Logs", exact=True)
    if not logs.is_visible():
        tree.get_by_text("Capture.zip", exact=True).click()
    logs.wait_for(state="visible")
    sources = page.evaluate(
        "state.openCase.analyses.flatMap(item => item.tree_source_files || []).map(file => file.path)"
    )
    [archived_source] = [
        source
        for source in sources
        if "extracted" in Path(source).parts and Path(source).name == "results.csv"
    ]
    archived = tree.locator(f"[data-tree-match={json.dumps(archived_source, ensure_ascii=False)}]")
    if not archived.is_visible():
        logs.click()
    archived.click()
    page.wait_for_function(
        "state.total === 1 && rowsRequest === null && state.filters.some(filter => filter.operator === 'one_of')"
    )
    page.locator("#body").get_by_text("HostB", exact=True).wait_for(state="visible")
    assert page.locator("#body").get_by_text("HostA", exact=True).count() == 0
    assert archived.evaluate("node => node.classList.contains('sel')")
