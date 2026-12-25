"""Real disk exploration/import and bounded recovery across the GUI controls."""

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from _browser import browser_page, requires_posix_host_store
from conftest import make_case
from playwright.sync_api import expect
from test_browser_import_audit import _grid

from tests.core.test_import_audit_disk_native import blank_image, native

MIB = 1024**2
AUTH = (
    b"2026-12-20T08:01:02Z lab-01 sshd[51]: Accepted publickey for carole from 192.0.2.31 port 2231 ssh2\n"
    b"2026-12-20T09:02:03Z lab-01 sshd[52]: Accepted publickey for david from 192.0.2.32 port 2232 ssh2\n"
)
ROTATED = b"2026-12-19T07:02:03Z lab-02 sshd[53]: Accepted publickey for erin from 192.0.2.33 port 2233 ssh2\n"


def _digest(content):
    return hashlib.sha256(content).hexdigest()


def _native_explorer_fixture(tmp_path, image):
    tree = tmp_path / "tree"
    logs = tree / "var/log"
    logs.mkdir(parents=True)
    (logs / "auth.log").write_bytes(AUTH)
    (logs / "auth.log.1").write_bytes(ROTATED)
    (tree / "notes").mkdir()
    (tree / "notes/readme.txt").write_bytes(b"ordinary notes")
    records = [
        ("a-small.txt", b"small", "2024-03-01T00:00:00+00:00", "2023-02-01T00:00:00+00:00"),
        (
            "m-medium.txt",
            b"medium record",
            "2022-01-02T00:00:00+00:00",
            "2025-03-01T00:00:00+00:00",
        ),
        ("z-large.txt", b"L" * 37, "2023-02-01T00:00:00+00:00", "2024-01-01T00:00:00+00:00"),
    ]
    for name, data, _created, _modified in records:
        (tree / name).write_bytes(data)
    blank_image(image, 8 * MIB)
    native("mke2fs", "-q", "-F", "-t", "ext4", "-I", 256, "-d", tree, image)
    for name, _data, created, modified in records:
        for field, stamp in (("crtime", created), ("mtime", modified)):
            value = int(datetime.fromisoformat(stamp).timestamp())
            native("debugfs", "-w", "-R", f"set_inode_field /{name} {field} @{value}", image)
            native("debugfs", "-w", "-R", f"set_inode_field /{name} {field}_extra 0", image)
    image.chmod(0o444)
    return records


def _sorted_root(page, explorer, field, expected):
    def matching(response):
        query = parse_qs(urlsplit(response.url).query)
        return (
            response.request.method == "GET"
            and urlsplit(response.url).path.endswith("/files")
            and query.get("path") == ["/"]
            and query.get("sort") == [field]
        )

    with page.expect_response(matching) as received:
        explorer.locator(f'[data-image-sort="{field}"]').click()
    response = received.value
    assert response.ok, response.text()
    files = explorer.locator('#image-entries tr[data-image-kind="file"] td:first-child')
    expect(files).to_have_text(expected)
    return response.json()


