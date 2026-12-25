"""The lineage map follows recorded identity back to the original Analyses row."""

import csv
import io
import re

from conftest import make_case

HEADER = (
    "TimeCreated",
    "Computer",
    "EventID",
    "ProcessGuid",
    "Image",
    "ProcessId",
    "ParentProcessGuid",
    "ParentImage",
    "ParentProcessId",
    "CommandLine",
    "TargetFilename",
)
ROOT = "{45130366-bded-4615-bf0f-547b343bc9b1}"
PARENT = "{ca716b82-9a7d-41d9-b181-23a2535f8641}"
SELECTED = "{a9d05f91-a9a1-4d58-ae05-89f2aa3a1c56}"
CHILD = "{a48c6a9c-b7c7-4879-a30c-7c626213940e}"


def _case_csv(parent_guid):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow((*HEADER, "Provider"))
    events = [
        ("2026-10-12T10:00:00Z", "WK-01", 1, ROOT, "explorer.exe", 888, "", "", "", "", ""),
        (
            "2026-10-12T10:00:30Z",
            "WK-01",
            1,
            PARENT,
            "cmd.exe",
            1204,
            ROOT,
            "explorer.exe",
            888,
            "cmd.exe /c audit",
            "",
        ),
        (
            "2026-10-12T10:01:00Z",
            "WK-01",
            1,
            SELECTED,
            "powershell.exe",
            4320,
            parent_guid,
            "cmd.exe",
            1204,
            "powershell -File inventory.ps1",
            "",
        ),
        (
            "2026-10-12T10:01:10Z",
            "WK-01",
            1,
            CHILD,
            "inventory.exe",
            7072,
            SELECTED,
            "powershell.exe",
            4320,
            "inventory.exe --local",
            "",
        ),
        (
            "2026-10-12T10:01:20Z",
            "WK-01",
            11,
            SELECTED,
            "powershell.exe",
            4320,
            "",
            "",
            "",
            "",
            "inventory.json",
        ),
    ]
    writer.writerows((*event, "Microsoft-Windows-Sysmon") for event in events)
    return buffer.getvalue()


def _open_lineage(page, row=3):
    page.locator(f"#body tr[data-row='{row}'] td").nth(4).click(button="right")
    page.locator("#row-menu [data-act='pivot']").click()
    return page.get_by_role("dialog", name="What launched this process?")


def test_lineage_opens_the_verified_parent_source(server):
    from _browser import browser_page
    from playwright.sync_api import expect

    name = "Verified launcher and observed activity"
    make_case(server, name, _case_csv(PARENT))
    with browser_page(server[0], name) as page:
        with page.expect_request("**/api/cases/*/tasks") as started:
            dialog = _open_lineage(page)
        assert started.value.post_data_json == {
            "kind": "process-lineage",
            "params": {"analysis": 0, "row_id": 3},
        }
        anchor = dialog.get_by_role("region", name="Selected process")
        expect(anchor.get_by_role("button", name="powershell.exe")).to_be_visible(timeout=5000)
        ancestors = dialog.get_by_role("region", name="Ancestors")
        expect(ancestors.get_by_role("button", name=re.compile(r"^explorer\.exe"))).to_be_visible()
        expect(ancestors.get_by_role("button", name=re.compile(r"^cmd\.exe"))).to_be_visible()
        children = dialog.get_by_role("region", name="Child processes")
        expect(children.get_by_role("button", name="inventory.exe")).to_be_visible()
        activity = dialog.get_by_role("region", name="Recorded activity")
        expect(activity.get_by_role("button", name="inventory.json", exact=False)).to_be_visible()
        expect(dialog.locator("#lineage-wires .lineage-wire-arrow")).to_have_count(2)
        evidence = dialog.get_by_role("complementary", name="Lineage evidence")
        ancestors.get_by_role("button", name=re.compile(r"^cmd\.exe")).click()
        evidence.get_by_role("button", name="Focus in map").click()
        expect(anchor.get_by_role("button", name="cmd.exe")).to_be_visible()
        expect(children.get_by_role("button", name="powershell.exe")).to_be_visible()
        dialog.get_by_role("button", name="Return to selected record").click()
        expect(anchor.get_by_role("button", name="powershell.exe")).to_be_visible()
        ancestors.get_by_role("button", name="Recorded launch by cmd.exe").click()
        expect(evidence.get_by_text("Observed link", exact=True)).to_be_visible()
        expect(evidence.get_by_text(PARENT, exact=True)).to_have_count(2)
        parent_record = evidence.get_by_role("article").filter(has_text="cmd.exe /c audit")
        with page.expect_response("**/tracking/source?*") as resolved:
            parent_record.get_by_role("button", name="Open in Analyses").click()
        assert resolved.value.json()["reference"]["line"] == 2
        expect(page.locator("#body tr[data-row='2']")).to_be_focused()
        expect(page.locator("#body tr[data-row='2']")).to_contain_text("cmd.exe /c audit")


