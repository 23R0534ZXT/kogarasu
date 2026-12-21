"""The recovery workspace exposes sources, file kinds and an inert graphical inspector."""

import json
import os
import re
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from _browser import browser_page, requires_posix_host_store
from conftest import make_case
from PIL import Image
from playwright.sync_api import expect

_IMAGE_PREVIEW = "img#recovery-image-preview, #recovery-image-preview img"


def _catalogue(runs=None, images=None):
    return {
        "capabilities": {
            "available": True,
            "engine": "Sleuth Kit",
            "formats": ["png", "jpeg", "pdf"],
        },
        "runs": runs or [],
        "images": images or [],
    }


def _open_recovery(page):
    page.get_by_role("tab", name="Files & recovery", exact=True).click(timeout=5000)
    return page.get_by_role("tabpanel", name="Files & recovery", exact=True)


def _run(identifier):
    return {
        "id": identifier,
        "operation": "carve",
        "status": "complete",
        "created": "2026-12-20T10:00:00Z",
        "source": {"path": "/evidence/disk.raw", "segments": []},
        "files": 3,
    }


def _file(identifier, name, kind):
    return {
        "id": identifier,
        "name": name,
        "kind": kind,
        "path": f"files/{identifier}",
        "method": "carve",
        "status": "candidate",
        "size": 31,
        "sha256": "a" * 64,
        "offset": 4096,
    }


def test_recovery_source_chooser_methods_and_advanced_controls(server):
    name = "Recovery visual source chooser"
    case = make_case(server, name, "Host\nWK-11\n")
    endpoint = f"{server[0]}/api/cases/{case}/recovery"
    images = [
        {"name": "Workstation disk.E01", "source": "/evidence/workstation.E01"},
        {"name": "USB image.raw", "source": "/evidence/usb.raw"},
    ]
    submitted = []
    with browser_page(server[0], name, wait_rows=False) as page:
        page.route(endpoint, lambda route: route.fulfill(json=_catalogue(images=images)))

        def start(route):
            submitted.append(route.request.post_data_json)
            route.fulfill(json={"job": "visual-recovery-job"})

        page.route(f"{server[0]}/api/cases/{case}/tasks", start)
        page.route(
            f"{server[0]}/api/tasks/visual-recovery-job",
            lambda route: route.fulfill(json={"status": "complete", "result": _run("new-run")}),
        )
        view = _open_recovery(page)
        chooser = view.locator("#recovery-source-list")
        expect(chooser).to_be_visible()
        expect(chooser).to_have_attribute("aria-label", "Case images")
        expect(chooser).to_contain_text("Workstation disk.E01")
        expect(chooser).to_contain_text("USB image.raw")
        chooser.select_option("/evidence/usb.raw")
        expect(view.locator("#recovery-source")).to_have_value("/evidence/usb.raw")
        manual = view.locator("#recovery-manual-source")
        expect(manual).not_to_have_attribute("open", "")
        manual.locator("summary").click()
        view.get_by_label("Image on Host", exact=True).fill("/evidence/manual.raw")
        deleted = view.get_by_role("radio", name="Recover deleted files", exact=True)
        carve = view.get_by_role("radio", name="Find by file type", exact=True)
        expect(deleted).to_be_checked()
        carve.check()
        expect(view.locator("#recovery-operation")).to_have_value("carve")
        expect(view.locator("#recovery-operation")).to_have_attribute("type", "hidden")
        expect(view.get_by_text("may include present files", exact=False)).to_be_visible()
        expect(view.locator("#recovery-formats")).to_be_visible()
        deleted.check()
        expect(view.locator("#recovery-operation")).to_have_value("deleted")
        expect(view.get_by_label("Partition sector offset", exact=True)).not_to_be_visible()
        view.locator("#recovery-options > summary").click()
        expect(view.locator("#recovery-options > summary")).to_have_text("Advanced options")
        expect(view.locator("#recovery-options #recovery-geometry")).to_have_count(1)
        view.locator("#recovery-geometry > summary").click()
        view.get_by_label("Sector size", exact=True).select_option("4096")
        view.get_by_label("Partition sector offset", exact=True).fill("2048")
        view.locator("#recovery-options #recovery-limits > summary").click()
        view.get_by_label("Maximum files", exact=True).fill("12")
        view.get_by_role("button", name="Start recovery", exact=True).click()
        expect(view.locator("#recovery-status")).not_to_have_text(
            "Recovery is running. Use Jobs to view progress or stop it."
        )
        assert submitted[0]["params"]["source"] == "/evidence/manual.raw"
        assert submitted[0]["params"]["operation"] == "deleted"
        assert submitted[0]["params"]["offset"] == 2048
        assert submitted[0]["params"]["sector_size"] == 4096
        assert submitted[0]["params"]["max_files"] == 12
        if page.locator("#import-progress-modal.show").count():
            page.locator('#import-progress-modal [data-act="settings-close"]').click()
        new = view.get_by_role("button", name="New recovery", exact=True)
        expect(new).to_be_visible()
        new.click()
        expect(view.locator("#recovery-form")).to_be_visible()
        new.click()
        expect(view.locator("#recovery-form")).to_be_visible()