def test_native_image_sort_filter_tree_then_analyse_preserves_rows_and_provenance(server, tmp_path):
    name = "Disk controls native ext4 to import"
    identifier = make_case(server, name)
    image = server[2] / identifier / "controls-ext4.raw"
    records = _native_explorer_fixture(tmp_path, image)
    original = _digest(image.read_bytes())
    with browser_page(server[0], name, wait_rows=False) as page:
        page.get_by_role("tab", name="Disk explorer", exact=True).click()
        explorer = page.get_by_role("tabpanel", name="Disk explorer", exact=True)
        explorer.get_by_label("Image on Host", exact=True).fill(str(image))
        with page.expect_response(
            lambda response: response.url.endswith("/disk-images")
            and response.request.method == "POST"
        ) as opened:
            explorer.get_by_role("button", name="Open image", exact=True).click()
        assert opened.value.ok, opened.value.text()
        expect(explorer.locator("#image-entries tr")).to_have_count(6, timeout=30000)
        expect(explorer.locator("#image-partition")).to_have_value("1")

        _sorted_root(page, explorer, "kind", ["a-small.txt", "m-medium.txt", "z-large.txt"])
        expect(explorer.locator('[data-image-sort="kind"]').locator("..")).to_have_attribute(
            "aria-sort", "ascending"
        )
        _sorted_root(page, explorer, "kind", ["z-large.txt", "m-medium.txt", "a-small.txt"])
        expect(explorer.locator("#image-entries tr").first.locator("td").nth(1)).to_have_text(
            "directory"
        )
        _sorted_root(page, explorer, "size", ["a-small.txt", "m-medium.txt", "z-large.txt"])
        _sorted_root(page, explorer, "size", ["z-large.txt", "m-medium.txt", "a-small.txt"])
        created = _sorted_root(
            page, explorer, "created", ["m-medium.txt", "z-large.txt", "a-small.txt"]
        )
        assert {
            entry["name"]: entry["created"]
            for entry in created["entries"]
            if entry["kind"] == "file"
        } == {name: created for name, _data, created, _modified in records}
        modified = _sorted_root(
            page, explorer, "modified", ["a-small.txt", "z-large.txt", "m-medium.txt"]
        )
        assert {
            entry["name"]: entry["modified"]
            for entry in modified["entries"]
            if entry["kind"] == "file"
        } == {name: modified for name, _data, _created, modified in records}

        kind = explorer.get_by_role("combobox", name="Entry type", exact=True)
        kind.select_option("file")
        expect(explorer.locator("#image-entries tr")).to_have_count(3)
        explorer.get_by_role("searchbox", name="Filter this folder by name", exact=True).fill(
            "MEDIUM"
        )
        expect(explorer.locator("#image-entries tr td:first-child")).to_have_text(["m-medium.txt"])
        explorer.get_by_role("searchbox", name="Filter this folder by name", exact=True).fill("")
        expect(explorer.locator("#image-entries tr")).to_have_count(3)
        kind.select_option("directory")
        expect(explorer.locator("#image-entries tr")).to_have_count(3)
        expect(explorer.locator('#image-entries tr[data-image-kind="file"]')).to_have_count(0)
        kind.select_option("")
        expect(explorer.locator("#image-entries tr")).to_have_count(6)
        folders = explorer.get_by_role("navigation", name="Image folders", exact=True)
        explorer.get_by_role("button", name="Folders", exact=True).click()
        expect(folders).to_be_hidden()
        expect(explorer.locator("#image-tree-toggle")).to_have_attribute("aria-expanded", "false")
        expect(explorer.locator("#image-entries tr")).to_have_count(6)
        explorer.get_by_role("button", name="Folders", exact=True).click()
        expect(folders).to_be_visible()
        folders.locator('[data-disk-folder="/var"]').click()
        folders.locator('[data-disk-folder="/var/log"]').click()
        expect(explorer.locator("#image-entries tr")).to_have_count(2)
        row = explorer.locator("#image-entries tr", has=page.get_by_text("auth.log", exact=True))
        row.get_by_role("button", name="Preview", exact=True).click()
        expect(explorer.locator("#image-preview")).to_have_text(AUTH.decode())
        row.get_by_role("button", name="Collect", exact=True).click()
        expect(explorer.locator("#image-file-status")).to_contain_text(_digest(AUTH))
        with page.expect_download() as downloaded:
            explorer.get_by_role("link", name="Download case copy", exact=True).click()
        assert Path(downloaded.value.path()).read_bytes() == AUTH

        page.route(
            "**/api/import-capacity",
            lambda route: route.fulfill(
                json={"max_threads": 2, "recommended_threads": 2, "cpu_threads": 2}
            ),
        )
        explorer.get_by_role("button", name="Analyse image…", exact=True).click()
        expect(page.locator("#disk-source")).to_have_value(str(image))
        expect(page.locator("#disk-source")).to_have_attribute("readonly", "")
        expect(page.locator("#disk-kind")).to_have_value("image")
        expect(page.locator("#disk-kind")).to_be_disabled()
        threads = page.locator("#disk-threads")
        expect(threads).to_be_enabled()
        expect(threads).to_have_value("2")
        threads.focus()
        threads.press("Home")
        expect(threads).to_have_value("1")
        with page.expect_request(
            lambda request: request.url.endswith("/disk-jobs") and request.method == "POST"
        ) as started:
            page.get_by_role("button", name="Start the analysis", exact=True).click()
        assert started.value.post_data_json["parsing_threads"] == 1
        assert started.value.post_data_json["kind"] == "image"
        expect(page.locator("#status")).to_contain_text("2 analysis(es) added", timeout=30000)
        page.get_by_role("tab", name="Analyses", exact=True).click()
        case_url = f"{server[0]}/api/cases/{identifier}"
        analyses = httpx.get(case_url, timeout=30).raise_for_status().json()["analyses"]
        assert len(analyses) == 2
        expected = {
            _digest(AUTH): (["carole", "david"], ["192.0.2.31", "192.0.2.32"], ["2231", "2232"]),
            _digest(ROTATED): (["erin"], ["192.0.2.33"], ["2233"]),
        }
        assert {analysis["source_info"]["sha256"] for analysis in analyses} == set(expected)
        for analysis in analyses:
            users, addresses, ports = expected[analysis["source_info"]["sha256"]]
            _grid(page, analysis)
            expect(page.locator("#body tr[data-row]")).to_have_count(len(users))
            # The wide Linux grid virtualizes horizontal columns. Selecting a
            # row loads its complete fields into the visible inspector.
            for index, (user, address, port) in enumerate(zip(users, addresses, ports)):
                page.locator("#body tr[data-row]").nth(index).locator("td[data-cell]").first.click()
                for field, value in (
                    ("User", user),
                    ("Remote address", address),
                    ("Remote port", port),
                ):
                    detail = page.locator("#details tr").filter(
                        has=page.get_by_text(field, exact=True)
                    )
                    expect(detail.locator("td").nth(1)).to_have_text(value)
        files = (
            httpx.get(case_url + "/collection-files", timeout=30).raise_for_status().json()["files"]
        )
        assert len(files) == 2
        assert {entry["sha256"] for entry in files} == set(expected)
        assert all(entry["status"] == "complete" for entry in files)
        assert {Path(entry["path"]).name for entry in files} == {"auth.log", "auth.log.1"}
        assert all("partition-1/var/log/" in entry["path"] for entry in files)
        assert _digest(image.read_bytes()) == original