def test_unanswered_start_clears_the_lineage_job_and_reports_the_error(server):
    from _browser import browser_page
    from playwright.sync_api import expect

    name = "Lineage start timeout"
    make_case(server, name, _case_csv(PARENT))
    with browser_page(server[0], name) as page:
        page.evaluate("""() => {
          const timeout = AbortSignal.timeout.bind(AbortSignal);
          AbortSignal.timeout = ms => timeout(ms === JOB_REQUEST_TIMEOUT ? 1000 : ms);
        }""")
        page.route("**/api/cases/*/tasks", lambda route: None, times=1)
        _open_lineage(page)
        progress = page.locator("#import-progress-modal")
        expect(progress).to_be_visible()
        expect(progress.get_by_text("Waiting for the service to start this job…")).to_be_visible()
        expect(progress.get_by_role("button", name="Stop")).to_be_disabled()
        expect(progress).to_be_hidden(timeout=5000)
        expect(page.locator("#background-jobs")).to_be_hidden()
        expect(page.locator("#status")).to_have_text(
            "The service could not confirm that the job started."
        )
        expect(_open_lineage(page)).to_be_visible()


def test_unanswered_progress_poll_reconnects_to_the_same_lineage_job(server):
    from _browser import browser_page
    from playwright.sync_api import expect

    name = "Lineage progress timeout"
    make_case(server, name, _case_csv(PARENT))
    with browser_page(server[0], name) as page:
        starts = []
        polled = []

        def watch(request):
            if request.method == "POST" and request.url.endswith("/tasks"):
                starts.append(request.url)
            elif re.search(r"/api/tasks/[0-9a-f]{32}$", request.url):
                polled.append(request.url)

        page.on("request", watch)
        page.evaluate("""() => {
          const timeout = AbortSignal.timeout.bind(AbortSignal);
          AbortSignal.timeout = ms => timeout(ms === JOB_REQUEST_TIMEOUT ? 1000 : ms);
        }""")
        page.route(re.compile(r"/api/tasks/[0-9a-f]{32}$"), lambda route: None, times=1)
        dialog = _open_lineage(page)
        progress = page.locator("#import-progress-modal")
        expect(progress.get_by_text("Progress unavailable", exact=False)).to_be_visible()
        expect(progress.get_by_role("button", name="Stop")).to_be_enabled()
        expect(dialog).to_be_visible()
        expect(page.locator("#background-jobs")).to_be_hidden()
        assert len(starts) == 1 and len(polled) >= 2 and len(set(polled)) == 1


def test_unresolved_launcher_is_reported_without_a_parent_edge(server):
    from _browser import browser_page
    from playwright.sync_api import expect

    name = "Reported launcher lacking recorded identity"
    make_case(server, name, _case_csv(""))
    with browser_page(server[0], name) as page:
        dialog = _open_lineage(page)
        ancestors = dialog.get_by_role("region", name="Ancestors")
        expect(ancestors.get_by_text("Parent not established", exact=True)).to_be_visible(
            timeout=5000
        )
        expect(ancestors.locator("dd").get_by_text("cmd.exe", exact=True)).to_be_visible()
        expect(ancestors.get_by_role("button", name="Recorded launch", exact=False)).to_have_count(
            0
        )
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(page.locator("#body tr[data-row='3']")).to_be_focused()


