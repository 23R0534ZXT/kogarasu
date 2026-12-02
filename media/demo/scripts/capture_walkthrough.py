"""Recreate the film's screen captures by operating a fresh local Kogarasu Host."""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

DEMO = Path(__file__).resolve().parents[1]
REPO = DEMO.parents[1]
VIEWPORT = {"width": 1384, "height": 720}
NAME = "LAB-07 inventory review"
ZONE = "Europe/Paris"
NOTE = "Verify collector.exe as the launcher."
FINDING = "The source record identifies collector.exe as the parent of inventory.exe on LAB-07."


def wait_for_host(base, process=None):
    with httpx.Client(timeout=2, trust_env=False) as client:
        for _ in range(120):
            if process and process.poll() is not None:
                raise RuntimeError("The demo Host exited during startup")
            try:
                client.get(f"{base.rstrip('/')}/health").raise_for_status()
                return
            except httpx.TransportError:
                time.sleep(0.15)
    raise RuntimeError("The demo Host did not start")


@contextmanager
def temporary_host(folder):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "fireblade.web",
            "serve",
            "--root",
            "cases",
            "--plugins",
            "plugins",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=folder,
        env={**os.environ, "FIREBLADE_UPDATE_CHECK": "off"},
    )
    try:
        wait_for_host(base, process)
        yield base
    finally:
        process.terminate()
        process.wait(timeout=15)


def menu(page, group, action):
    page.click(f'[data-menu="{group}"]')
    page.click(f'.menu.show [data-act="{action}"]')


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def choose_file(page, path):
    page.locator('.toolbar [data-act="import-evidence"]').click()
    page.locator('#import-source-modal [data-act="import-file"]').click()
    page.set_input_files("#preview-input", str(path))
    expect(page.locator("#preview-import")).to_be_enabled(timeout=10000)


def record_case(page, capture):
    menu(page, "case", "new-case")
    page.fill("#case-name", NAME)
    page.fill(
        "#case-description",
        "Verify the launcher and collection time for the morning inventory run.",
    )
    page.select_option("#case-environment", "windows")
    zone = page.get_by_label("Display time zone", exact=True)
    zone.fill(ZONE)
    zone.press("Tab")
    capture("case", zone)
    page.click("#case-confirm")
    expect(page.locator("#casecombo-label")).to_have_text(NAME)


def record_checklist(page, capture):
    page.click("#tab-actions")
    checklist = page.locator("#artifact-checklist")
    checklist.locator("summary").click()
    page.select_option("#checklist-platform", "Windows")
    capture("checklist-before", checklist.locator("summary"))
    button(checklist, "Windows event logs").click()
    review = page.locator("#artifact-review-modal")
    review.get_by_label("Review status").select_option("in_progress")
    review.get_by_label("Evidence or notes").fill(
        "Compare the process records with the shift notes."
    )
    button(review, "Save review").click()
    item = button(checklist, "Windows event logs").locator("..")
    expect(item).to_contain_text("In progress")
    capture("checklist", item)
    checklist.locator("summary").click()
    page.click("#tab-analyses")


def record_intake(page, capture):
    from tests.core.test_bitlocker import RECOVERY_PASSWORD

    choose_file(page, DEMO / "fixtures/shift-notes.txt")
    capture("text-before", page.locator("#preview-import"))
    page.click("#preview-import")
    expect(page.locator("#body")).to_contain_text("scheduled", timeout=20000)
    notes_row = page.locator("#body tr[data-row]").filter(has_text="scheduled")
    notes_row.get_by_text("LAB-07", exact=True).click()
    capture("text", notes_row.get_by_text("Morning inventory scheduled", exact=False).last)
    page.get_by_role("tab", name="Disk explorer").click()
    page.fill("#image-source", "lab-volume.E01")
    page.click("#image-open")
    expect(page.locator("#image-status")).to_contain_text("BitLocker")
    recovery = page.locator("#image-recovery-key")
    recovery.fill(RECOVERY_PASSWORD)
    assert recovery.get_attribute("type") == "password"
    capture("disk-before", recovery)
    page.click("#image-open")
    for folder in ("VAR/", "LOG/"):
        button(page, folder).click()
    record = page.get_by_role("row").filter(
        has=page.get_by_role("cell", name="AUTH.LOG", exact=True)
    )
    record.get_by_role("button", name="Preview").click()
    expect(page.locator("#image-preview")).to_contain_text("Accepted publickey")
    capture("disk", page.locator("#image-preview-title"))
    page.click("#tab-analyses")
    choose_file(page, DEMO / "fixtures/inventory.csv")
    page.click("#preview-import")
    page.locator("#tree .node.child").filter(has_text="inventory.csv").click(timeout=20000)
    process = page.locator("#body tr[data-row='3'] [data-cell='2']")
    expect(process).to_have_text("inventory.exe", timeout=20000)
    process.click()
    capture("grid-before", process)