@requires_posix_host_store
def test_recovery_mib_budgets_survive_jobs_paging_previews_and_exact_downloads(server):
    name = "Recovery GUI byte budgets and second page"
    identifier = make_case(server, name)
    small = [f"%PDF-1.7\nsmall-{index:03d}\n%%EOF".encode() for index in range(100)]
    large_a = b"%PDF-1.7\noversized-alpha\n" + b"A" * (MIB + 97) + b"\n%%EOF"
    large_b = b"%PDF-1.7\noversized-beta\n" + b"B" * (MIB + 131) + b"\n%%EOF"
    candidates = [*small, large_a, large_b, b"%PDF-1.7\nafter-budget\n%%EOF"]
    offsets = []
    content = bytearray(b"\0" * 4096)
    for candidate in candidates:
        offsets.append(len(content))
        content.extend(candidate + b"\0")
    source = server[2] / identifier / "budget-candidates.raw"
    source.write_bytes(content)
    original = _digest(content)
    expected_a = large_a[:MIB]
    expected_b = large_b[: MIB - sum(map(len, small))]
    held = []

    with browser_page(server[0], name, wait_rows=False) as page:
        # Forward the first real poll unchanged after the user opens Jobs. This
        # controls network timing only; the engine, receipt and API remain real.
        page.route("**/api/tasks/*", lambda route: held.append(route), times=1)
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        view.get_by_label("Image on Host", exact=True).fill(str(source))
        view.get_by_role("radio", name="Find by file type", exact=True).check()
        expect(view.get_by_role("button", name="Start recovery", exact=True)).to_be_enabled()
        for checkbox in view.locator("[data-recovery-family]").all():
            checkbox.uncheck()
        documents = view.locator('.recovery-format-family:has([data-recovery-family="documents"])')
        documents.locator('[data-recovery-family="documents"]').check()
        documents.locator("details > summary").click()
        documents.locator('[data-recovery-format][value="rtf"]').uncheck()
        view.locator("#recovery-options > summary").click()
        view.locator("#recovery-limits > summary").click()
        view.get_by_label("Maximum files", exact=True).fill("150")
        view.get_by_label("Maximum file size (MiB)", exact=True).fill("1")
        view.get_by_label("Maximum total size (MiB)", exact=True).fill("2")
        view.get_by_role("button", name="Start recovery", exact=True).click()
        deadline = time.monotonic() + 10
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        assert held
        try:
            page.get_by_role("button", name="Keep running in background", exact=True).click()
            view.get_by_role("button", name="Jobs", exact=True).click()
            expect(page.locator("#jobs-modal")).to_be_visible()
            job = page.locator("#background-job-list button", has_text="Carve file candidates")
            expect(job).to_have_count(1)
            job.click()
            expect(page.locator("#import-progress-modal")).to_be_visible()
        finally:
            held[0].continue_()

        expect(view.locator("#recovery-entries tr")).to_have_count(100, timeout=20000)
        expect(view.locator("#recovery-run-summary")).to_contain_text("limited")
        expect(view.locator("#recovery-range")).to_have_text("1–100 / 102")
        view.get_by_role("button", name="Next recovery page", exact=True).click()
        expect(view.locator("#recovery-entries tr")).to_have_count(2)
        expect(view.locator("#recovery-range")).to_have_text("101–102 / 102")
        view.locator("#recovery-entries .recovery-file").first.click()
        expect(view.locator("#recovery-file-state")).to_contain_text("Partial file")
        view.get_by_role("tab", name="Text", exact=True).click()
        expect(view.locator("#recovery-preview-text")).to_contain_text("oversized-alpha")
        expect(view.locator("#recovery-preview-status")).to_contain_text("truncated")
        view.get_by_role("tab", name="Hex", exact=True).click()
        expect(view.locator("#recovery-preview-hex")).to_contain_text("25 50 44 46 2d 31 2e 37")
        view.get_by_role("tab", name="Preview", exact=True).click()
        expect(view.locator("#recovery-preview-placeholder")).to_be_visible()
        expect(view.locator("#recovery-image-preview")).to_be_hidden()
        view.get_by_role("tab", name="Details", exact=True).click()
        expect(view.locator("#recovery-provenance")).to_contain_text(_digest(expected_a))
        expect(view.locator("#recovery-provenance")).to_contain_text(str(offsets[100]))
        with page.expect_download() as downloaded:
            view.get_by_role("button", name="Download selected file", exact=True).click()
        assert Path(downloaded.value.path()).read_bytes() == expected_a
        view.locator("#recovery-entries .recovery-file").nth(1).click()
        expect(view.locator("#recovery-provenance")).to_contain_text(_digest(expected_b))
        with page.expect_download() as downloaded:
            view.get_by_role("button", name="Download selected file", exact=True).click()
        assert Path(downloaded.value.path()).read_bytes() == expected_b
        view.get_by_role("button", name="Previous recovery page", exact=True).click()
        expect(view.locator("#recovery-entries tr")).to_have_count(100)
        expect(view.locator("#recovery-selection")).to_be_hidden()
        expect(view.locator("#recovery-range")).to_have_text("1–100 / 102")
        view.locator("#recovery-entries .recovery-file").first.click()
        with page.expect_download() as downloaded:
            view.get_by_role("button", name="Download selected file", exact=True).click()
        assert Path(downloaded.value.path()).read_bytes() == small[0]
        with page.expect_download() as downloaded:
            view.get_by_role("button", name="Download JSON manifest", exact=True).click()
        manifest = json.loads(Path(downloaded.value.path()).read_text())
        expected = [*small, expected_a, expected_b]
        assert manifest["status"] == "limited"
        assert manifest["source"]["path"] == str(source)
        assert manifest["source"]["segments"][0]["sha256"] == original
        assert manifest["requested"]["max_file_bytes"] == MIB
        assert manifest["requested"]["max_total_bytes"] == 2 * MIB
        assert manifest["requested"]["formats"] == ["pdf"]
        assert len(manifest["files"]) == 102
        assert [entry["offset"] for entry in manifest["files"]] == offsets[:102]
        assert [entry["sha256"] for entry in manifest["files"]] == list(map(_digest, expected))
        assert [entry["size"] for entry in manifest["files"]] == list(map(len, expected))
        assert [entry["status"] for entry in manifest["files"]] == ["candidate"] * 100 + [
            "partial",
            "partial",
        ]
        assert sum(entry["size"] for entry in manifest["files"]) == 2 * MIB
        assert _digest(source.read_bytes()) == original
