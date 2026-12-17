"""The memory workspace attaches one explicitly chosen archive member."""

import os
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")


def archive_bytes():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("windows/first.raw", b"first capture")
        archive.writestr("linux/second.raw", b"second capture")
    return stream.getvalue()


def add_archive(page, filename, content):
    page.get_by_role("button", name="Import evidence", exact=True).click()
    page.get_by_role("button", name="Analyse a memory image…", exact=True).click()
    dialog = page.get_by_role("dialog", name="Add memory image")
    dialog.get_by_label("Memory image file").set_input_files(
        {"name": filename, "mimeType": "application/zip", "buffer": content}
    )
    dialog.get_by_role("button", name="Add image", exact=True).click()
    return page.get_by_role("dialog", name="Choose a memory image from archive")


def test_archive_import_attaches_only_the_chosen_member_and_opens_its_native_grid(server):
    name = "Memory archive workspace"
    case = make_case(server, name, "Hostname,Account\nWK-03,analyst\n")
    base = f"{server[0]}/api/cases/{case}"
    httpx.post(
        f"{base}/upload",
        files={"file": ("processes.csv", "PID,Image\n4,System\n20,archive-worker\n", "text/csv")},
    ).raise_for_status()
    analyses = httpx.get(base).raise_for_status().json()["analyses"]
    grid = next(item for item in analyses if item["label"] == "processes.csv")
    archive = archive_bytes()
    digest = sha256(archive).hexdigest()
    bodies = []
    extracted = []

    def members(route):
        source_id = route.request.url.rsplit("/", 2)[1]
        if route.request.method == "GET":
            route.fulfill(
                json={
                    "source_id": source_id,
                    "format": "zip",
                    "members": [
                        {"id": "first", "name": "windows/first.raw", "size": 13, "index": 0},
                        {"id": "second", "name": "linux/second.raw", "size": 14, "index": 1},
                    ],
                }
            )
            return
        bodies.append(route.request.post_data_json)
        image = {
            "id": "extracted",
            "name": "second.raw",
            "size": 14,
            "sha256": sha256(b"second capture").hexdigest(),
            "os": "linux",
            "archive": {
                "id": source_id,
                "sha256": digest,
                "member": "linux/second.raw",
                "index": 1,
                "format": "zip",
            },
        }
        extracted.append(image)
        route.fulfill(status=201, json=image)

    def memory(route):
        payload = route.fetch().json()
        payload["sources"].extend(extracted)
        if extracted:
            payload["runs"].append(
                {
                    "id": "completed",
                    "source_id": "extracted",
                    "operation": "plugins",
                    "status": "complete",
                    "files": [],
                    "results": [
                        {
                            "plugin_id": "linux.pslist.PsList",
                            "title": "Archive process list",
                            "status": "complete",
                            "row_count": 2,
                            "analysis_index": grid["index"],
                            "recorded_path": grid["recorded_path"],
                        }
                    ],
                }
            )
        route.fulfill(json=payload)

    with browser_page(server[0], name, width=600) as page:
        page.route(
            f"{base}/import-destinations",
            lambda route: route.fulfill(
                json=[
                    {"id": "", "name": "Case storage", "available": True},
                    {"id": "external", "name": "Evidence drive", "available": True},
                ]
            ),
        )
        page.route(f"{base}/memory/sources/*/members", members)
        page.route(f"{base}/memory", memory)
        chooser = add_archive(page, "captures.ZIP", archive)
        expect(chooser).to_contain_text(digest)
        expect(chooser).to_contain_text("original archive")
        submit = chooser.get_by_role("button", name="Import selected image", exact=True)
        expect(submit).to_be_disabled()
        member = chooser.get_by_label("Archive member", exact=True)
        expect(member).to_be_focused()
        member.select_option("second")
        expect(chooser).to_contain_text("14 bytes")
        chooser.get_by_label("Image operating system", exact=True).select_option("linux")
        chooser.get_by_label("Image storage destination", exact=True).select_option("external")
        submit.click()
        assert bodies == [{"member_id": "second", "os": "linux", "destination": "external"}]
        expect(chooser).not_to_be_visible()
        expect(page.get_by_label("Image", exact=True)).to_have_value("extracted")
        expect(page.locator("#memory-source-meta")).to_contain_text("linux/second.raw")
        sources = httpx.get(f"{base}/memory").raise_for_status().json()["sources"]
        assert [(source["name"], source["sha256"]) for source in sources] == [
            ("captures.ZIP", digest)
        ]
        page.get_by_role("button", name="Open Archive process list", exact=True).click()
        expect(page.locator("#body")).to_contain_text("archive-worker")


