"""Files & recovery stays case-owned and treats recovered bytes as untrusted text."""

import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from _browser import browser_page, requires_posix_host_store
from conftest import make_case
from PIL import Image
from playwright.sync_api import expect


def _fill_source(scope, path):
    details = scope.locator("#recovery-manual-source")
    if not details.evaluate("node => node.open"):
        details.locator("summary").click()
    scope.get_by_label("Image on Host", exact=True).fill(path)


def _catalogue(runs=None, available=True):
    return {
        "capabilities": {
            "available": available,
            "engine": "Sleuth Kit",
            "formats": ["png", "jpeg", "pdf"],
            "reason": "Install Sleuth Kit on Host to recover deleted entries.",
        },
        "runs": runs or [],
        "images": [{"name": "disk.raw", "source": "/evidence/disk.raw"}],
    }


def test_recovery_carving_records_limits_and_shows_safe_paged_results(server):
    name = "Recovery browser workflow"
    case = make_case(server, name, "Host\nWK-03\n")
    endpoint = f"{server[0]}/api/cases/{case}/recovery"
    run = {
        "id": "run-1",
        "operation": "carve",
        "status": "limited",
        "created": "2026-12-20T10:00:00Z",
        "source": {"path": "/evidence/disk.raw", "segments": []},
        "files": 101,
        "warnings": ["File count limit reached"],
    }
    files = [
        {
            "id": f"file-{index}",
            "name": "<img src=x onerror=alert(1)>.pdf" if index == 0 else f"file-{index}.pdf",
            "path": f"files/{index}.pdf",
            "method": "carve",
            "status": "candidate",
            "size": 31,
            "sha256": "a" * 64,
            "offset": 4096 + index,
        }
        for index in range(101)
    ]
    files[0]["kind"] = 'images" data-recovery-unexpected="true'
    runs = []
    submitted = []
    requests = []

    with browser_page(server[0], name, wait_rows=False) as page:
        page.route(endpoint, lambda route: route.fulfill(json=_catalogue(runs)))

        def start(route):
            submitted.append(route.request.post_data_json)
            runs.append(run)
            route.fulfill(json={"job": "recovery-test-job"})

        def results(route):
            from urllib.parse import parse_qs, urlsplit

            query = parse_qs(urlsplit(route.request.url).query)
            requests.append(query)
            offset = int(query.get("offset", [0])[0])
            matching = files if not query.get("text") else files[100:]
            route.fulfill(
                json={
                    "files": matching[offset : offset + 100],
                    "total": len(matching),
                    "offset": offset,
                    "limit": 100,
                }
            )

        page.route(f"{server[0]}/api/cases/{case}/tasks", start)
        page.route(
            f"{server[0]}/api/tasks/recovery-test-job",
            lambda route: route.fulfill(json={"status": "limited", "result": run}),
        )
        page.route(f"{endpoint}/run-1/files?*", results)
        page.route(
            f"{endpoint}/run-1/files/file-0/preview",
            lambda route: route.fulfill(
                json={
                    "text": "<script>window.recoveryUnsafe=true</script>",
                    "hex": "3c 73 63 72",
                    "truncated": True,
                    "size": 31,
                }
            ),
        )
        page.route(
            f"{endpoint}/run-1/files/file-0/download",
            lambda route: route.fulfill(
                body="recovered bytes",
                headers={"Content-Disposition": 'attachment; filename="candidate.pdf"'},
            ),
        )
        page.route(
            f"{endpoint}/run-1/manifest",
            lambda route: route.fulfill(
                body=json.dumps(run),
                headers={
                    "Content-Type": "application/json",
                    "Content-Disposition": 'attachment; filename="manifest.json"',
                },
            ),
        )
        page.get_by_role("tab", name="Files & recovery", exact=True).click(timeout=1500)
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        _fill_source(view, "/evidence/disk.raw")
        view.get_by_role("radio", name="Find by file type", exact=True).check()
        expect(view.get_by_text("may include present files", exact=False)).to_be_visible()
        view.locator("#recovery-options > summary").click()
        view.locator("#recovery-limits > summary").click()
        view.get_by_label("Maximum files", exact=True).fill("101")
        view.get_by_role("button", name="Start recovery", exact=True).click()
        expect(view.locator("#recovery-run-summary")).to_contain_text("limited")
        expect(view.locator("#recovery-run-summary")).to_contain_text("File count limit reached")
        assert (
            page.evaluate(
                "messageLog.some(item => item.text.includes('Carve file candidates: completed'))"
            )
            is False
        )
        assert (
            page.evaluate("messageLog.some(item => item.text.includes('stopped at a limit'))")
            is True
        )
        assert submitted[0]["kind"] == "recovery"
        assert submitted[0]["params"] == {
            "source": "/evidence/disk.raw",
            "operation": "carve",
            "offset": 0,
            "sector_size": 512,
            "formats": ["png", "jpeg", "pdf"],
            "max_files": 101,
            "max_file_bytes": 67108864,
            "max_total_bytes": 536870912,
        }
        if page.locator("#import-progress-modal.show").count():
            page.locator('#import-progress-modal [data-act="settings-close"]').click()
        expect(view.locator("#recovery-entries tr")).to_have_count(100)
        assert view.locator("[data-recovery-unexpected]").count() == 0
        view.get_by_role(
            "button", name="Inspect <img src=x onerror=alert(1)>.pdf", exact=True
        ).click()
        expect(view.locator("#recovery-provenance")).to_contain_text("4096")
        expect(view.locator("#recovery-preview-text")).to_have_text(
            "<script>window.recoveryUnsafe=true</script>"
        )
        expect(view.locator("#recovery-preview-hex")).to_have_text("3c 73 63 72")
        assert view.locator("img[src],script,iframe").count() == 0
        assert page.evaluate("window.recoveryUnsafe") is None
        with page.expect_download() as downloaded:
            view.get_by_role("button", name="Download selected file", exact=True).click()
        assert downloaded.value.suggested_filename == "candidate.pdf"
        with page.expect_download() as downloaded:
            view.get_by_role("button", name="Download JSON manifest", exact=True).click()
        assert downloaded.value.suggested_filename == "manifest.json"
        view.get_by_role("button", name="Next recovery page", exact=True).click()
        expect(view.locator("#recovery-entries tr")).to_have_count(1)
        assert requests[-1]["offset"] == ["100"]
        view.get_by_role("searchbox", name="Filter recovered files", exact=True).fill("file-100")
        expect(view.locator("#recovery-range")).to_have_text("1–1 / 1")
        assert requests[-1]["offset"] == ["0"]
        page.set_viewport_size({"width": 390, "height": 760})
        assert view.evaluate("el => el.scrollWidth <= el.clientWidth")
        view.get_by_role(
            "button", name="Browse existing files in Disk explorer", exact=True
        ).click()
        expect(page.get_by_role("tabpanel", name="Disk explorer", exact=True)).to_be_visible()


