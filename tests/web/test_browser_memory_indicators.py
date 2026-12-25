"""Memory evidence removal and IOC tracking use the existing case workspace."""

import os

import httpx
import pytest
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def memory_case(server, name, table="Machine,Account\nWK-03,analyst\n"):
    identifier = make_case(server, name, table)
    return f"{server[0]}/api/cases/{identifier}"


def test_memory_source_removal_preserves_the_scope_on_refusal_and_removes_only_the_selected_copy(
    server,
):
    name = "Memory evidence removal"
    endpoint = f"{memory_case(server, name)}/memory"
    sources = [
        {"id": key, "name": f"{key}.raw", "os": "windows", "size": 8, "sha256": "a" * 64}
        for key in ("analysed", "spare")
    ]
    run = {
        "id": "recorded",
        "source_id": "analysed",
        "status": "complete",
        "operation": "plugins",
        "results": [],
        "files": [],
    }

    def remove(route):
        assert route.request.method == "DELETE"
        source = route.request.url.rsplit("/", 1)[-1]
        if source == "analysed":
            route.fulfill(
                status=409, json={"detail": "This memory source is linked to a recorded analysis."}
            )
        else:
            sources.pop(1)
            route.fulfill(status=204)

    with browser_page(server[0], name) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": sources,
                    "runs": [run],
                    "symbols": [],
                }
            ),
        )
        page.route(f"{endpoint}/sources/*", remove)
        page.get_by_role("tab", name="Memory", exact=True).click()
        button = page.get_by_role("button", name="Remove image…", exact=True)
        page.locator("#memory-image-menu > summary").click()
        button.click(timeout=1500)
        dialog = page.get_by_role("dialog", name="Remove memory image")
        expect(dialog).to_contain_text("analysed.raw")
        dialog.get_by_role("button", name="Remove image", exact=True).click()
        expect(dialog.get_by_role("status")).to_contain_text("linked to a recorded analysis")
        dialog.get_by_role("button", name="Close", exact=True).click()
        expect(page.get_by_role("combobox", name="Image", exact=True)).to_have_value("analysed")
        expect(page.get_by_role("combobox", name="Run", exact=True)).to_have_value("recorded")
        page.get_by_role("combobox", name="Image", exact=True).select_option("spare")
        page.locator("#memory-image-menu > summary").click()
        button.click()
        expect(dialog).to_contain_text("spare.raw")
        dialog.get_by_role("button", name="Remove image", exact=True).click()
        expect(dialog).to_be_hidden()
        expect(page.get_by_role("combobox", name="Image", exact=True)).to_have_value("analysed")
        expect(page.get_by_role("combobox", name="Run", exact=True)).to_have_value("recorded")


@pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")
def test_memory_image_label_can_change_and_clear_without_renaming_the_acquisition(server):
    name = "Memory image label"
    endpoint = f"{memory_case(server, name)}/memory"
    source = (
        httpx.post(
            f"{endpoint}/sources",
            params={"name": "WK-03.raw", "os": "windows"},
            headers={"Content-Type": "application/octet-stream"},
            content=b"synthetic memory",
        )
        .raise_for_status()
        .json()
    )

    with browser_page(server[0], name) as page:
        page.get_by_role("tab", name="Memory", exact=True).click()
        control = page.get_by_role("button", name="Edit image label…", exact=True)
        selected = page.get_by_role("combobox", name="Image", exact=True)
        page.locator("#memory-image-menu > summary").click()
        control.click(timeout=1500)
        dialog = page.get_by_role("dialog", name="Edit memory image label", exact=True)
        field = dialog.get_by_label("Image label", exact=True)
        expect(dialog).to_contain_text("WK-03.raw")
        field.fill("Acquisition from workstation three")
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(selected.locator("option:checked")).to_have_text(
            "Acquisition from workstation three · WK-03.raw"
        )
        expect(selected).to_have_value(source["id"])
        saved = httpx.get(endpoint).raise_for_status().json()["sources"][0]
        assert (saved["name"], saved["sha256"]) == (source["name"], source["sha256"])
        assert saved["label"] == "Acquisition from workstation three"
        page.locator("#memory-image-menu > summary").click()
        control.click()
        expect(field).to_have_value(saved["label"])
        field.fill("")
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(selected.locator("option:checked")).to_have_text("WK-03.raw")
        expect(selected).to_have_value(source["id"])
        assert not httpx.get(endpoint).raise_for_status().json()["sources"][0].get("label")


@pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")
def test_memory_manual_indicator_uses_server_defined_types_and_appears_in_native_tracking(server):
    name = "Memory indicator from source"
    note = "NIC <b>on the test workstation</b> & lab inventory"
    case = memory_case(server, name)
    endpoint = f"{case}/memory"
    source = (
        httpx.post(
            f"{endpoint}/sources",
            params={"name": "WK-03.raw", "os": "windows"},
            headers={"Content-Type": "application/octet-stream"},
            content=b"synthetic memory",
        )
        .raise_for_status()
        .json()
    )

    with browser_page(server[0], name) as page:
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="Track indicator…", exact=True).click(timeout=1500)
        dialog = page.get_by_role("dialog", name="Track memory indicator")
        expect(dialog).to_contain_text("WK-03.raw")
        dialog.get_by_label("Indicator type", exact=True).select_option("mac-addr")
        dialog.get_by_label("Indicator value", exact=True).fill("02-42-AC-11-00-02")
        dialog.get_by_label("Indicator label", exact=True).fill("Host MAC")
        dialog.get_by_label("Indicator description", exact=True).fill(note)
        dialog.get_by_role("button", name="Track", exact=True).click()
        expect(dialog).to_be_hidden()
        page.get_by_role("tab", name="Actions & tracking", exact=True).click()
        page.get_by_role("tab", name="Indicators", exact=True).click()
        stored = page.locator("#indicator-rows tr", has_text="02:42:ac:11:00:02")
        expect(stored).to_contain_text("WK-03.raw")
        expect(stored).to_contain_text("mac-addr")
        expect(stored).to_contain_text("Host MAC")
        source_cell = stored.get_by_role("cell").filter(has_text="WK-03.raw")
        expect(source_cell.get_by_text(note, exact=True)).to_be_visible(timeout=1500)
        saved = (
            httpx.get(f"{endpoint}/indicators", params={"source_id": source["id"]})
            .raise_for_status()
            .json()
        )
        assert (
            saved["indicators"][0]["observations"][0]["memory"]["source_sha256"] == source["sha256"]
        )
        assert saved["indicators"][0]["observations"][0]["memory"]["description"] == note
        bundle = (
            httpx.get(f"{endpoint}/indicators/stix", params={"source_id": source["id"]})
            .raise_for_status()
            .json()
        )
        assert bundle["objects"][0]["description"] == note


def test_memory_cell_tracks_the_original_column_and_the_native_ioc_pivots_back(server):
    name = "Memory indicator from native grid"
    target = r"C:\Lab\inventory.exe"
    case = memory_case(
        server, name, "PID,Source File Path\n4,C:\\Lab\\system.exe\n3448," + target + "\n"
    )
    endpoint = f"{case}/memory"
    grid = httpx.get(case).raise_for_status().json()["analyses"][0]
    result = {
        "plugin_id": "windows.filescan",
        "title": "File records",
        "status": "complete",
        "attempt": 1,
        "analysis_index": grid["index"],
        "recorded_path": grid["recorded_path"],
        "row_count": 2,
        "sha256": "b" * 64,
    }
    run = {
        "id": "run",
        "source_id": "dump",
        "status": "complete",
        "operation": "plugins",
        "results": [result],
        "files": [],
    }
    workspace = httpx.get(f"{case}/workspace").raise_for_status().json()

    def track(route):
        fields = route.request.post_data_json
        assert fields == {
            "kind": "file-path",
            "label": "",
            "source_id": "dump",
            "run_id": "run",
            "plugin_id": "windows.filescan",
            "attempt": 1,
            "row_id": 2,
            "column": "Source File Path",
        }
        origin = {
            "source_id": "dump",
            "run_id": "run",
            "plugin_id": "windows.filescan",
            "attempt": 1,
            "row_id": 2,
            "column": "Source File Path",
            "sha256": "b" * 64,
        }
        tracked = {
            "id": "tracked",
            "kind": "file-path",
            "value": target,
            "status": "new",
            "observations": [
                {"memory": origin, "file": "WK-03.raw", "line": 2, "column": origin["column"]}
            ],
        }
        workspace["iocs"].append(tracked)
        route.fulfill(json=tracked)

    with browser_page(server[0], name) as page:
        page.route(
            endpoint,
            lambda route: route.fulfill(
                json={
                    "available": True,
                    "sources": [
                        {
                            "id": "dump",
                            "name": "WK-03.raw",
                            "os": "windows",
                            "size": 8,
                            "sha256": "a" * 64,
                        }
                    ],
                    "runs": [run],
                    "symbols": [],
                }
            ),
        )
        page.route(f"{endpoint}/indicators", track)
        page.route(f"{endpoint}/runs/run", lambda route: route.fulfill(json=run))
        page.route(f"{case}/workspace", lambda route: route.fulfill(json=workspace))
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Open File records", exact=True).click()
        page.locator("#body").get_by_role("cell", name=target, exact=True).click(button="right")
        proof_path = f"{httpx.URL(case).path}/timeline/row/{grid['index']}/2"
        with page.expect_response(
            lambda response: (
                response.request.method == "GET" and httpx.URL(response.url).path == proof_path
            )
        ) as verified:
            page.locator("#row-menu").get_by_role(
                "button", name="Add as indicator", exact=True
            ).click()
        response = verified.value
        assert response.ok, response.text()
        assert httpx.URL(response.url).params["recorded_path"] == grid["recorded_path"]
        proof = response.json()
        assert proof["values"][proof["columns"].index("Source File Path")] == target
        dialog = page.get_by_role("dialog", name="Track memory indicator")
        expect(dialog.get_by_label("Indicator value", exact=True)).to_have_value(target)
        expect(dialog.get_by_label("Indicator value", exact=True)).not_to_be_editable()
        dialog.get_by_label("Indicator type", exact=True).select_option("file-path")
        dialog.get_by_role("button", name="Track", exact=True).click()
        expect(dialog).to_be_hidden()
        page.get_by_role("tab", name="Actions & tracking", exact=True).click()
        page.get_by_role("tab", name="Indicators", exact=True).click()
        page.get_by_role("button", name="Open memory evidence row 2", exact=True).click()
        expect(page.get_by_role("tab", name="Analyses", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(page.locator('#body tr[data-row="2"]')).to_be_focused()
        expect(page.locator('#body tr[data-row="2"]')).to_contain_text(target)