def record_checklist_evidence(page, capture):
    page.click("#tab-actions")
    page.click('[data-sub="actions"]')
    checklist = page.locator("#artifact-checklist")
    checklist.locator("summary").click()
    execution = button(checklist, "Execution")
    capture("grid", execution)
    execution.click()
    dialog = page.get_by_role("dialog", name="Execution evidence")
    candidates = dialog.get_by_role("region", name="Candidate artifact records")
    event = (
        candidates.get_by_role("article").filter(has_text="inventory.csv").filter(has_text="line 3")
    )
    expect(event).to_have_count(1)
    expect(event).to_contain_text("inventory.exe")
    source = button(event, "Open source row")
    source.scroll_into_view_if_needed()
    capture("checklist-evidence-before", event)
    source.click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#tab-analyses")).to_have_attribute("aria-selected", "true")
    launch = page.locator("#body tr.sel[data-row='3']")
    expect(launch.locator("[data-cell='2']")).to_have_text("inventory.exe")
    expect(launch).to_contain_text("collector.exe")
    capture("checklist-evidence", launch.locator("[data-cell='2']"))


def record_marks(page, capture):
    launch = page.locator("#body tr[data-row='3']")
    note = launch.get_by_role("button", name="Edit row note")
    note.click()
    page.get_by_role("textbox", name="Bookmark note", exact=True).fill(NOTE)
    button(page, "Save note").click()
    expect(note).to_have_text(NOTE)
    capture("bookmark-before", note)
    button(page, "Case bookmarks").click()
    case_marks = page.get_by_role("dialog", name="Case bookmarks")
    marked = case_marks.get_by_role("row").filter(has_text=NOTE)
    capture("bookmark", marked)
    marked.get_by_role("button", name="Open in analysis").click()
    address = page.locator("#body tr[data-row='5']").get_by_text("192.0.2.24", exact=True)
    address.click(button="right")
    save = button(page, "Add as indicator")
    capture("indicator-before", save)
    save.click()
    expect(page.locator("#status")).to_contain_text("192.0.2.24")
    page.click("#tab-actions")
    page.click('[data-sub="indicators"]')
    indicator = page.locator("#indicator-rows tr").filter(has_text="192.0.2.24")
    capture("indicator", indicator)


def record_time(page, capture):
    page.click("#tab-timeline")
    page.click("#timeline-build")
    events = page.locator("#timeline-rows tr[data-tl-row]")
    expect(events.first).to_be_visible(timeout=30000)
    page.wait_for_function("!timelineState.loading")
    page.locator("#import-progress-modal").wait_for(state="hidden")
    capture("timeline", page.locator("#timeline-info"))
    page.get_by_text("Source clocks", exact=True).click()
    notes = page.locator(".tsrc").filter(has_text="shift-notes.txt")
    column = notes.get_by_role("combobox", name="Date column", exact=False)
    column.select_option(label="LocalTime")
    zone = notes.get_by_label("Time zone for", exact=False)
    zone.fill(ZONE)
    zone.press("Tab")
    preview = notes.locator(".clock-preview")
    expect(preview).to_contain_text("08:14:00")
    expect(preview).to_contain_text("10:14:00")
    capture("clock", preview)
    page.get_by_text("Source clocks", exact=True).click()