def test_recovery_missing_tools_and_closed_case_are_actionable(server):
    name = "Recovery unavailable tools"
    case = make_case(server, name, "Host\nWK-03\n")
    endpoint = f"{server[0]}/api/cases/{case}/recovery"
    with browser_page(server[0], name, wait_rows=False) as page:
        page.route(endpoint, lambda route: route.fulfill(json=_catalogue(available=False)))
        page.get_by_role("tab", name="Files & recovery", exact=True).click(timeout=1500)
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        expect(view.locator("#recovery-capabilities")).to_contain_text("Install Sleuth Kit")
        expect(view.get_by_role("button", name="Start recovery", exact=True)).to_be_disabled()
        view.get_by_role("radio", name="Find by file type", exact=True).check()
        expect(view.get_by_role("button", name="Start recovery", exact=True)).to_be_enabled()
        page.locator('.menubar [data-menu="case"]').click()
        page.locator('.menu.show [data-act="close-case"]').click()
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        expect(view.locator("#recovery-status")).to_have_text("Open a case to recover files.")
        expect(view.get_by_role("button", name="Start recovery", exact=True)).to_be_disabled()


def test_recovery_partition_offset_and_late_catalogue_stay_with_their_case(server):
    first_name = "Recovery delayed case"
    first = make_case(server, first_name, "Host\nWK-03\n")
    second_name = "Recovery selected case"
    second = make_case(server, second_name, "Host\nWK-04\n")
    first_endpoint = f"{server[0]}/api/cases/{first}/recovery"
    second_endpoint = f"{server[0]}/api/cases/{second}/recovery"
    held = []
    with browser_page(server[0], first_name, wait_rows=False) as page:
        page.route(first_endpoint, lambda route: held.append(route))
        page.route(second_endpoint, lambda route: route.fulfill(json=_catalogue()))
        page.route(
            f"{second_endpoint}/partitions?*",
            lambda route: route.fulfill(
                json={"partitions": [{"offset": 2048, "description": "NTFS partition"}]}
            ),
        )
        page.get_by_role("tab", name="Files & recovery", exact=True).click(timeout=1500)
        page.wait_for_timeout(100)
        assert held
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=second_name, exact=True).dblclick()
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        expect(view.get_by_role("button", name="Start recovery", exact=True)).to_be_enabled()
        held[0].fulfill(json=_catalogue(available=False))
        expect(view.locator("#recovery-capabilities")).not_to_contain_text("Install Sleuth Kit")
        _fill_source(view, "/evidence/second.raw")
        view.get_by_role("button", name="Find partitions", exact=True).click()
        view.get_by_label("Detected partition", exact=True).select_option("2048")
        expect(view.get_by_label("Partition sector offset", exact=True)).to_have_value("2048")
        _fill_source(view, "/evidence/third.raw")
        expect(view.get_by_label("Partition sector offset", exact=True)).to_have_value("0")


