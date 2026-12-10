"""Overlapping import operations exercised against a real Host in Chromium."""

import hashlib
from pathlib import Path

import pytest
from _audit import column_values, command, pick_import_source
from _browser import browser_page
from conftest import make_case
from test_browser_import_audit import _analyses, _files, _grid, _hash, _open, _path, _upload
from test_browser_import_audit_jobs import _answer, _archive

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402


def hold_complete_job(page):
    """Hold only delivery of a real terminal poll until the analyst releases it."""
    page.evaluate(
        """() => {
            const fetch = window.fetch;
            let pending = true;
            const released = new Promise(resolve => { window.releasePoll = resolve; });
            window.fetch = async (...args) => {
                const response = await fetch(...args);
                if (pending && /\\/api\\/import-jobs\\/[^/]+$/.test(response.url)
                        && ["complete", "complete_with_warnings"].includes((await response.clone().json()).status)) {
                    pending = false;
                    window.completedJob = response.url;
                    await released;
                }
                return response;
            };
        }"""
    )


def test_stopping_a_selection_between_jobs_keeps_only_the_finished_source(
    empty_page, server, tmp_path
):
    page = empty_page
    first = tmp_path / "first.csv"
    next_file = tmp_path / "pending.csv"
    first.write_text("Ref\n0001\n")
    next_file.write_text("Ref\n0002\n")
    before = {path: _hash(path) for path in (first, next_file)}
    _open(page)
    _path(page, first)
    _path(page, next_file, 2)
    page.select_option("#import-layout", "files")
    hold_complete_job(page)
    page.click("#preview-import")
    page.wait_for_function("window.completedJob", timeout=30000)
    with page.expect_response("**/cancel") as cancellation:
        page.click("#import-progress-stop")
    # The first file has already finished. The second has not been submitted.
    assert cancellation.value.json()["cancelled"] is False
    page.evaluate("window.releasePoll()")
    expect(page.locator("#background-jobs")).to_be_hidden(timeout=30000)
    expect(page.locator("#status")).to_contain_text("Import stopped")
    assert [(row["name"], row["sha256"]) for row in _files(page, server)] == [
        (first.name, before[first])
    ]
    assert column_values(page, "Ref") == ["0001"]

    _open(page)
    _path(page, next_file)
    page.click("#preview-import")
    expect(page.locator("#status")).to_contain_text("1 file(s) imported", timeout=30000)
    assert {row["name"]: row["sha256"] for row in _files(page, server)} == {
        path.name: hash_value for path, hash_value in before.items()
    }
    assert {path: _hash(path) for path in before} == before


@pytest.mark.parametrize("has_open_grid", [False, True])
def test_background_import_refreshes_current_case_without_switching_tabs(
    server, tmp_path, has_open_grid
):
    from test_audit_fix_service import _snapshot

    from fireblade.core.investigations import InvestigationLibrary

    name = f"Background completion {has_open_grid}"
    cid = make_case(server, name)
    library = InvestigationLibrary(server[1])
    folder = library.folder(cid)
    documents = []

    def publish(source_name, content):
        source = tmp_path / source_name
        source.write_text(content, encoding="utf-8")
        documents.append(_snapshot(folder / (source_name + ".timeline"), source))
        library.save(cid, documents, 0, [], None, library.read(cid)["revision"])
        return source

    if has_open_grid:
        publish("prior.csv", "Code\nKEEP\nHIDE\n")
    pending = tmp_path / "next.csv"
    pending.write_text("Code\nNEW\n", encoding="utf-8")
    with browser_page(server[0], name, wait_rows=has_open_grid) as page:
        # Publish immutable test grids directly and hold the final poll. This
        # exercises the browser/Host catalogue and rows without starting any import.
        hold_complete_job(page)
        page.route(
            f"**/api/cases/{cid}/import-jobs", lambda route: route.fulfill(json={"job": "fixture"})
        )
        page.route(
            "**/api/import-jobs/fixture",
            lambda route: route.fulfill(
                json={
                    "status": "complete_with_warnings",
                    "result": {"analyses": 1, "read_files": 1, "warning_files": 1},
                }
            ),
        )
        if has_open_grid:
            page.fill("#search", "KEEP")
            page.press("#search", "Enter")
            expect(page.locator("#body tr[data-row]")).to_have_count(1)
        _open(page)
        _path(page, pending)
        page.click("#preview-import")
        page.wait_for_function("window.completedJob")
        page.get_by_role("button", name="Keep running in background").click()
        if not has_open_grid:
            expect(page.locator("#grid-empty")).to_contain_text("Import in progress", timeout=2500)
        page.click("#tab-imports")
        publish("next.csv", "Code\nNEW\n")
        page.evaluate("window.releasePoll()")
        page.wait_for_function(
            "state.openCase.analyses.length === " + str(len(documents)), timeout=7000
        )
        expect(page.locator("#tab-imports")).to_have_attribute("aria-selected", "true")
        page.click("#tab-analyses")
        expect(page.locator("#body tr[data-row]")).to_have_count(1)
        assert column_values(page, "Code") == (["KEEP"] if has_open_grid else ["NEW"])
        if has_open_grid:
            expect(page.locator("#search")).to_have_value("KEEP")


