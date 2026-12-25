"""New real recovery workflow: method switching after removing every signature."""

import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect

from tests.core.test_recovery import deleted_fat


def test_method_change_during_partition_detection_requires_a_new_confirmation(server):
    name = "Recovery method " + uuid4().hex[:8]
    identifier = make_case(server, name)
    with browser_page(server[0], name, wait_rows=False) as page:
        pending = []
        submitted = []
        page.route(
            f"**/api/cases/{identifier}/recovery",
            lambda route: route.fulfill(
                status=200, json={"capabilities": {"available": True, "partitions": True}}
            ),
        )
        page.route("**/recovery/partitions?*", lambda route: pending.append(route))
        page.route(
            f"**/api/cases/{identifier}/tasks",
            lambda route: (
                submitted.append(route.request.post_data_json),
                route.fulfill(status=400),
            ),
        )
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        view.get_by_label("Image on Host", exact=True).fill("/placeholder/synthetic.raw")
        with page.expect_request(lambda request: "/recovery/partitions?" in request.url):
            view.get_by_role("button", name="Start recovery", exact=True).click()
        assert len(pending) == 1
        view.get_by_role("radio", name="Find by file type", exact=True).check()
        pending[0].fulfill(status=200, json={"partitions": [{"offset": 40}]})
        expect(view.locator("#recovery-status")).to_have_text(
            "Recovery method changed. Select Start recovery to confirm the new method."
        )
        assert not submitted


def test_deleted_recovery_after_deselecting_every_carving_family(server):
    if not all(shutil.which(name) for name in ("fls", "icat", "mmls")):
        pytest.skip("This real deleted-files workflow requires Sleuth Kit.")
    name = "Recovery method switch without carving signatures"
    identifier = make_case(server, name)
    source = deleted_fat(server[2] / identifier / "deleted-fat.raw")
    original_image = source.read_bytes()
    expected = b"2026-11-03T12:00:00Z host sshd[42]: Accepted publickey for alice from 192.0.2.1 port 22 ssh2\n"
    submitted = []
    with browser_page(server[0], name, wait_rows=False) as page:
        page.on(
            "request",
            lambda request: submitted.append(request.post_data_json)
            if request.method == "POST" and request.url.endswith(f"/api/cases/{identifier}/tasks")
            else None,
        )
        page.get_by_role("tab", name="Files & recovery", exact=True).click()
        view = page.get_by_role("tabpanel", name="Files & recovery", exact=True)
        expect(view.get_by_role("button", name="Start recovery", exact=True)).to_be_enabled()
        view.get_by_label("Image on Host", exact=True).fill(str(source))
        view.get_by_role("radio", name="Find by file type", exact=True).check()
        families = view.locator("[data-recovery-family]")
        assert families.count() > 0
        for checkbox in families.all():
            checkbox.uncheck()
        view.get_by_role("button", name="Start recovery", exact=True).click()
        expect(view.locator("#recovery-status")).to_have_text("Select at least one file type.")
        assert submitted == []

        view.get_by_role("radio", name="Recover deleted files", exact=True).check()
        view.get_by_role("button", name="Start recovery", exact=True).click()
        expect(view.locator("#recovery-entries tr")).to_have_count(1, timeout=10000)
        assert submitted[0]["params"]["operation"] == "deleted"
        view.locator("#recovery-entries .recovery-file").click()
        with page.expect_download() as downloaded:
            view.get_by_role("button", name="Download selected file", exact=True).click()
        assert Path(downloaded.value.path()).read_bytes() == expected
        assert source.read_bytes() == original_image