@requires_posix_host_store
def test_recovery_carves_a_real_image_and_downloads_exact_candidate_bytes(server):
    name = "Recovery real image"
    case = make_case(server, name, "Host\nWK-05\n")
    buffer = BytesIO()
    Image.new("RGB", (3, 3), (40, 100, 160)).save(buffer, format="PNG")
    candidate = buffer.getvalue()
    source = server[2] / case / "carving.raw"
    image = b"\x00" * 4096 + candidate + b"\x00" * 1024
    source.write_bytes(image)
    with browser_page(server[0], name, wait_rows=False) as page:
        page.get_by_role("tab", name="Files & recovery", exact=True).click(timeout=1500)
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        _fill_source(view, str(source))
        view.get_by_role("radio", name="Find by file type", exact=True).check()
        view.get_by_role("button", name="Start recovery", exact=True).click()
        expect(view.locator("#recovery-entries tr")).to_have_count(1, timeout=20000)
        view.locator("#recovery-entries .recovery-file").click()
        expect(view.locator("#recovery-provenance")).to_contain_text(sha256(candidate).hexdigest())
        expect(view.locator("#recovery-provenance")).to_contain_text("4096")
        with page.expect_download() as downloaded:
            view.get_by_role("button", name="Download selected file", exact=True).click()
        assert Path(downloaded.value.path()).read_bytes() == candidate
        with page.expect_download() as downloaded:
            view.get_by_role("button", name="Download JSON manifest", exact=True).click()
        manifest = json.loads(Path(downloaded.value.path()).read_text())
        assert manifest["files"][0]["sha256"] == sha256(candidate).hexdigest()
        assert source.read_bytes() == image
        page.get_by_role("tab", name="Analyses", exact=True).click()
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        expect(view.locator("#recovery-entries tr")).to_have_count(1)


def test_recovery_background_cancellation_does_not_replace_another_case(server):
    first_name = "Recovery running background"
    first = make_case(server, first_name, "Host\nWK-06\n")
    second_name = "Recovery active other case"
    second = make_case(server, second_name, "Host\nWK-07\n")
    first_endpoint = f"{server[0]}/api/cases/{first}/recovery"
    second_endpoint = f"{server[0]}/api/cases/{second}/recovery"
    run = {
        "id": "cancelled-run",
        "status": "cancelled",
        "operation": "carve",
        "total_files": 0,
        "warnings": ["Stopped by analyst"],
    }
    finished = []
    stopped = []
    with browser_page(server[0], first_name, wait_rows=False) as page:
        page.route(
            first_endpoint, lambda route: route.fulfill(json=_catalogue([run] if finished else []))
        )
        page.route(second_endpoint, lambda route: route.fulfill(json=_catalogue()))
        page.route(
            f"{first_endpoint}/cancelled-run/files?*",
            lambda route: route.fulfill(json={"files": [], "total": 0, "offset": 0, "limit": 100}),
        )
        page.route(
            f"{server[0]}/api/cases/{first}/tasks",
            lambda route: route.fulfill(json={"job": "background-recovery"}),
        )
        page.route(
            f"{server[0]}/api/tasks/background-recovery",
            lambda route: route.fulfill(
                json={"status": "cancelled", "result": run}
                if finished
                else {"status": "running", "message": "Recovering candidates"}
            ),
        )

        def stop(route):
            stopped.append(True)
            route.fulfill(json={"cancelled": True, "status": "cancelling"})

        page.route(f"{server[0]}/api/tasks/background-recovery/cancel", stop)
        page.get_by_role("tab", name="Files & recovery", exact=True).click(timeout=1500)
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        _fill_source(view, "/evidence/background.raw")
        view.get_by_role("radio", name="Find by file type", exact=True).check()
        view.get_by_role("button", name="Start recovery", exact=True).click()
        page.get_by_role("button", name="Stop", exact=True).click()
        expect(page.get_by_role("button", name="Stop", exact=True)).to_be_disabled()
        assert stopped
        page.get_by_role("button", name="Keep running in background", exact=True).click()
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=second_name, exact=True).dblclick()
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        expect(view.get_by_role("button", name="Start recovery", exact=True)).to_be_enabled()
        finished.append(True)
        expect(page.locator("#background-jobs")).to_be_hidden()
        expect(view.locator("#recovery-run")).to_contain_text("No recovery runs")
        expect(view.locator("#recovery-run-summary")).to_be_empty()
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=first_name, exact=True).dblclick()
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        expect(view.locator("#recovery-run-summary")).to_contain_text("cancelled")
        expect(view.locator("#recovery-run-summary")).to_contain_text("Stopped by analyst")