def record_graphs(page, capture):
    page.click("#tab-analyses")
    process = page.locator("#body tr[data-row='3'] [data-cell='2']")
    process.click(button="right")
    page.locator("#row-menu [data-act='pivot']").click()
    dialog = page.get_by_role("dialog", name="What launched this process?")
    parent = dialog.get_by_role("button", name="Recorded launch by collector.exe")
    parent.wait_for(timeout=15000)
    capture("lineage-before", parent)
    parent.click()
    proof = dialog.get_by_role("complementary", name="Lineage evidence")
    expect(proof).to_contain_text("collector.exe")
    capture("lineage", proof.get_by_text("Observed link", exact=True))
    page.keyboard.press("Escape")
    # Tag the two actual source records so their case correlation has supporting evidence.
    for row in (3, 5):
        mark = page.locator(f"#body tr[data-row='{row}'] .markcell .cb")
        mark.click()
        mark.and_(page.locator(".quick-mark")).wait_for()
    process.click()
    menu(page, "findings", "show-graph")
    page.get_by_label("Graph scope").select_option("correlations")
    evidence = page.get_by_role("complementary", name="Correlation evidence")
    source = evidence.get_by_role("button", name="Open source row", exact=False).first
    source.wait_for()
    capture("correlations", source)
    page.get_by_label("Graph scope").select_option(label="My graphs")
    page.get_by_label("Graph name").fill("Inventory launch")
    for name in ("inventory.exe", "collector.exe"):
        page.get_by_label("New node name").fill(name)
        button(page, "Add node").click()
        if name == "inventory.exe":
            button(page, "Attach selected analysis row").click()
    page.get_by_label("Connect to").select_option(label="inventory.exe")
    page.get_by_label("Relationship label").fill("launched")
    capture("canvas-before", page.get_by_label("Relationship label"))
    button(page, "Connect nodes").click()
    canvas = page.get_by_role("region", name="Diagram canvas")
    area = canvas.bounding_box()
    for label, x, y in (("collector.exe", 0.22, 0.28), ("inventory.exe", 0.67, 0.53)):
        node = canvas.get_by_role("button", name=label, exact=True).bounding_box()
        page.mouse.move(node["x"] + node["width"] / 2, node["y"] + node["height"] / 2)
        page.mouse.down()
        page.mouse.move(area["x"] + area["width"] * x, area["y"] + area["height"] * y, steps=8)
        page.mouse.up()
    with page.expect_response("**/graph/diagrams") as response:
        button(page, "Save graph").click()
    assert response.value.ok
    capture("canvas", canvas.get_by_role("button", name="inventory.exe", exact=True))


def record_handoff(page, capture):
    page.click("#tab-actions")
    page.click('[data-sub="actions"]')
    open_checklist = page.locator("#artifact-checklist[open]")
    if open_checklist.count():
        open_checklist.locator("summary").click()
    title = "Confirm the LAB-07 collection time"
    page.fill("#action-title", title)
    page.click("#action-add")
    action = page.locator("#action-rows tr").filter(has_text=title)
    action.dblclick()
    page.fill("#ae-person", "Casey")
    page.fill("#ae-machine", "LAB-07")
    page.select_option("#ae-status", "done")
    page.fill("#ae-detail", "Compared the original UTC with the Paris display clock.")
    capture("tracking-before", page.locator("#ae-status"))
    page.click("#ae-save")
    expect(action).to_contain_text("Casey")
    capture("tracking", action)
    page.locator("#sub-actions").get_by_role("button", name="Client report drafts").click()
    page.click("#draft-new")
    page.fill("#draft-create-title", "LAB-07 | Inventory review")
    page.click("#draft-create-submit")
    editor = page.frame_locator("#draft-editor").locator("body[contenteditable]")
    editor.wait_for()
    findings = button(page.get_by_role("navigation", name="Report sections"), "Overall findings")
    findings.click()
    capture("draft-before", findings)
    editor.locator("p:visible").first.click(click_count=3)
    page.keyboard.insert_text(FINDING)
    page.click("#draft-save")
    expect(page.locator("#draft-status")).to_contain_text("Saved")
    capture("draft", editor.get_by_text(FINDING, exact=True))
    page.click("#draft-open-export")
    button(page, "Export HTML").click()
    link = page.locator('#draft-export-result a[href$=".html"]')
    expect(link).to_be_visible()
    exported = page.request.get(link.get_attribute("href"))
    assert exported.ok and FINDING in exported.text()
    capture("export", link)