def test_first_verified_rows_are_readable_while_the_folder_job_runs(
    server, tmp_path, monkeypatch, record_property
):
    import os
    import threading
    import time

    import httpx
    from test_audit_fix_service import _snapshot

    from fireblade.core.collection import Collection, ToolPack
    from fireblade.web.service import Library

    if os.environ.get("FIREBLADE_TEST_IMAGE"):
        pytest.skip("The controlled job uses an in-process Host")
    name = "First verified rows"
    cid = make_case(server, name)
    other = "Different investigation"
    make_case(server, other)
    source = tmp_path / "source.csv"
    source.write_text("Code\n0019\n", encoding="utf-8")
    output = tmp_path / "verified"
    snapshot = _snapshot(output / "analyses" / "first.timeline", source)
    collection = Collection(source, output, ToolPack(tmp_path / "tools"), _reopening=True)
    job = dict(
        id="fixture",
        kind="import",
        identifier=cid,
        status="running",
        finished=None,
        cancel=threading.Event(),
        collection=collection,
        message="Reading the next source",
    )

    def controlled_job(library, identifier, target, **options):
        assert identifier == cid
        with library._lock:
            monkeypatch.setitem(library._jobs, job["id"], job)
            library._enable_import_preview(job, collection)
        return {"job": job["id"]}

    monkeypatch.setattr(Library, "start_import_job", controlled_job)
    with (
        browser_page(server[0], name, wait_rows=False) as page,
        httpx.Client(base_url=server[0]) as client,
    ):
        _open(page)
        _path(page, source)
        page.click("#preview-import")
        expect(page.locator("#import-progress-info")).to_be_visible()
        document = dict(
            path=snapshot.path, source=snapshot.source_info, verification=dict(rows=1, status="ok")
        )
        start = time.monotonic()
        collection._read_entry = lambda path, entry: [document]
        collection._parse_entry(source, {"status": "complete", "path": str(source)})
        sampled = time.monotonic()
        page.get_by_text("Preview verified rows", exact=True).click(timeout=6000)
        expect(page.locator("#import-progress-modal table.import-preview")).to_contain_text("0019")
        record_property("capture_seconds", round(sampled - start, 4))
        record_property("seconds_verified_to_edge", round(time.monotonic() - start, 4))
        page.get_by_role("button", name="Keep running in background").click()
        expect(page.locator("#grid-empty table.import-preview")).to_contain_text("0019")
        expect(page.locator("#grid-empty")).to_contain_text("source.csv")
        assert page.evaluate("state.openCase.analyses.length") == 0
        assert client.get("/api/import-jobs/fixture").json()["status"] == "running"
        switch_case(page, other)
        expect(page.get_by_role("table", name="Verified import preview")).to_have_count(0)
        expect(page.locator("#grid-empty")).to_contain_text("Import the first evidence")
        assert client.post("/api/import-jobs/fixture/cancel").json()["cancelled"]
        assert client.get("/api/import-jobs/fixture/preview").status_code == 404


def switch_case(page, name):
    page.keyboard.press("Escape")
    page.click('.tabs .tab:text-is("Cases")')
    page.locator("#cases-body td", has_text=name).first.dblclick()
    expect(page.locator("#casecombo-label")).to_have_text(name)