def test_recovery_refresh_clears_a_removed_run_and_its_selected_preview(server):
    name = "Recovery removed run"
    case = make_case(server, name, "Host\nWK-08\n")
    endpoint = f"{server[0]}/api/cases/{case}/recovery"
    runs = [{"id": "removed-run", "status": "complete", "operation": "carve", "total_files": 1}]
    entry = {
        "id": "removed-file",
        "name": "removed.txt",
        "status": "candidate",
        "method": "carve",
        "size": 7,
        "sha256": "a" * 64,
    }
    with browser_page(server[0], name, wait_rows=False) as page:
        page.route(endpoint, lambda route: route.fulfill(json=_catalogue(runs)))
        page.route(
            f"{endpoint}/removed-run/files?*",
            lambda route: route.fulfill(json={"files": [entry], "total": 1, "offset": 0}),
        )
        page.route(
            f"{endpoint}/removed-run/files/removed-file/preview",
            lambda route: route.fulfill(json={"text": "removed", "hex": "72 65"}),
        )
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        view.get_by_role("button", name="Inspect removed.txt", exact=True).click()
        expect(view.locator("#recovery-selected-name")).to_have_text("removed.txt")
        runs.clear()
        view.get_by_role("button", name="Refresh recovery runs", exact=True).click()
        expect(view.locator("#recovery-entries tr")).to_have_count(0)
        expect(view.locator("#recovery-inspector-empty")).to_be_visible()
        expect(view.locator("#recovery-selection")).to_be_hidden()


def test_recovery_refresh_resets_paging_when_the_selected_run_disappears(server):
    from urllib.parse import parse_qs, urlsplit

    name = "Recovery fallback paging"
    case = make_case(server, name, "Host\nWK-09\n")
    endpoint = f"{server[0]}/api/cases/{case}/recovery"
    runs = [{"id": "old-run", "status": "complete", "operation": "carve", "total_files": 101}]
    requests = []
    with browser_page(server[0], name, wait_rows=False) as page:
        page.route(endpoint, lambda route: route.fulfill(json=_catalogue(runs)))

        def results(route):
            query = parse_qs(urlsplit(route.request.url).query)
            offset = int(query.get("offset", [0])[0])
            new = "/new-run/" in route.request.url
            requests.append((new, offset))
            rows = [
                {
                    "id": str(index),
                    "name": "remaining.txt" if new else f"old-{index}.txt",
                    "status": "candidate",
                    "size": 1,
                }
                for index in range(1 if new else 101)
            ]
            route.fulfill(
                json={"files": rows[offset : offset + 100], "total": len(rows), "offset": offset}
            )

        page.route(f"{endpoint}/*/files?*", results)
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        expect(view.locator("#recovery-entries tr")).to_have_count(100)
        view.get_by_role("button", name="Next recovery page", exact=True).click()
        expect(view.locator("#recovery-range")).to_have_text("101–101 / 101")
        runs[:] = [{"id": "new-run", "status": "complete", "operation": "carve", "total_files": 1}]
        view.get_by_role("button", name="Refresh recovery runs", exact=True).click()
        expect(view.get_by_role("button", name="Inspect remaining.txt", exact=True)).to_be_visible()
        assert requests[-1] == (True, 0)


def test_recovery_type_filter_keeps_keyboard_focus_after_loading(server):
    import re

    name = "Recovery type keyboard focus"
    case = make_case(server, name, "Host\nWK-10\n")
    endpoint = f"{server[0]}/api/cases/{case}/recovery"
    run = {"id": "focus-run", "status": "complete", "operation": "carve", "total_files": 1}
    with browser_page(server[0], name, wait_rows=False) as page:
        page.route(endpoint, lambda route: route.fulfill(json=_catalogue([run])))
        page.route(
            f"{endpoint}/focus-run/files?*",
            lambda route: route.fulfill(
                json={"files": [], "total": 0, "counts": {"all": 1, "images": 1}}
            ),
        )
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        button = view.get_by_role("button", name=re.compile(r"^Images\s+1$"))
        with page.expect_response(
            lambda response: "/focus-run/files?" in response.url and "kind=images" in response.url
        ):
            button.click()
        expect(button).to_be_focused()