def test_recovery_start_requires_a_partition_choice_before_submitting_deleted_files(server):
    name = "Recovery visual partition choice"
    case = make_case(server, name, "Host\nWK-15\n")
    endpoint = f"{server[0]}/api/cases/{case}/recovery"
    source = "/evidence/workstation-with-partitions.raw"
    submitted = []
    probes = []
    with browser_page(server[0], name, wait_rows=False) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json=_catalogue(images=[{"name": "Workstation disk", "source": source}])
            ),
        )

        def partitions(route):
            probes.append(parse_qs(urlsplit(route.request.url).query))
            route.fulfill(
                json={
                    "partitions": [
                        {"offset": 2048, "description": "System partition"},
                        {"offset": 4096, "description": "NTFS data"},
                    ]
                }
            )

        def start(route):
            submitted.append(route.request.post_data_json)
            route.fulfill(json={"job": "partition-choice-job"})

        page.route(f"{endpoint}/partitions?*", partitions)
        page.route(f"{server[0]}/api/cases/{case}/tasks", start)
        page.route(
            f"{server[0]}/api/tasks/partition-choice-job",
            lambda route: route.fulfill(
                json={"status": "complete", "result": _run("partition-choice-run")}
            ),
        )
        view = _open_recovery(page)
        view.locator("#recovery-source-list").select_option(source)
        expect(view.get_by_role("radio", name="Recover deleted files", exact=True)).to_be_checked()
        launch = view.get_by_role("button", name="Start recovery", exact=True)
        launch.click()
        expect(view.locator("#recovery-partition-map button")).to_have_count(2)
        expect(launch).to_be_enabled()
        expect(view.get_by_label("Detected partition", exact=True)).to_have_value("")
        expect(view.locator('#recovery-partition-map button[aria-pressed="true"]')).to_have_count(0)
        assert submitted == [], "Recovery must wait for an explicit partition choice."
        assert probes[0]["source"] == [source]
        partition = view.get_by_role("button", name=re.compile(r"NTFS data.*Sector 4096"))
        partition.click()
        expect(partition).to_have_attribute("aria-pressed", "true")
        expect(view.get_by_label("Detected partition", exact=True)).to_have_value("4096")
        with page.expect_request(f"{server[0]}/api/cases/{case}/tasks") as requested:
            launch.click()
        assert requested.value.post_data_json["params"]["source"] == source
        assert requested.value.post_data_json["params"]["operation"] == "deleted"
        assert requested.value.post_data_json["params"]["offset"] == 4096
        assert len(submitted) == 1
        assert len(probes) == 1