@pytest.mark.parametrize("switch_away", [False, True])
def test_late_import_catalogue_never_overwrites_a_newer_view(server, switch_away):
    name = f"Delayed catalogue {switch_away}"
    cid = make_case(server, name)
    if switch_away:
        other = "Second catalogue destination"
        other_id = make_case(server, other)
    with browser_page(server[0], name, wait_rows=False) as page:
        held = []

        def capture(route):
            held.append((route, route.fetch().json()))
            page.evaluate("window.delayedCatalogueReady = true")

        page.route(f"**/api/cases/{cid}?include_headers=false", capture, times=1)
        page.evaluate(
            "() => { window.delayedCatalogue = refreshBackgroundImport(state.openCase.id); }"
        )
        page.wait_for_function("window.delayedCatalogueReady")
        if switch_away:
            switch_case(page, other)
        else:
            assert page.evaluate("refreshBackgroundImport(state.openCase.id)")
        route, original = held.pop()
        route.fulfill(json={**original, "description": "Obsolete catalogue metadata"})
        assert page.evaluate("window.delayedCatalogue") is False
        assert page.evaluate("state.openCase.id") == (other_id if switch_away else cid)
        assert page.evaluate("state.openCase.description") != "Obsolete catalogue metadata"


def test_background_resume_reports_its_outcome_while_another_case_is_importing(server, tmp_path):
    north, south = "North weather log", "South weather log"
    first_id = make_case(server, north)
    second_id = make_case(server, south)
    data = b"Station,Code\nNorth,0007\n"
    secret = "sample-weather-log"
    archive = tmp_path / "weather.zip"
    _archive(archive, "wind.csv", data, secret)
    source = tmp_path / "wind.csv"
    source.write_text("Station,Code\nSouth,0099\n")
    before = {path: _hash(path) for path in (source, archive)}

    with browser_page(server[0], north, wait_rows=False) as page:
        _open(page)
        _path(page, archive)
        page.click("#preview-import")
        expect(page.locator("#ask-note")).to_contain_text("Password required", timeout=30000)
        page.locator('#ask-modal [data-act="ask-cancel"]').click()
        expect(page.locator("#status")).to_contain_text("Import stopped", timeout=30000)
        page.click("#tab-imports")
        hold_complete_job(page)
        page.get_by_role("button", name="Resume import", exact=False).click()
        _answer(page, secret)
        page.wait_for_function("window.completedJob", timeout=30000)
        switch_case(page, south)

        # The second real server job starts while the first one's final poll
        # is still in transit. Keep its confirmation pending until observed.
        held = []

        def hold_start(route):
            held.append((route, route.fetch()))
            page.evaluate("window.secondStarted = true")

        page.route(f"**/api/cases/{second_id}/import-jobs", hold_start, times=1)
        _open(page)
        _upload(page, [source])
        page.click("#preview-import")
        page.wait_for_function("window.secondStarted")
        expect(page.locator("#background-jobs")).to_have_text("Jobs (2)")
        try:
            page.evaluate("window.releasePoll()")
            expect(page.locator("#background-jobs")).to_have_text("Jobs (1)")
            expect(page.locator("#import-progress-case")).to_have_text(f"Case: {south}")
            assert page.evaluate("state.openCase.id") == second_id
        finally:
            route, response = held[0]
            route.fulfill(response=response)
        expect(page.locator("#status")).to_contain_text("1 file(s) imported", timeout=30000)
        assert column_values(page, "Code") == ["0099"]
        assert [(row["name"], row["sha256"]) for row in _files(page, server)] == [
            (source.name, before[source])
        ]
        command(page, "messages")
        expect(page.locator("#messages-list .message").filter(has_text=north)).to_contain_text(
            "Import complete", timeout=3000
        )
        switch_case(page, north)
        assert page.evaluate("state.openCase.id") == first_id
        (analysis,) = _analyses(page, server)
        _grid(page, analysis)
        assert column_values(page, "Code") == ["0007"]
        assert {file["name"]: file["sha256"] for file in _files(page, server)} == {
            archive.name: before[archive],
            "weather.zip!/wind.csv": hashlib.sha256(data).hexdigest(),
        }
    assert {path: _hash(path) for path in before} == before