def test_selected_activity_keeps_creation_and_source_record_distinct(server):
    from _browser import browser_page
    from playwright.sync_api import expect

    name = "Trace the selected file activity"
    make_case(server, name, _case_csv(PARENT))
    with browser_page(server[0], name) as page:
        dialog = _open_lineage(page, row=5)
        selection = dialog.get_by_role("region", name="Selected record")
        expect(selection.get_by_role("button", name="inventory.json")).to_be_visible(timeout=5000)
        expect(selection.get_by_role("button", name="Same process identity")).to_be_visible()
        ancestors = dialog.get_by_role("region", name="Ancestors")
        expect(ancestors.get_by_role("button", name="Recorded launch by cmd.exe")).to_be_visible()
        selection.get_by_role("button", name="inventory.json").click()
        evidence = dialog.get_by_role("complementary", name="Lineage evidence")
        evidence.get_by_role("button", name="Open in Analyses").click()
        expect(page.locator("#body tr[data-row='5']")).to_be_focused()


def test_reported_security_parent_shows_candidate_and_both_rows(server):
    from _browser import browser_page
    from playwright.sync_api import expect

    title = "Review the reported Security creator"
    make_case(
        server,
        title,
        "Timestamp,Computer,Channel,EventID,NewProcessId,NewProcessName,ProcessId,ParentProcessName\n"
        "2026-10-12T10:00:00Z,WK-01,Security,4688,42,console.exe,4,system.exe\n"
        "2026-10-12T10:01:00Z,WK-01,Security,4688,55,child.exe,0x2a,console.exe\n",
    )
    with browser_page(server[0], title) as page:
        dialog = _open_lineage(page, row=2)
        ancestors = dialog.get_by_role("region", name="Ancestors")
        expect(ancestors.get_by_text("Parent reported by this row", exact=True)).to_be_visible(
            timeout=5000
        )
        expect(ancestors.get_by_text("console.exe", exact=True).first).to_be_visible()
        expect(ancestors.get_by_role("button", name="Recorded launch", exact=False)).to_have_count(
            0
        )
        ancestors.get_by_role("button", name="Inspect candidate").click()
        evidence = dialog.get_by_role("complementary", name="Lineage evidence")
        expect(evidence.get_by_text("PID candidate", exact=True)).to_be_visible()
        buttons = evidence.get_by_role("button", name="Open in Analyses")
        expect(buttons).to_have_count(2)
        buttons.first.click()
        expect(page.locator("#body tr[data-row='1']")).to_be_focused()


def test_correlated_parent_and_service_context_open_their_own_sources(server):
    from _browser import browser_page
    from playwright.sync_api import expect

    title = "Independent evidence for a blank parent"
    make_case(
        server,
        title,
        "TimeCreated,Computer,Channel,EventID,NewProcessId,NewProcessName,ProcessId,ParentProcessName,ProcessName,ServiceName,PathName\n"
        "2026-10-12T10:00:00Z,WK-01,Security,4688,42,child.exe,77,shell.exe,,,\n"
        "2026-10-12T10:01:00Z,WK-01,,,,,42,,child.exe,,\n"
        ",WK-01,,,,,,,,ExampleService,child.exe --service\n",
    )
    with browser_page(server[0], title) as page:
        dialog = _open_lineage(page, row=2)
        report = dialog.get_by_role("button", name="Inspect matching child record")
        expect(report).to_be_visible(timeout=5000)
        report.click()
        evidence = dialog.get_by_role("complementary", name="Lineage evidence")
        expect(evidence.get_by_text("shell.exe", exact=True)).to_be_visible()
        expect(evidence.get_by_role("button", name="Open in Analyses")).to_have_count(2)
        dialog.get_by_role("button", name="Windows service · ExampleService").click()
        expect(evidence.get_by_text("Configuration record", exact=True)).to_be_visible()
        evidence.get_by_role("button", name="Open in Analyses").click()
        expect(page.locator("#body tr[data-row='3']")).to_be_focused()
