"""Exercise both shipped detection engines on the pack's public DeepBlueCLI System log."""

import json
from uuid import uuid4

import httpx
import pytest
from conftest import SERVER_PACK, URL, create_case, import_path, unique

EVTX = f"{SERVER_PACK}/01-Windows/01-Collecte-principale/EvtxECmd"
SOURCE_HASH = "7645e96c6d778f96d60ce2a6f209cc4202385c9d87cc077139921270a8e9bb23"


@pytest.fixture(scope="module")
def event_log():
    name = unique("Public System log")
    case = create_case(name)
    job = import_path(case, EVTX)
    assert job["status"] == "complete", job
    return name, case


def detection_page(page):
    page.click("#tab-findings")
    page.click('[data-finding-view="hayabusa"]')


def get(path):
    response = httpx.get(f"{URL}{path}", timeout=60)
    response.raise_for_status()
    return response.json()


def test_a_new_hayabusa_rule_finds_the_exact_public_event(
    event_log, browse, record_testsuite_property
):
    name, case = event_log
    suffix = uuid4().hex[:12]
    filename = f"qualification-{suffix}.yml"
    title = f"Qualification log clear {suffix}"
    with browse(name) as page:
        detection_page(page)
        page.click("#detrules-open")
        page.get_by_role("button", name="New rule").click()
        page.get_by_label("Rule file name").fill(filename)
        editor = page.get_by_label("Detection rule source")
        rule = editor.input_value().replace("Local service installation", title)
        rule = rule.replace("level: informational", "level: high").replace(
            "EventID: 7045", "EventID: 104"
        )
        editor.fill(rule)
        page.click("#detrules-save")
        try:
            page.wait_for_function(
                "document.getElementById('detrules-note').textContent.includes('created')"
            )
            page.keyboard.press("Escape")
            page.select_option("#hayabusa-level", "high")
            page.click("#hayabusa-run")
            page.wait_for_function(
                "document.getElementById('hayabusa-summary').textContent.includes('finding(s)')",
                timeout=300000,
            )
            finding = page.locator("#hayabusa-rows tr").filter(has_text=title)
            finding.wait_for(timeout=30000)
            findings = get(f"/api/cases/{case}/findings")["groups"]
            group = next(group for group in findings if group["title"] == title)
            assert group["count"] == 1, group
            index, sample = group["analysis"], group["samples"][0]
            evidence = get(f"/api/cases/{case}/analyses/{index}/rows/{sample}/alert-evidence")
            assert evidence["source"], evidence["message"]
            assert evidence["alert"]["rule"] == title
            source = evidence["source"]
            assert source["file"].endswith("System.evtx")
            assert str(source["record_id"]) == "9252"
            fields = {field["key"]: field for field in evidence["fields"]}
            assert fields["event"]["source"] == "104" and fields["event"]["verified"]
            assert fields["record"]["verified"]
            record_testsuite_property(
                "custom_hayabusa_hit",
                json.dumps(
                    {
                        "case": case,
                        "rule": title,
                        "rule_id": group["rule_id"],
                        "event_id": 104,
                        "record_id": source["record_id"],
                        "source": source["file"],
                        "count": group["count"],
                    }
                ),
            )
        finally:
            httpx.post(f"{URL}/api/rules/{filename}/reset", json={}, timeout=60).raise_for_status()


def test_native_chainsaw_retains_both_hits_and_the_input_hash(
    event_log, browse, record_testsuite_property
):
    name, case = event_log
    with browse(name) as page:
        detection_page(page)
        with page.expect_response(
            lambda response: response.request.method == "POST" and response.url.endswith("/tasks")
        ) as started:
            page.click("#chainsaw-run")
        job = started.value.json()["job"]
        page.wait_for_function(
            "document.getElementById('status').textContent.includes('verified event log(s)')",
            timeout=300000,
        )
        displayed = page.locator("#body tr[data-row]")
        displayed.filter(has_text="System Logs Cleared").wait_for()
        displayed.filter(has_text="Windows Event Log Stopped").wait_for()
        task = get(f"/api/tasks/{job}")
        assert task["status"] == "done", task
        result = task["result"]
        assert (result["rows"], result["files"]) == (2, 1)
        grid = get(f"/api/cases/{case}/analyses/{result['analysis']}/rows")
        rows = [dict(zip(grid["columns"], row, strict=True)) for row in grid["rows"]]
        matched = {
            (row["Chainsaw rule"], str(row["Event ID"]), str(row["Event record ID"]))
            for row in rows
        }
        assert matched == {
            ("System Logs Cleared", "104", "9252"),
            ("Windows Event Log Stopped", "7040", "9263"),
        }
        for row in rows:
            assert row["Source file"].endswith("System.evtx")
            assert row["Source SHA-256"] == SOURCE_HASH
        record_testsuite_property(
            "native_chainsaw_hits",
            json.dumps(
                {
                    "case": case,
                    "job": job,
                    "hits": sorted(matched),
                    "sha256": SOURCE_HASH,
                    "files": result["files"],
                }
            ),
        )