@pytest.mark.parametrize(
    "failure",
    ["connectionreset", "first-response-lost", "service-unavailable", "preview-unavailable"],
)
def test_interrupted_folder_transfer_can_retry_with_exact_paths_and_no_partial_import(
    empty_page, server, tmp_path, failure
):
    page = empty_page
    folder = tmp_path / "weather-export"
    sources = {}
    for station, code in (("north", "0007"), ("south", "0099")):
        path = folder / station / "readings.csv"
        path.parent.mkdir(parents=True)
        path.write_text(f"Station,Code\n{station},{code}\n")
        sources[station] = (path, code, _hash(path))
    # Let Chromium stream the actual multipart files. Replaying a captured
    # network request through Playwright would omit file-backed body bytes.
    page.evaluate(
        """failure => {
            const send = window.fetch;
            window.folderAttempts = 0;
            let previewFailed = false;
            const unavailable = () => new Response(JSON.stringify({detail: "Temporary interruption"}), {
                status: 503, headers: {"Content-Type": "application/json"},
            });
            window.fetch = async (...args) => {
                const path = new URL(args[0], location.href).pathname;
                if (path.endsWith("/upload-folder")) {
                    const attempt = ++window.folderAttempts;
                    if (failure === "service-unavailable" && attempt === 2) return unavailable();
                    const response = await send(...args);
                    if (attempt === 1) window.firstAcknowledged = await response.clone().json();
                    if (response.ok && ((failure === "connectionreset" && attempt === 2) ||
                            (failure === "first-response-lost" && attempt === 1))) {
                        // Only the acknowledgement is lost. The real server already stored the bytes.
                        throw new TypeError("Failed to fetch");
                    }
                    return response;
                }
                if (path.endsWith("/preview") && failure === "preview-unavailable" && !previewFailed) {
                    previewFailed = true;
                    return unavailable();
                }
                return send(...args);
            };
        }""",
        failure,
    )
    pick_import_source(page, "import-folder")
    page.set_input_files("#folder-input", str(folder))
    expect(page.locator(".preview-bad")).to_be_visible(timeout=15000)
    expect(page.locator("#preview-import")).to_be_disabled()
    first = page.evaluate("window.firstAcknowledged")
    assert _hash(Path(first["path"])) == sources[Path(first["path"]).parent.name][2]
    assert _analyses(page, server) == [] and _files(page, server) == []
    retry = page.get_by_role("button", name="Retry folder upload")
    expect(retry).to_be_visible(timeout=1500)
    retry.click()
    expect(page.locator("#preview-note")).to_contain_text("2 file(s) ready", timeout=15000)
    page.click("#preview-import")
    expect(page.locator("#status")).to_contain_text("2 file(s) imported", timeout=30000)
    result = []
    for analysis in _analyses(page, server):
        _grid(page, analysis)
        result.extend(zip(column_values(page, "Station"), column_values(page, "Code"), strict=True))
    assert sorted(result) == [(station, code) for station, (_, code, _) in sources.items()]
    receipts = _files(page, server)
    assert len(receipts) == 2
    for row in receipts:
        copied = Path(row["path"])
        original, _, sha = sources[copied.parent.name]
        assert copied.parts[-3:] == original.parts[-3:]
        assert _hash(copied) == row["sha256"] == _hash(original) == sha
        assert row["status"] == "complete"
    assert len({row["collection"] for row in receipts}) == 1
    assert page.evaluate("window.folderAttempts") == (
        2 if failure == "preview-unavailable" else 3
    ), "an acknowledged member must not be sent a second time"
    batch = Path(first["root"]).parent
    assert sorted(batch.parent.glob("upload-*")) == [batch]
    assert all(Path(row["path"]).is_relative_to(batch) for row in receipts)