def test_recovery_kind_filters_rows_and_tabs_ignore_a_stale_run_preview(server):
    name = "Recovery visual file inspector"
    case = make_case(server, name, "Host\nWK-12\n")
    endpoint = f"{server[0]}/api/cases/{case}/recovery"
    entries = [
        _file("image", "broken.png", "images"),
        _file("document", "<img src=x onerror=alert(1)>.pdf", "documents"),
        _file("archive", "recovered.zip", "archives"),
        _file("executable", "recovered.exe", "executables"),
        _file("artifact", "recovered.sqlite", "artifacts"),
        _file("other", "recovered.bin", "other"),
    ]
    counts = {
        "all": len(entries),
        "images": 1,
        "documents": 1,
        "archives": 1,
        "executables": 1,
        "artifacts": 1,
        "other": 1,
    }
    requested = []
    held = []
    delay = []
    unsafe = "<script>window.recoveryUnsafe=true</script>"
    with browser_page(server[0], name, wait_rows=False) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(json=_catalogue([_run("first"), _run("second")])),
        )

        def files(route):
            query = parse_qs(urlsplit(route.request.url).query)
            requested.append(query)
            kind = query.get("kind", ["all"])[0]
            matching = (
                entries if kind == "all" else [entry for entry in entries if entry["kind"] == kind]
            )
            route.fulfill(
                json={
                    "files": matching,
                    "total": len(matching),
                    "offset": 0,
                    "limit": 100,
                    "counts": counts,
                }
            )

        def preview(route):
            if any(f"/{run}/" in route.request.url for run in delay):
                held.append(route)
            else:
                route.fulfill(
                    json={"text": unsafe, "hex": "3c 73 63 72", "size": 31, "truncated": False}
                )

        page.route(f"{endpoint}/*/files?*", files)
        page.route(f"{endpoint}/*/files/*/preview", preview)
        page.route(
            f"{endpoint}/*/files/*/thumbnail",
            lambda route: route.fulfill(
                body=b"not a PNG", content_type="image/png", headers={"Cache-Control": "no-store"}
            ),
        )
        page.route(
            f"{endpoint}/*/files/document/download",
            lambda route: route.fulfill(
                body=b"original candidate",
                headers={"Content-Disposition": 'attachment; filename="candidate.pdf"'},
            ),
        )
        view = _open_recovery(page)
        expect(view.locator("#recovery-inspector-empty")).to_be_visible()
        for kind, label, expected in (
            ("images", "Images", "broken.png"),
            ("documents", "Documents", entries[1]["name"]),
            ("archives", "Archives", "recovered.zip"),
            ("executables", "Executables", "recovered.exe"),
            ("artifacts", "Artifacts", "recovered.sqlite"),
            ("other", "Other files", "recovered.bin"),
            ("all", "All files", None),
        ):
            button = view.get_by_role("button", name=re.compile(rf"^{label}\b.*{counts[kind]}"))
            expect(button).to_have_attribute("data-recovery-kind", kind)
            button.click()
            expect(view.locator("#recovery-entries tr")).to_have_count(
                len(entries) if kind == "all" else 1
            )
            assert requested[-1]["kind"] == [kind]
            if expected:
                expect(view.locator("#recovery-entries")).to_contain_text(expected)
        image_row = view.locator("#recovery-entries tr").filter(has_text="broken.png")
        image_row.locator("td").last.click()
        expect(image_row).to_have_attribute("aria-selected", "true")
        expect(view.locator("#recovery-inspector-empty")).not_to_be_visible()
        tabs = view.get_by_role("tablist", name="Recovered file view", exact=True)
        expect(tabs.get_by_role("tab", name="Preview", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(view.locator(_IMAGE_PREVIEW)).not_to_be_visible()
        tabs.get_by_role("tab", name="Text", exact=True).click()
        expect(view.locator("#recovery-preview-text")).to_be_visible()
        expect(view.locator("#recovery-preview-text")).to_have_text(unsafe)
        assert (
            view.locator("#recovery-preview-text script, #recovery-preview-text img").count() == 0
        )
        assert page.evaluate("window.recoveryUnsafe") is None
        tabs.get_by_role("tab", name="Hex", exact=True).click()
        expect(view.locator("#recovery-preview-hex")).to_be_visible()
        expect(view.locator("#recovery-preview-hex")).to_have_text("3c 73 63 72")
        tabs.get_by_role("tab", name="Details", exact=True).click()
        expect(view.locator("#recovery-provenance")).to_be_visible()
        expect(view.locator("#recovery-provenance")).to_contain_text("4096")
        document = view.get_by_role("button", name=f"Inspect {entries[1]['name']}", exact=True)
        document.click()
        with page.expect_download() as downloaded:
            view.get_by_role("button", name="Download selected file", exact=True).click()
        assert downloaded.value.suggested_filename == "candidate.pdf"
        delay.append("first")
        image_row.locator("td").last.click()
        page.wait_for_function(
            "document.getElementById('recovery-selected-name').textContent === 'broken.png'"
        )
        page.wait_for_timeout(50)
        assert held
        view.get_by_label("Recovery run", exact=True).select_option("second")
        expect(view.locator("#recovery-inspector-empty")).to_be_visible()
        view.get_by_role("button", name=f"Inspect {entries[1]['name']}", exact=True).click()
        tabs.get_by_role("tab", name="Text", exact=True).click()
        expect(view.locator("#recovery-preview-text")).to_have_text(unsafe)
        held[0].fulfill(json={"text": "STALE FIRST RUN", "hex": "53 54 41 4c 45", "size": 15})
        page.wait_for_timeout(100)
        expect(view.locator("#recovery-selected-name")).to_have_text(entries[1]["name"])
        expect(view.locator("#recovery-preview-text")).to_have_text(unsafe)
        expect(view.locator(_IMAGE_PREVIEW)).not_to_be_visible()
        delay.append("second")
        view.get_by_role("button", name="Inspect broken.png", exact=True).click()
        page.wait_for_timeout(50)
        assert len(held) == 2
        page.locator('.menubar [data-menu="case"]').click()
        page.locator('.menu.show [data-act="close-case"]').click()
        _open_recovery(page)
        held[1].fulfill(json={"text": "STALE CLOSED CASE", "hex": "53 54 41 4c 45", "size": 17})
        page.wait_for_timeout(100)
        expect(view.locator("#recovery-inspector-empty")).to_be_visible()
        expect(view.locator("#recovery-selection")).not_to_be_visible()
        expect(view.locator("#recovery-preview-text")).to_be_empty()
        expect(view.locator(_IMAGE_PREVIEW)).not_to_be_visible()


@requires_posix_host_store
def test_recovery_real_png_thumbnail_is_visible_in_both_themes_and_narrow_view(server):
    name = "Recovery visual real PNG"
    case = make_case(server, name, "Host\nWK-13\n")
    buffer = BytesIO()
    fixture_image = Image.new("RGB", (240, 160), (40, 100, 160))
    fixture_image.paste((225, 190, 80), (20, 20, 110, 140))
    fixture_image.paste((70, 150, 110), (130, 20, 220, 140))
    fixture_image.save(buffer, format="PNG")
    candidate = buffer.getvalue()
    source = server[2] / case / "thumbnail-carving.raw"
    original = b"\x00" * 4096 + candidate + b"\x00" * 1024
    source.write_bytes(original)
    with browser_page(server[0], name, wait_rows=False) as page:
        view = _open_recovery(page)
        expect(view.locator("#recovery-manual-source")).to_have_attribute("open", "")
        view.get_by_label("Image on Host", exact=True).fill(str(source))
        view.get_by_role("radio", name="Find by file type", exact=True).check()
        view.locator("#recovery-setup").evaluate("node => node.scrollTop = 0")
        expect(view.get_by_role("button", name="Start recovery", exact=True)).to_be_in_viewport(
            ratio=1
        )
        view.get_by_role("button", name="Start recovery", exact=True).click()
        expect(view.locator("#recovery-entries tr")).to_have_count(1, timeout=20000)
        if page.locator("#import-progress-modal.show").count():
            page.locator('#import-progress-modal [data-act="settings-close"]').click()
        view.locator("#recovery-entries button.recovery-file").click()
        preview = view.locator(_IMAGE_PREVIEW)
        expect(preview).to_be_visible()
        page.wait_for_function(
            "(() => { const image = document.querySelector('img#recovery-image-preview, #recovery-image-preview img'); return image && image.complete && image.naturalWidth > 0; })()"
        )
        assert re.search(
            r"/api/cases/.+/recovery/.+/files/.+/thumbnail$", preview.get_attribute("src")
        )
        for width in (1400, 390):
            page.set_viewport_size({"width": width, "height": 850})
            for theme in ("light", "dark"):
                page.evaluate("theme => choosePalette(theme)", theme)
                expect(preview).to_be_visible()
                assert view.evaluate("el => el.scrollWidth <= el.clientWidth"), (width, theme)
                assert view.locator("#recovery-selection").evaluate(
                    "el => el.scrollWidth <= el.clientWidth"
                ), (width, theme)
                assert preview.evaluate(
                    "el => el.getBoundingClientRect().width <= el.parentElement.clientWidth"
                ), (width, theme)
                if folder := os.environ.get("FIREBLADE_SCREENSHOTS"):
                    destination = Path(folder)
                    destination.mkdir(parents=True, exist_ok=True)
                    if width > 980:
                        view.locator("#recovery-setup").evaluate("el => { el.scrollTop = 0; }")
                    else:
                        preview.scroll_into_view_if_needed()
                    page.screenshot(path=str(destination / f"recovery-preview-{width}-{theme}.png"))
                tabs = view.get_by_role("tablist", name="Recovered file view", exact=True)
                tabs.get_by_role("tab", name="Details", exact=True).click()
                expect(view.locator("#recovery-provenance")).to_contain_text(
                    sha256(candidate).hexdigest()
                )
                for label in ("Download selected file", "Download JSON manifest"):
                    button = view.get_by_role("button", name=label, exact=True)
                    button.scroll_into_view_if_needed()
                    hit = button.evaluate(
                        """node => {
                          const rect = element => {
                            const {x, y, width, height, bottom} = element.getBoundingClientRect();
                            return {x, y, width, height, bottom};
                          };
                          const box = rect(node);
                          const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
                          const workbench = document.querySelector('.recovery-workbench');
                          const status = rect(document.querySelector('#recovery-status'));
                          const output = rect(document.querySelector('.recovery-output'));
                          return {uncovered: node.contains(hit), button: node.id, hit: hit?.id,
                            box, status, output, statusAfterContent: status.y >= output.bottom,
                            workbench: rect(workbench), flex: getComputedStyle(workbench).flex};
                        }"""
                    )
                    assert hit["uncovered"] and hit["statusAfterContent"], (width, theme, hit)
                    with page.expect_download() as downloaded:
                        button.click()
                    payload = Path(downloaded.value.path()).read_bytes()
                    if label == "Download selected file":
                        assert payload == candidate
                    else:
                        assert (
                            json.loads(payload)["files"][0]["sha256"]
                            == sha256(candidate).hexdigest()
                        )
                tabs.get_by_role("tab", name="Preview", exact=True).click()
        assert source.read_bytes() == original


def test_recovery_manual_source_and_inspector_empty_state_survive_closing_the_case(server):
    name = "Recovery visual empty state"
    case = make_case(server, name, "Host\nWK-14\n")
    endpoint = f"{server[0]}/api/cases/{case}/recovery"
    with browser_page(server[0], name, wait_rows=False) as page:
        page.route(endpoint, lambda route: route.fulfill(json=_catalogue()))
        view = _open_recovery(page)
        expect(view.locator("#recovery-source-list")).to_be_hidden()
        expect(view.locator("#recovery-manual-source")).to_have_attribute("open", "")
        expect(view.get_by_label("Image on Host", exact=True)).to_be_visible()
        expect(view.locator("#recovery-inspector-empty")).to_be_visible()
        expect(view.locator("#recovery-selection")).not_to_be_visible()
        page.locator('.menubar [data-menu="case"]').click()
        page.locator('.menu.show [data-act="close-case"]').click()
        _open_recovery(page)
        expect(view.locator("#recovery-status")).to_have_text("Open a case to recover files.")
        expect(view.get_by_role("button", name="Start recovery", exact=True)).to_be_disabled()
        expect(view.locator("#recovery-source-list")).to_be_disabled()
        expect(view.locator("#recovery-inspector-empty")).to_be_visible()
        expect(view.locator("#recovery-selection")).not_to_be_visible()
