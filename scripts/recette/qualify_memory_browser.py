"""Verify acquisition, automatic retry and persisted state in Chromium and Firefox."""

import argparse
import json
import re
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from scripts.recette.host_memory import FIXTURES, Host, require, sha256, verify_receipt

URL = "http://127.0.0.1:8080"
FIRST_CONFIRMED_CHUNK = 16 * 1024**2


def qualify(engine, host, capture, digest, family):
    name = f"Real memory upload {engine.name}"
    identifier = host.json("POST", "/api/cases", body={"name": name})["id"]
    endpoint = f"/api/cases/{identifier}/memory"
    interrupted = []
    observed = []

    def fail_one_chunk(route):
        offset = int(route.request.url.rsplit("/", 1)[-1])
        if offset > 0 and not interrupted:
            interrupted.append(offset)
            route.abort("failed")
        else:
            route.continue_()

    def record_resume(request):
        if request.method == "GET" and re.fullmatch(r".*/memory/uploads/[a-f0-9]+", request.url):
            observed.append(request.url)

    with engine.launch() as browser:
        page = browser.new_page(viewport={"width": 1400, "height": 850})
        page.route(f"**/memory/uploads/*/chunks/{FIRST_CONFIRMED_CHUNK}", fail_one_chunk)
        page.on("request", record_resume)
        page.goto(URL)
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=name, exact=True).dblclick()
        page.get_by_role("tab", name="Memory", exact=True).click()
        page.get_by_role("button", name="Add image…", exact=True).click()
        dialog = page.get_by_role("dialog", name="Add memory image")
        dialog.get_by_label("Image operating system").select_option(family)
        dialog.get_by_label("Expected file SHA-256").fill(digest)
        dialog.get_by_label("Memory image file").set_input_files(capture)
        started = time.monotonic()
        dialog.get_by_role("button", name="Add image", exact=True).click()
        image = page.get_by_label("Image", exact=True).locator("option:checked")
        print(
            json.dumps({"upload_started": engine.name, "bytes": capture.stat().st_size}), flush=True
        )
        try:
            expect(image).to_have_text(capture.name, timeout=360000)
        except AssertionError:
            print(
                json.dumps(
                    {
                        "browser": engine.name,
                        "note": page.locator("#memory-image-note").text_content(),
                        "interrupted_offsets": interrupted,
                        "resume_requests": len(observed),
                    }
                ),
                flush=True,
            )
            raise
        elapsed = time.monotonic() - started
        [source] = host.json("GET", endpoint)["sources"]
        verify_receipt(source, family, capture.stat().st_size, digest)
        page.reload(wait_until="load")
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=name, exact=True).dblclick()
        page.get_by_role("tab", name="Memory", exact=True).click()
        expect(image).to_have_text(capture.name, timeout=15000)
    require(len(interrupted) == 1 and observed, "The browser did not recover a dropped chunk")
    return {
        "browser": engine.name,
        "family": family,
        "bytes": capture.stat().st_size,
        "sha256": digest,
        "seconds": elapsed,
        "recovered_offset": interrupted[0],
        "persisted": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--family", choices=tuple(FIXTURES), required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    digest = sha256(args.capture)
    require(digest == FIXTURES[args.family][1], "Wrong reference acquisition")
    host = Host(URL, timeout=25)
    with sync_playwright() as playwright:
        receipts = [
            qualify(engine, host, args.capture, digest, args.family)
            for engine in (playwright.chromium, playwright.firefox)
        ]
    print(json.dumps(receipts, indent=2))
    args.report.write_text(json.dumps(receipts, indent=2) + "\n")


if __name__ == "__main__":
    main()
