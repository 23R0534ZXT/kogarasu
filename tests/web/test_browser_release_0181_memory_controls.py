"""Memory controls cross real published results, run receipts and acquired images."""

import csv
import hashlib
import io
import json
import os

import httpx
import pytest
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect

from fireblade.web.memory_jobs import _save_record
from fireblade.web.memory_results import publish_memory_results
from fireblade.web.service import Library

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Memory storage uses POSIX semantics")

PSLIST = "volatility3.plugins.windows.pslist.PsList"
NETSCAN = "volatility3.plugins.windows.netscan.NetScan"
CUSTOM = "training.fixture.AuditRecords"


def _csv(rows):
    output = io.StringIO(newline="")
    csv.writer(output).writerows(rows)
    return output.getvalue().encode("utf-8")


def _publish(server, identifier, source, serial, entries, *, extracted=None, attempt=1):
    """Publish an explicit deterministic worker spool, then its durable run receipt."""
    run_id = f"{serial:032x}"
    created = f"2026-12-01T{serial:02d}:00:00+00:00"
    library = Library(server[1])
    try:
        root = library.library.folder(identifier) / "memory" / "runs" / run_id
        output = root / "output"
        output.mkdir(parents=True)
        manifest = {"version": 1, "results": [], "files": []}
        for index, (plugin, title, body) in enumerate(entries):
            if body is None:
                result = {
                    "plugin_id": plugin,
                    "title": title,
                    "status": "error",
                    "row_count": 0,
                    "error": "Deterministic module diagnostic for this image.",
                }
            else:
                filename = f"table-{index}.csv"
                (output / filename).write_bytes(body)
                result = {
                    "plugin_id": plugin,
                    "title": title,
                    "status": "complete",
                    "file": filename,
                    "sha256": hashlib.sha256(body).hexdigest(),
                    "row_count": len(list(csv.reader(io.StringIO(body.decode())))) - 1,
                }
            manifest["results"].append(result)
        if extracted:
            plugin, data = extracted
            (output / "slice.bin").write_bytes(data)
            manifest["files"].append(
                {
                    "plugin_id": plugin,
                    "file": "slice.bin",
                    "title": "slice.bin",
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
        published = publish_memory_results(
            library, identifier, run_id, attempt, source, output, manifest
        )
        for index, file in enumerate(published["files"]):
            file["id"] = f"{attempt}-0-{index}"
        plugins = [{"id": plugin, "parameters": {}} for plugin, _, _ in entries]
        record = {
            "version": 1,
            "id": run_id,
            "source_id": source["id"],
            "source": source,
            "created": created,
            "operation": "plugins",
            "status": "complete",
            "attempt": attempt,
            "request": {"operation": "plugins", "plugins": plugins},
            "plugins": plugins,
            "results": published["results"],
            "files": published["files"],
            "error": "",
            "progress": {"completed": len(entries), "total": len(entries)},
            "events": [
                {
                    "sequence": sequence,
                    "plugin_id": entries[0][0],
                    "status": "complete",
                    "time": created,
                    "message": f"{source['name']} outcome {sequence:03d}",
                }
                for sequence in range(1, 53)
            ],
        }
        _save_record(root / "run.json", record)
        return {
            "id": run_id,
            "record": record,
            "path": root / "run.json",
            "bodies": {plugin: body for plugin, _, body in entries},
        }
    finally:
        library.close()


@pytest.fixture
def memory_study(server, request):
    name = "Memory controls " + request.node.name[:40]
    identifier = make_case(server, name, "Machine,Account\nbaseline,operator\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/memory"

    def acquire(label):
        data = ("explicit captured bytes for " + label).encode()
        result = (
            httpx.post(
                endpoint + "/sources",
                params={"name": label + ".raw", "os": "windows"},
                headers={"Content-Type": "application/octet-stream"},
                content=data,
            )
            .raise_for_status()
            .json()
        )
        assert result["sha256"] == hashlib.sha256(data).hexdigest()
        return result

    alpha, beta = acquire("alpha"), acquire("beta")
    processes = _csv(
        [
            ["PID", "PPID", "ImageFileName", "Offset(V)", "CreateTime", "__path"],
            *[
                [
                    1000 + i,
                    0,
                    f"alpha-proc-{i:03d}",
                    hex(0x10000 + i),
                    "2026-01-01T10:00:00Z",
                    i - 1,
                ]
                for i in range(1, 106)
            ],
        ]
    )
    audit = _csv(
        [
            ["Sequence", "Name", "Peer", "Marker"],
            *[
                [i, f"alpha-audit-{i:03d}", "203.0.113.200", f"marker-{i:03d}"]
                for i in range(1, 86)
            ],
        ]
    )

    def network(peer, owner="alpha-proc-105", pid=1105):
        return _csv(
            [
                [
                    "Offset",
                    "Proto",
                    "LocalAddr",
                    "LocalPort",
                    "ForeignAddr",
                    "ForeignPort",
                    "PID",
                    "Owner",
                    "Created",
                    "__path",
                ],
                [
                    "0x8000",
                    "TCPv4",
                    "192.0.2.10",
                    5000,
                    peer,
                    443,
                    pid,
                    owner,
                    "2026-01-01T10:01:00Z",
                    "net-0",
                ],
            ]
        )

    core_bytes, network_bytes, beta_bytes = (
        b"alpha:core:bytes",
        b"alpha:network:bytes",
        b"beta:owned:bytes",
    )
    core = _publish(
        server,
        identifier,
        alpha,
        10,
        [
            (PSLIST, "Alpha processes", processes),
            (CUSTOM, "Alpha audit", audit),
            ("volatility3.plugins.windows.modules.Modules", "Alpha modules", None),
        ],
        extracted=(PSLIST, core_bytes),
    )
    net = _publish(
        server,
        identifier,
        alpha,
        11,
        [
            (NETSCAN, "Alpha connections", network("203.0.113.10")),
        ],
        extracted=(NETSCAN, network_bytes),
    )
    beta_processes = _csv(
        [
            ["PID", "PPID", "ImageFileName", "Offset(V)", "CreateTime", "__path"],
            [1105, 0, "beta-proc-105", "0x10069", "2026-01-01T10:00:00Z", "beta-0"],
            [2200, 0, "beta-only", "0x90000", "2026-01-01T10:00:00Z", "beta-1"],
        ]
    )
    beta_run = _publish(
        server,
        identifier,
        beta,
        12,
        [
            (PSLIST, "Beta processes", beta_processes),
            (NETSCAN, "Beta connections", network("198.51.100.77", "beta-proc-105")),
        ],
        extracted=(PSLIST, beta_bytes),
    )
    return {
        "name": name,
        "case": identifier,
        "endpoint": endpoint,
        "alpha": alpha,
        "beta": beta,
        "core": core,
        "net": net,
        "beta_run": beta_run,
        "network": network,
        "core_bytes": core_bytes,
        "net_bytes": network_bytes,
        "beta_bytes": beta_bytes,
    }


def _open_memory(page, study, source="alpha", run="core"):
    page.get_by_role("tab", name="Memory", exact=True).click()
    selected = page.get_by_role("combobox", name="Image", exact=True)
    expect(selected).to_be_enabled()
    selected.select_option(study[source]["id"])
    page.get_by_role("combobox", name="Run", exact=True).select_option(study[run]["id"])


def _native_origin(page, study, run, plugin):
    expect(page.get_by_role("tab", name="Analyses", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    origin = page.evaluate("currentAnalysis().source_info.memory")
    assert (
        origin["source"]["id"],
        origin["source"]["sha256"],
        origin["run_id"],
        origin["plugin_id"],
    ) == (
        study["alpha"]["id"],
        study["alpha"]["sha256"],
        run["id"],
        plugin,
    )
    result = next(item for item in run["record"]["results"] if item["plugin_id"] == plugin)
    assert page.evaluate("currentAnalysis().recorded_path") == result["recorded_path"]


def test_record_pagers_reset_on_plugin_change_and_return_to_the_exact_published_row(
    server, memory_study
):
    study = memory_study
    with browser_page(server[0], study["name"], width=1440) as page:
        _open_memory(page, study)
        page.get_by_role("tab", name="Explore", exact=True).click()
        page.get_by_role("button", name="All plugin records", exact=True).click()
        selector = page.get_by_role("combobox", name="Published plugin result", exact=True)
        expect(selector).to_contain_text("Alpha audit · 85 rows")
        assert "Beta" not in " ".join(selector.locator("option").all_text_contents())
        audit_key = selector.locator("option", has_text="Alpha audit ·").get_attribute("value")
        process_key = selector.locator("option", has_text="Alpha processes ·").get_attribute(
            "value"
        )
        table = page.get_by_role("table", name="Published plugin records", exact=True)
        selector.select_option(audit_key)
        expect(table.locator("tbody tr").first).to_contain_text("alpha-audit-001")
        expect(table.locator("tbody tr")).to_have_count(40)
        page.get_by_role("button", name="Next records", exact=True).click()
        expect(table.locator("tbody tr").first).to_contain_text("alpha-audit-041")
        assert table.locator("tbody tr td:nth-child(2)").all_text_contents() == [
            str(i) for i in range(41, 81)
        ]
        page.get_by_role("button", name="Previous records", exact=True).click()
        expect(table.locator("tbody tr").first).to_contain_text("alpha-audit-001")
        page.get_by_role("button", name="Next records", exact=True).click()
        expect(table.locator("tbody tr").first).to_contain_text("alpha-audit-041")
        selector.select_option(process_key)
        expect(table.locator("tbody tr").first).to_contain_text("alpha-proc-001")
        expect(page.get_by_role("button", name="Previous records", exact=True)).to_be_disabled()
        selector.select_option(audit_key)
        expect(table.locator("tbody tr").first).to_contain_text("alpha-audit-001")
        page.get_by_role("button", name="Next records", exact=True).click()
        target = table.get_by_role("row").filter(has_text="alpha-audit-062")
        target.scroll_into_view_if_needed()
        for label in ("Show on graph", "Open source row"):
            assert target.get_by_role("button", name=label, exact=True).evaluate("""element => {
              const button = element.getBoundingClientRect();
              const cell = element.closest('td').getBoundingClientRect();
              return button.left >= cell.left && button.right <= cell.right
                && button.top >= cell.top && button.bottom <= cell.bottom;
            }""")
        target.get_by_role("button", name="Show on graph", exact=True).click()
        canvas = page.get_by_role("region", name="Process graph canvas")
        expect(canvas.get_by_role("button", name="alpha-audit-062", exact=True)).to_be_focused()
        page.get_by_role("button", name="All plugin records", exact=True).click()
        expect(selector).to_have_value(audit_key)
        expect(target).to_contain_text("alpha-audit-062")
        target.get_by_role("button", name="Open source row", exact=True).click(timeout=5000)
        expect(page.locator('#body tr[data-row="62"]')).to_be_focused()
        expect(page.locator('#body tr[data-row="62"]')).to_contain_text("marker-062")
        _native_origin(page, study, study["core"], CUSTOM)
        page.get_by_role("button", name="← Back to Explore", exact=True).click()
        expect(selector).to_have_value(audit_key)
        expect(target).to_contain_text("alpha-audit-062")
        expect(page.get_by_role("button", name="Previous records", exact=True)).to_be_enabled()
        page.get_by_role("button", name="← Graph", exact=True).click()
        canvas = page.get_by_role("region", name="Process graph canvas")
        expect(canvas.get_by_role("button", name="alpha-audit-062", exact=True)).to_have_attribute(
            "aria-pressed", "true"
        )
        scope = page.get_by_role("combobox", name="Explore scope", exact=True)
        kind = page.get_by_role("combobox", name="Graph record type", exact=True)
        expect(scope).to_have_value("source")
        page.get_by_role("button", name="Reset view", exact=True).click()
        expect(scope).to_have_value("source")
        expect(kind).to_have_value("")
        expect(canvas.get_by_role("button", name="alpha-audit-062", exact=True)).to_have_count(0)
        kind.select_option("process")
        expect(kind).to_have_value("process")
        page.get_by_role("searchbox", name="Filter processes", exact=True).fill("alpha-proc-105")
        canvas.get_by_role("button", name="alpha-proc-105 · PID 1105", exact=True).click()
        detail = page.get_by_role("complementary", name="Selected process")
        detail.get_by_role("button", name="Open source row 105", exact=True).click()
        expect(page.locator('#body tr[data-row="105"]')).to_be_focused()
        expect(page.locator('#body tr[data-row="105"]')).to_contain_text("alpha-proc-105")
        _native_origin(page, study, study["core"], PSLIST)


def test_graph_refresh_uses_the_new_image_run_without_carrying_it_into_selected_run_or_other_image(
    server, memory_study
):
    study = memory_study
    with browser_page(server[0], study["name"], width=1440) as page:
        _open_memory(page, study, run="net")
        page.get_by_role("tab", name="Explore", exact=True).click()
        canvas = page.get_by_role("region", name="Process graph canvas")
        expect(canvas.locator(".memory-explore-node")).to_have_count(96)
        page.get_by_role("button", name="Next graph page", exact=True).click()
        expect(
            canvas.get_by_role("button", name="alpha-proc-105 · PID 1105", exact=True)
        ).to_be_visible()
        page.get_by_role("button", name="Previous graph page", exact=True).click()
        expect(canvas.locator(".memory-explore-node")).to_have_count(96)
        expect(
            canvas.get_by_role("button", name="alpha-proc-105 · PID 1105", exact=True)
        ).to_have_count(0)
        page.get_by_role("combobox", name="Graph record type", exact=True).select_option("socket")
        page.get_by_role("searchbox", name="Filter processes", exact=True).fill("203.0.113.10")
        socket = canvas.get_by_role("button", name="192.0.2.10 → 203.0.113.10", exact=True)
        socket.click()
        details = page.get_by_role("complementary", name="Selected artifact")
        expect(details).to_contain_text("203.0.113.10")
        page.get_by_role("button", name="Zoom out", exact=True).click()
        expect(page.get_by_label("Zoom level", exact=True)).to_have_text("80%")
        page.get_by_role("button", name="Fit graph", exact=True).click()
        expect(socket).to_have_attribute("aria-pressed", "true")
        expect(details).to_contain_text("Open source row 1")

        fresh = _publish(
            server,
            study["case"],
            study["alpha"],
            13,
            [
                (NETSCAN, "Alpha renewed connections", study["network"]("203.0.113.99")),
            ],
            attempt=2,
        )
        page.get_by_role("button", name="Refresh graph", exact=True).click()
        expect(page.get_by_role("combobox", name="Graph record type", exact=True)).to_be_visible()
        page.get_by_role("searchbox", name="Filter processes", exact=True).fill("203.0.113.99")
        latest = canvas.get_by_role("button", name="192.0.2.10 → 203.0.113.99", exact=True)
        expect(latest).to_be_visible()
        expect(socket).to_have_count(0)
        latest.click()
        page.get_by_role("complementary", name="Selected artifact").get_by_role(
            "button", name="Open source row 1", exact=True
        ).click()
        expect(page.locator('#body tr[data-row="1"]')).to_be_focused()
        expect(page.locator('#body tr[data-row="1"]')).to_contain_text("203.0.113.99")
        _native_origin(page, study, fresh, NETSCAN)
        page.get_by_role("button", name="← Back to Explore", exact=True).click()
        scope = page.get_by_role("combobox", name="Explore scope", exact=True)
        scope.select_option("run")
        expect(socket).to_be_visible()
        expect(latest).to_have_count(0)
        expect(
            canvas.get_by_role("button", name="alpha-proc-105 · PID 1105", exact=True)
        ).to_have_count(0)
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="Refresh", exact=True).click()
        runs = page.get_by_role("combobox", name="Run", exact=True)
        expect(runs.locator(f'option[value="{fresh["id"]}"]')).to_have_count(1)
        expect(runs).to_have_value(study["net"]["id"])
        page.get_by_role("combobox", name="Image", exact=True).select_option(study["beta"]["id"])
        expect(runs).to_have_value(study["beta_run"]["id"])
        expect(
            canvas.get_by_role("button", name="beta-proc-105 · PID 1105", exact=True)
        ).to_be_visible()
        expect(
            canvas.get_by_role("button", name="192.0.2.10 → 198.51.100.77", exact=True)
        ).to_be_visible()
        expect(canvas).not_to_contain_text("alpha-proc")
        expect(canvas).not_to_contain_text("203.0.113.99")
        expect(scope).to_have_value("source")
        persisted = httpx.get(study["endpoint"] + "/runs/" + fresh["id"]).raise_for_status().json()
        assert (persisted["source_id"], persisted["attempt"]) == (study["alpha"]["id"], 2)


def test_same_named_files_journal_refresh_and_indicator_export_keep_the_selected_image(
    server, memory_study
):
    study = memory_study
    httpx.post(
        study["endpoint"] + "/indicators",
        json={
            "source_id": study["alpha"]["id"],
            "kind": "ip",
            "value": "203.0.113.66",
            "label": "Alpha peer",
        },
    ).raise_for_status()
    with browser_page(server[0], study["name"], width=1440) as page:
        _open_memory(page, study)
        result_scope = page.get_by_role("combobox", name="Plugin result status", exact=True)
        result_scope.select_option("issues")
        expect(page.locator("#memory-result-rows tr")).to_have_count(1)
        expect(page.locator("#memory-result-rows")).to_contain_text("Alpha modules")
        result_scope.select_option("open")
        expect(page.locator("#memory-result-rows tr")).to_have_count(2)
        expect(page.locator("#memory-result-rows")).not_to_contain_text("Alpha modules")
        with page.expect_download() as downloaded:
            page.get_by_role("link", name="Download CSV for Alpha audit", exact=True).click()
        assert downloaded.value.path().read_bytes() == study["core"]["bodies"][CUSTOM]

        page.get_by_role("tab", name="Extracted files", exact=True).click()
        inventory = page.get_by_role("table", name="Extracted files", exact=True)
        expect(inventory.locator("tbody tr")).to_have_count(1)
        with page.expect_download() as downloaded:
            inventory.get_by_role("link", name="slice.bin", exact=True).click()
        assert downloaded.value.path().read_bytes() == b"alpha:core:bytes"
        page.get_by_role("checkbox", name="All runs for this image", exact=True).check()
        expect(inventory.locator("tbody tr")).to_have_count(2)
        net_file = inventory.locator(f'a[href*="/runs/{study["net"]["id"]}/files/"]')
        with page.expect_download() as downloaded:
            net_file.click()
        assert downloaded.value.path().read_bytes() == b"alpha:network:bytes"
        page.get_by_role("combobox", name="Image", exact=True).select_option(study["beta"]["id"])
        expect(inventory.locator("tbody tr")).to_have_count(1)
        expect(inventory).to_contain_text(hashlib.sha256(b"beta:owned:bytes").hexdigest())
        with page.expect_download() as downloaded:
            inventory.get_by_role("link", name="slice.bin", exact=True).click()
        assert downloaded.value.path().read_bytes() == b"beta:owned:bytes"

        page.get_by_role("button", name="Run journal…", exact=True).click()
        journal = page.get_by_role("dialog", name="Memory run journal", exact=True)
        expect(journal).to_contain_text("beta.raw")
        journal.get_by_role("button", name="Next page", exact=True).click()
        expect(journal.locator("#memory-journal-rows tr")).to_have_count(2)
        expect(journal).to_contain_text("beta.raw outcome 051")
        record = json.loads(study["beta_run"]["path"].read_text())
        record["events"].append(
            {
                "sequence": 53,
                "plugin_id": PSLIST,
                "status": "complete",
                "time": record["created"],
                "message": "beta.raw durable added outcome 053",
            }
        )
        _save_record(study["beta_run"]["path"], record)
        journal.get_by_role("button", name="Refresh journal", exact=True).click()
        expect(journal.locator("#memory-journal-rows tr")).to_have_count(3)
        expect(journal).to_contain_text("beta.raw durable added outcome 053")
        journal.get_by_role("button", name="Previous page", exact=True).click()
        expect(journal.locator("#memory-journal-rows tr")).to_have_count(50)
        expect(journal).not_to_contain_text("alpha.raw")
        journal.get_by_role("button", name="Close", exact=True).click()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="Track indicator…", exact=True).click()
        indicator = page.get_by_role("dialog", name="Track memory indicator", exact=True)
        indicator.get_by_label("Indicator type", exact=True).select_option("ip")
        indicator.get_by_label("Indicator value", exact=True).fill("203.0.113.77")
        indicator.get_by_label("Indicator label", exact=True).fill("Beta peer after file review")
        indicator.get_by_label("Indicator description", exact=True).fill(
            "Beta image, not the alpha homonym."
        )
        indicator.get_by_role("button", name="Track", exact=True).click()
        expect(indicator).to_be_hidden()
        page.locator("#memory-image-menu > summary").click()
        page.get_by_role("button", name="Track indicator…", exact=True).click()
        with page.expect_download() as downloaded:
            indicator.get_by_role("link", name="Export source as STIX", exact=True).click()
        bundle = json.loads(downloaded.value.path().read_text())
        assert [item["pattern"] for item in bundle["objects"]] == [
            "[ipv4-addr:value = '203.0.113.77']"
        ]
        assert bundle["objects"][0]["description"] == "Beta image, not the alpha homonym."
        assert {item["external_id"] for item in bundle["objects"][0]["external_references"]} == {
            study["case"],
            study["beta"]["id"],
        }
        indicator.get_by_role("button", name="View case indicators", exact=True).click()
        tracked = page.locator("#indicator-rows tr", has_text="203.0.113.77")
        expect(tracked).to_contain_text("beta.raw")
        expect(tracked).to_contain_text("Beta peer after file review")
        saved = (
            httpx.get(
                study["endpoint"] + "/indicators",
                params={
                    "source_id": study["beta"]["id"],
                },
            )
            .raise_for_status()
            .json()["indicators"]
        )
        assert [item["value"] for item in saved] == ["203.0.113.77"]
        assert saved[0]["observations"][0]["memory"]["source_sha256"] == study["beta"]["sha256"]
        events = (
            httpx.get(
                study["endpoint"] + f"/runs/{study['beta_run']['id']}/events",
                params={
                    "after": 52,
                },
            )
            .raise_for_status()
            .json()["events"]
        )
        assert events[0]["message"] == "beta.raw durable added outcome 053"