@pytest.mark.parametrize("old_source", ["path", "upload"])
def test_late_previous_case_preview_and_settings_preserve_selected_decoding(
    server, tmp_path, old_source
):
    north = f"Before delayed {old_source}"
    south = f"After delayed {old_source}"
    first_id = make_case(server, north)
    make_case(server, south)
    sources = []
    for case_name, place in (("north", "Bergen"), ("south", "Genève")):
        path = tmp_path / case_name / "station.csv"
        path.parent.mkdir()
        path.write_bytes(f"City;Ref\n{place};0009\n".encode("cp1252"))
        sources.append(path)
    before = {path: _hash(path) for path in sources}
    with browser_page(server[0], north, wait_rows=False) as page:
        # Keep the application promises so assertions run after the old
        # handlers have actually returned, even if they ignore a stale result.
        page.evaluate(
            """() => {
                const settings = fillCsvOptions;
                fillCsvOptions = (...args) => {
                    const load = settings(...args);
                    window.firstSettings ||= load;
                    return load;
                };
            }"""
        )
        held = []

        def hold(route):
            held.append((route, route.fetch()))
            page.evaluate("(count) => window.heldResponses = count", len(held))

        page.route("**/api/settings", hold, times=1)
        if old_source == "path":
            page.route(f"**/api/cases/{first_id}/preview", hold, times=1)
        else:
            page.evaluate(
                """() => {
                    const upload = uploadFilePreview;
                    uploadFilePreview = async (...args) => {
                        const payload = await upload(...args);
                        window.firstUpload = payload;
                        await new Promise(resolve => { window.releaseUpload = resolve; });
                        return payload;
                    };
                }"""
            )
        _open(page)
        page.wait_for_function("window.heldResponses === 1")
        if old_source == "path":
            page.fill("#preview-server", str(sources[0]))
            page.click('[data-act="preview-path"]')
            page.wait_for_function("window.heldResponses === 2")
        else:
            page.set_input_files("#preview-input", sources[0])
            page.wait_for_function("window.firstUpload")
            assert _hash(Path(page.evaluate("window.firstUpload.path"))) == before[sources[0]]
        switch_case(page, south)
        _open(page)
        page.select_option("#preview-delimiter", ";")
        page.select_option("#preview-encoding", "cp1252")
        _path(page, sources[1])
        expect(page.locator(".preview-sample")).to_contain_text("Genève")
        if old_source == "upload":
            page.evaluate("window.releaseUpload()")
        for route, response in reversed(held):
            route.fulfill(response=response)
        page.evaluate("window.firstSettings")
        expect(page.locator("#preview-encoding")).to_have_value("cp1252", timeout=1000)
        expect(page.locator("#preview-delimiter")).to_have_value(";")
        expect(page.locator(".preview-card")).to_have_count(1)
        page.click("#preview-import")
        expect(page.locator("#status")).to_contain_text("1 file(s) imported", timeout=30000)
        assert column_values(page, "City") == ["Genève"] and column_values(page, "Ref") == ["0009"]
        assert [(row["name"], row["sha256"]) for row in _files(page, server)] == [
            (sources[1].name, before[sources[1]])
        ]
        switch_case(page, north)
        assert _files(page, server) == [] and _analyses(page, server) == []
    assert {path: _hash(path) for path in sources} == before


def test_sparse_mbr_slot_identity_in_browser_preview_and_collection(empty_page, tmp_path):
    from tests.core.test_disk import LOG, fat_image, two_partition_image

    page = empty_page
    volume = fat_image(tmp_path / "volume.img").read_bytes()
    disk = two_partition_image(tmp_path / "sparse.img", (volume, volume))
    # Keep only the second volume's descriptor, in the third MBR slot.
    with disk.open("r+b") as output:
        output.seek(462)
        entry = output.read(16)
        output.seek(446)
        output.write(bytes(32) + entry)
    before = _hash(disk)
    pick_import_source(page, "disk-open")
    page.click("#disk-browse")
    page.fill("#image-source", str(disk))
    page.click("#image-open")
    expect(page.locator("#image-partition")).to_have_value("3", timeout=15000)
    explorer = page.get_by_role("tabpanel", name="Disk explorer")
    explorer.get_by_role("button", name="VAR/", exact=True).dblclick()
    explorer.get_by_role("button", name="LOG/", exact=True).dblclick()
    row = explorer.locator("#image-entries tr[data-image-entry]", has_text="AUTH.LOG")
    row.get_by_role("button", name="Preview", exact=True).click()
    expect(page.locator("#image-preview")).to_contain_text(LOG.decode().strip())
    with page.expect_response("**/disk-images/*/files") as captured:
        row.get_by_role("button", name="Collect", exact=True).click()
    receipt = captured.value.json()
    assert (receipt["partition"], receipt["file"], receipt["sha256"]) == (
        3,
        "/VAR/LOG/AUTH.LOG",
        hashlib.sha256(LOG).hexdigest(),
    )
    with page.expect_download() as downloaded:
        explorer.get_by_role("link", name="Download case copy").click()
    assert Path(downloaded.value.path()).read_bytes() == LOG
    assert _hash(disk) == before


