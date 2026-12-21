"""Private inbox rendering with synthetic identity/API fixtures; not a live-login proof."""

import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect, sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("width", [390, 760, 1400])
def test_private_inbox_wraps_long_reports_and_keeps_actions_usable(width):
    rendered = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            """import worker from './deploy/feedback/worker/index.js';
            const env = {FEEDBACK_OWNER_EMAIL: 'owner@example.test',
              DB: {prepare() {return {async first() {return 'fixture-owner'}}}}};
            const request = new Request('https://feedback.example.test/inbox', {headers: {
              'oai-authenticated-user-id': 'fixture-owner',
              'oai-authenticated-user-email': 'owner@example.test'}});
            const response = await worker.fetch(request, env);
            if (response.status !== 200) throw Error('Fixture inbox did not render');
            process.stdout.write(await response.text());""",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    row = {
        "id": "b" * 32,
        "kind": "bug",
        "message": "x" * 150 + "\nA complete report <b>rendered as text</b>",
        "contact": "a" * 220 + "@example.test",
        "version": "0.18.2",
        "created_at": 1000,
        "status": "new",
    }
    changed = []

    def route(request_route):
        request = request_route.request
        path = urlsplit(request.url).path
        if path == "/inbox":
            request_route.fulfill(content_type="text/html", body=rendered.stdout)
        elif path == "/api/inbox":
            request_route.fulfill(json={"items": [row], "next": None})
        elif path == "/api/inbox/" + row["id"] and request.method == "POST":
            changed.append(request.post_data_json)
            row["status"] = changed[-1]["status"]
            request_route.fulfill(json={"updated": True})
        else:
            request_route.abort()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None
        )
        try:
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.route("https://feedback.example.test/**", route)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto("https://feedback.example.test/inbox")
            expect(page.locator("#notice")).to_have_text("1 retour(s) affiché(s).")
            page.locator("#list button").click()
            expect(page.locator("#detail")).to_contain_text(row["contact"])
            assert page.locator("#detail b").count() == 0
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.get_by_role("button", name="Archiver", exact=True).click()
            expect(page.locator("#list")).to_contain_text("Archivé")
            assert changed == [{"status": "archived"}]
            assert not errors
        finally:
            browser.close()