def test_archive_errors_preserve_the_source_and_allow_retrying_member_import(server):
    name = "Memory archive diagnostics"
    case = make_case(server, name, "Hostname\nWK-04\n")
    base = f"{server[0]}/api/cases/{case}/memory"
    calls = []

    def members(route):
        calls.append(route.request.method)
        if calls == ["GET"]:
            route.fulfill(status=400, json={"detail": "The archive could not be opened."})
        elif route.request.method == "GET":
            route.fulfill(
                json={
                    "source_id": route.request.url.rsplit("/", 2)[1],
                    "format": "zip",
                    "members": [
                        {"id": "first", "name": "windows/first.raw", "size": 13, "index": 0}
                    ],
                }
            )
        else:
            route.fulfill(
                status=400, json={"detail": "The destination does not have enough free space."}
            )

    with browser_page(server[0], name) as page:
        page.route(f"{base}/sources/*/members", members)
        chooser = add_archive(page, "evidence.zip", archive_bytes())
        expect(chooser.get_by_role("status")).to_have_text("The archive could not be opened.")
        page.keyboard.press("Escape")
        expect(chooser).not_to_be_visible()
        expect(page.get_by_label("Image", exact=True).locator("option:checked")).to_contain_text(
            "evidence.zip"
        )
        expect(page.get_by_role("button", name="Run analysis…", exact=True)).to_be_disabled()
        browse = page.get_by_role("button", name="Browse archive…", exact=True)
        menu = page.locator("#memory-image-menu > summary")
        expect(menu).to_be_focused()
        menu.click()
        browse.click()
        chooser.get_by_label("Archive member", exact=True).select_option("first")
        submit = chooser.get_by_role("button", name="Import selected image", exact=True)
        submit.click()
        expect(chooser.get_by_role("status")).to_have_text(
            "The destination does not have enough free space."
        )
        expect(chooser.get_by_label("Archive member", exact=True)).to_have_value("first")
        expect(submit).to_be_enabled()
        assert calls == ["GET", "GET", "POST"]


def test_closing_archive_chooser_aborts_its_pending_read_and_allows_retry(server):
    name = "Memory archive read cancellation"
    make_case(server, name, "Hostname\nWK-06\n")

    with browser_page(server[0], name) as page:
        page.evaluate(
            """() => {
                const fetchArchive = window.fetch.bind(window);
                window.archiveRead = "pending";
                window.fetch = (input, options) => {
                    if (!String(input).endsWith("/members") || window.archiveRead !== "pending") {
                        return fetchArchive(input, options);
                    }
                    window.archiveRead = "reading";
                    return new Promise((_, reject) => options?.signal?.addEventListener("abort", () => {
                        window.archiveRead = "aborted";
                        reject(new DOMException("Archive read aborted", "AbortError"));
                    }, { once: true }));
                };
            }"""
        )
        chooser = add_archive(page, "captures.zip", archive_bytes())
        page.wait_for_function("window.archiveRead === 'reading'")
        page.keyboard.press("Escape")
        expect(chooser).not_to_be_visible()
        assert page.evaluate("window.archiveRead") == "aborted"

        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="Browse archive…", exact=True).click()
        chooser.get_by_label("Archive member", exact=True).select_option(label="linux/second.raw")
        expect(chooser.get_by_role("button", name="Import selected image")).to_be_enabled()


def test_archive_without_a_recognized_extension_uses_the_real_case_routes(server):
    name = "Memory archive inspection"
    case = make_case(server, name, "Hostname\nWK-05\n")
    endpoint = f"{server[0]}/api/cases/{case}/memory"
    archive = archive_bytes()

    with browser_page(server[0], name) as page:
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Add image…", exact=True).click()
        dialog = page.get_by_role("dialog", name="Add memory image")
        dialog.get_by_label("Memory image file").set_input_files(
            {"name": "captures.bundle", "mimeType": "application/octet-stream", "buffer": archive}
        )
        dialog.get_by_role("checkbox", name="Browse as archive", exact=True).check()
        dialog.get_by_role("button", name="Add image", exact=True).click()
        chooser = page.get_by_role("dialog", name="Choose a memory image from archive")
        chooser.get_by_label("Archive member", exact=True).select_option(
            label="linux/second.raw", timeout=5000
        )
        chooser.get_by_label("Image operating system", exact=True).select_option("linux")
        chooser.get_by_role("button", name="Import selected image", exact=True).click()
        expect(chooser).not_to_be_visible()
        expect(page.get_by_label("Image", exact=True).locator("option:checked")).to_have_text(
            "second.raw"
        )
        expect(page.locator("#memory-source-meta")).to_contain_text("linux/second.raw")

    original, image = sorted(
        httpx.get(endpoint).raise_for_status().json()["sources"], key=lambda source: source["name"]
    )
    assert original["sha256"] == sha256(archive).hexdigest()
    assert image["sha256"] == sha256(b"second capture").hexdigest()
    assert image["os"] == "linux"
    assert image["archive"]["id"] == original["id"]
    assert image["archive"]["sha256"] == original["sha256"]