def test_uploads_with_matching_original_names_keep_both_identities(empty_page, server, tmp_path):
    page = empty_page
    paths = []
    for location, value in (("upland", "0004"), ("coast", "0008")):
        path = tmp_path / location / "readings.csv"
        path.parent.mkdir()
        path.write_text(f"Station,Code\n{location},{value}\n")
        paths.append(path)
    before = {path: _hash(path) for path in paths}
    _open(page)
    _upload(page, paths)
    page.click("#preview-import")
    expect(page.locator("#status")).to_contain_text("2 file(s) imported", timeout=30000)
    receipts = _files(page, server)
    assert sorted(row["name"] for row in receipts) == ["readings.csv", "readings.csv"]
    assert sorted(row["sha256"] for row in receipts) == sorted(before.values())
    assert len({row["path"] for row in receipts}) == 2
    assert all(_hash(Path(row["path"])) == row["sha256"] for row in receipts)
    values = []
    for analysis in _analyses(page, server):
        _grid(page, analysis)
        values.extend(zip(column_values(page, "Station"), column_values(page, "Code")))
    assert sorted(values) == [("coast", "0008"), ("upland", "0004")]
    assert {path: _hash(path) for path in paths} == before


def wal_capture(folder, station):
    import shutil
    import sqlite3

    folder.mkdir()
    main = folder / "readings.sqlite"
    wal = folder / "readings.sqlite-wal"
    live = folder / "working.sqlite"
    with sqlite3.connect(live) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE readings (Station TEXT, Code TEXT)")
        db.execute("INSERT INTO readings VALUES (?, '0001')", (station,))
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("INSERT INTO readings VALUES (?, '0002')", (station,))
        db.commit()
        shutil.copyfile(live, main)
        shutil.copyfile(Path(str(live) + "-wal"), wal)
    return main, wal


def test_two_upload_selections_keep_same_named_sqlite_files_with_their_own_wals(
    empty_page, server, tmp_path
):
    page = empty_page
    expected = {}
    seen_values = []
    for station in ("North", "South"):
        main, wal = wal_capture(tmp_path / station, station)
        expected[station] = {p.name: _hash(p) for p in (main, wal)}
        _open(page)
        _upload(page, [main, wal])
        paths = page.evaluate("previewState.items.map(item => item.payload?.path)")
        assert all(paths) and Path(paths[0]).parent == Path(paths[1]).parent, (
            "the selected primary and its WAL must be staged together"
        )
        page.click("#preview-import")
        expect(page.locator("#background-jobs")).to_be_hidden(timeout=30000)
        page.wait_for_function(
            "(n) => state.openCase.analyses.length >= n && rowsRequest === null",
            arg=len(expected),
            timeout=30000,
        )
        for path in (main, wal):
            assert _hash(path) == expected[station][path.name]
    receipts = _files(page, server)
    assert sorted((r["name"], r["status"]) for r in receipts) == [
        ("readings.sqlite", "complete"),
        ("readings.sqlite", "complete"),
        ("readings.sqlite-wal", "companion"),
        ("readings.sqlite-wal", "companion"),
    ]
    assert all(_hash(Path(r["path"])) == r["sha256"] for r in receipts)
    primary = [r for r in receipts if r["name"] == "readings.sqlite"]
    assert len(primary) == 2
    roots = set()
    for row in primary:
        source = Path(row["path"])
        roots.add(source.parent)
        hashes = {path.name: _hash(path) for path in (source, Path(str(source) + "-wal"))}
        assert row["sha256"] == hashes["readings.sqlite"]
        assert hashes in expected.values()
    assert len(roots) == 2
    for analysis in _analyses(page, server):
        _grid(page, analysis)
        seen_values.extend(zip(column_values(page, "Station"), column_values(page, "Code")))
    assert sorted(seen_values) == [
        (station, code) for station in expected for code in ("0001", "0002")
    ]


def test_ambiguous_primary_and_companion_selection_requests_separate_acquisitions(
    empty_page, server, tmp_path
):
    page = empty_page
    north, north_wal = wal_capture(tmp_path / "North", "North")
    south, south_wal = wal_capture(tmp_path / "South", "South")
    paths = (north, north_wal, south, south_wal)
    before = {path: _hash(path) for path in paths}
    _open(page)
    page.set_input_files("#preview-input", paths)
    expect(page.locator("#preview-note")).to_contain_text("Choose each acquisition separately")
    expect(page.locator("#preview-import")).to_be_disabled()
    assert _files(page, server) == [] and _analyses(page, server) == []
    assert {path: _hash(path) for path in paths} == before