def capture_film(base, destination, steps):
    destination.mkdir(parents=True, exist_ok=True)
    boxes = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("FIREBLADE_CHROMIUM"))
        page = browser.new_page(viewport=VIEWPORT, device_scale_factor=1.25, base_url=base)
        page.set_default_timeout(6000)
        page.goto(base)
        page.wait_for_selector("#menubar")

        def capture(name, target):
            target.wait_for()
            page.mouse.move(1, 1)
            # Capture only the app viewport. Bounds and pixels come from the same layout.
            bounds = target.bounding_box()
            width, height = VIEWPORT["width"], VIEWPORT["height"]
            x0, y0 = max(0, bounds["x"] - 2), max(0, bounds["y"] - 2)
            x1 = min(width, bounds["x"] + bounds["width"] + 2)
            y1 = min(height, bounds["y"] + bounds["height"] + 2)
            if x1 <= x0 or y1 <= y0:
                raise ValueError(f"{name} focus target is outside the viewport")
            boxes[name] = dict(
                left=round(100 * x0 / width, 3),
                top=round(100 * y0 / height, 3),
                width=round(100 * (x1 - x0) / width, 3),
                height=round(100 * (y1 - y0) / height, 3),
            )
            frame = page.screenshot(animations="disabled", caret="hide")
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-i",
                    "pipe:0",
                    "-c:v",
                    "libwebp",
                    "-lossless",
                    "1",
                    "-threads",
                    "1",
                    str(destination / f"{name}.webp"),
                ],
                input=frame,
                check=True,
            )
            print(name, flush=True)

        try:
            for step in steps:
                step(page, capture)
        finally:
            browser.close()
    return boxes


def record_complete(repo=REPO, host_url=None):
    with tempfile.TemporaryDirectory(prefix="kogarasu-demo-") as tmp:
        folder = Path(tmp)
        if host_url:
            wait_for_host(host_url)
            response = httpx.get(f"{host_url.rstrip('/')}/api/cases", trust_env=False)
            response.raise_for_status()
            library = response.json()
            if library["cases"] or library["errors"]:
                raise ValueError("Record the demo in a fresh Host with an empty case library.")
        else:
            shutil.copyfile(
                repo / "tests/fixtures/disks/bitlocker-fat.E01", folder / "lab-volume.E01"
            )
        host_context = nullcontext(host_url) if host_url else temporary_host(folder)
        with host_context as host:
            bounds = capture_film(
                host,
                folder / "frames",
                (
                    record_case,
                    record_checklist,
                    record_intake,
                    record_checklist_evidence,
                    record_marks,
                    record_time,
                    record_graphs,
                    record_handoff,
                ),
            )
        chapters = json.loads((DEMO / "src/walkthrough.json").read_text())
        expected = {shot["id"] for chapter in chapters for shot in chapter["shots"]} - {
            "opening",
            "closing",
        }
        if missing := expected.difference(bounds):
            raise RuntimeError(f"Missing walkthrough captures: {sorted(missing)}")
        destination = DEMO / "public/walkthrough"
        destination.mkdir(exist_ok=True)
        for frame in (folder / "frames").glob("*.webp"):
            shutil.copyfile(frame, destination / frame.name)
        (DEMO / "src/walkthrough-focus.json").write_text(json.dumps(bounds, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host-url", help="URL of an empty Host with the training disk at lab-volume.E01"
    )
    record_complete(host_url=parser.parse_args().host_url)
