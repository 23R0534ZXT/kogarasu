"""Real browser job lifecycles, credentials and tiny read-only disk fixtures."""

import hashlib
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from _audit import column_values, pick_import_source, rows
from test_browser_import_audit import _analyses, _case_url, _files, _grid, _hash, _open, _upload

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402


def _archive(path, member, content, secret):
    pyzipper = pytest.importorskip("pyzipper")
    with pyzipper.AESZipFile(path, "w", encryption=pyzipper.WZ_AES) as envelope:
        envelope.setpassword(secret.encode())
        envelope.writestr(member, content)


def _answer(page, secret):
    prompt = page.locator('#ask-modal.show input[type="password"]')
    expect(prompt).to_be_visible(timeout=20000)
    prompt.fill(secret)
    with page.expect_response("**/password") as response:
        prompt.press("Enter")
    assert response.value.ok, response.value.text()
    expect(page.locator("#ask-input")).to_have_value("")


def _finished_job(page):
    page.wait_for_function(
        "!document.querySelector('#import-progress-modal.show') && document.querySelector('#background-jobs').hidden",
        timeout=60000,
    )


def test_background_archive_job_can_be_reopened_and_retry_then_reuses_password(
    empty_page, server, tmp_path
):
    from fireblade.core.external_archives import tool

    try:
        seven = tool("7zz")
    except ValueError as exc:
        pytest.skip(str(exc))
    secret = "synthetic-capture-key"
    first = tmp_path / "alpha.zip"
    _archive(first, "alpha.csv", b"Site,Code\nAlpha,010\n", secret)
    sheet = tmp_path / "beta.csv"
    sheet.write_text("Site,Code\nBeta,020\nBeta,021\n")
    second = tmp_path / "beta.7z"
    subprocess.run(
        [str(seven), "a", "-t7z", "-p" + secret, "-mhe=on", str(second), sheet.name],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=30,
    )
    before = {first: _hash(first), second: _hash(second)}

    page = empty_page
    _open(page)
    _upload(page, [first, second])
    page.select_option("#import-layout", "files")
    held = []

    # Delay only the first real polling request so that a small independent
    # fixture cannot finish/prompt before the user backgrounds its dialog.
    def hold(route):
        held.append(route)

    page.route("**/api/import-jobs/*", hold, times=1)
    page.click("#preview-import")
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert held
    try:
        page.get_by_role("button", name="Keep running in background").click()
        expect(page.locator("#background-jobs")).to_be_visible()
    finally:
        held[0].continue_()
    # Reopen the same operation, not a new import.
    page.click("#background-jobs")
    page.locator("#background-job-list button").click()
    expect(page.locator("#ask-note")).to_contain_text("Password required", timeout=20000)
    _answer(page, "mistyped-fixture-key")
    expect(page.locator("#ask-note")).to_contain_text("Incorrect", timeout=20000)
    _answer(page, secret)
    _finished_job(page)
    expect(page.locator("#status")).to_contain_text("2 file(s) imported")
    assert not page.locator("#ask-modal").is_visible(), (
        "same verified password should unlock siblings"
    )
    result = _analyses(page, server)
    assert len(result) == 2
    values = []
    for analysis in result:
        _grid(page, analysis)
        values.extend(zip(column_values(page, "Site"), column_values(page, "Code")))
    assert sorted(values) == [("Alpha", "010"), ("Beta", "020"), ("Beta", "021")]
    assert set(before.values()).issubset({f["sha256"] for f in _files(page, server)})
    assert {path: _hash(path) for path in before} == before


def test_cancel_waiting_archive_and_resume_same_report_with_exact_records(
    empty_page, server, tmp_path
):
    secret = "synthetic-resume-key"
    source = tmp_path / "protected.zip"
    _archive(source, "capture/records.csv", b"Name,Code\nNorth,0001\nSouth,0002\n", secret)
    before = _hash(source)
    page = empty_page
    _open(page)
    _upload(page, [source])
    page.click("#preview-import")
    expect(page.locator("#ask-modal")).to_be_visible(timeout=15000)
    with page.expect_response("**/password") as stopped:
        page.locator('#ask-modal [data-act="ask-cancel"]').click()
    assert stopped.value.ok
    _finished_job(page)
    expect(page.locator("#status")).to_contain_text("Import stopped")
    assert not _analyses(page, server)
    reports_before = (
        httpx.get(_case_url(page, server) + "/imports").raise_for_status().json()["collections"]
    )
    assert len(reports_before) == 1 and reports_before[0]["resumable"]

    page.click("#tab-imports")
    resume = page.get_by_role("button", name="Resume import", exact=False)
    expect(resume).to_be_visible()
    resume.click()
    _answer(page, secret)
    _finished_job(page)
    page.click("#tab-analyses")
    (analysis,) = _analyses(page, server)
    _grid(page, analysis)
    assert rows(page) == 2
    assert column_values(page, "Code") == ["0001", "0002"]
    page.click("#tab-imports")
    member = page.locator(
        "#imports-rows tr[data-import]", has_text="protected.zip!/capture/records.csv"
    )
    expect(member).to_be_visible()
    assert member.locator("td").first.inner_text() == "complete"
    assert {file["name"] for file in _files(page, server)} == {
        "protected.zip",
        "protected.zip!/capture/records.csv",
    }
    reports_after = (
        httpx.get(_case_url(page, server) + "/imports").raise_for_status().json()["collections"]
    )
    assert len(reports_after) == 1
    assert reports_after[0]["name"] == reports_before[0]["name"]
    assert not reports_after[0]["resumable"]
    assert _hash(source) == before


def test_browser_mounted_volume_analysis_reads_only_recognized_files(empty_page, server, tmp_path):
    volume = tmp_path / "mounted-fixture"
    logs = volume / "var" / "log"
    logs.mkdir(parents=True)
    source = logs / "auth.log"
    source.write_bytes(
        b"2026-11-03T12:00:00Z host sshd[42]: Accepted publickey for alice from 192.0.2.1 port 22 ssh2\n"
        b"2026-11-03T12:00:01Z host sshd[43]: Accepted publickey for bob from 192.0.2.2 port 22 ssh2\n"
    )
    other = volume / "ordinary.txt"
    other.write_text("Not an artifact selected by the disk reader.\n")
    before = {source: _hash(source), other: _hash(other)}
    page = empty_page
    pick_import_source(page, "disk-open")
    page.fill("#disk-source", str(volume))
    page.select_option("#disk-kind", "mounted")
    page.locator("#disk-source").press("Tab")
    expect(page.locator("#disk-space")).to_contain_text("Available case storage")
    expect(page.locator("#disk-start")).to_be_enabled(timeout=15000)
    if page.locator("#disk-threads").is_enabled():
        page.locator("#disk-threads").press("Home")
    page.click("#disk-start")
    expect(page.locator("#status")).to_contain_text("1 analysis(es) added", timeout=30000)
    page.click("#tab-analyses")
    (analysis,) = _analyses(page, server)
    _grid(page, analysis)
    assert rows(page) == 2
    for row, name in enumerate(("alice", "bob")):
        page.locator("#body tr[data-row]").nth(row).locator("td[data-cell]").first.click()
        expect(page.locator("#details")).to_contain_text(name)
    assert {path: _hash(path) for path in before} == before
    (report,) = _files(page, server)
    assert report["sha256"] == before[source] and report["status"] == "complete"
    page.click("#tab-imports")
    row = page.locator("#imports-rows tr[data-import]", has_text="auth.log")
    expect(row).to_be_visible()
    assert row.locator("td").last.get_attribute("title") == before[source]


def test_image_explorer_preview_collect_and_analyse_preserve_raw_image_bytes(
    empty_page, server, tmp_path
):
    from tests.core.test_disk import LOG, fat_image

    # An independent minimal FAT12 image, not a mounted host device.
    image = fat_image(tmp_path / "synthetic.img")
    original = _hash(image)
    member_hash = hashlib.sha256(LOG).hexdigest()
    page = empty_page
    pick_import_source(page, "disk-open")
    page.click("#disk-browse")
    page.fill("#image-source", str(image))
    page.click("#image-open")
    explorer = page.get_by_role("tabpanel", name="Disk explorer")
    explorer.get_by_role("button", name="VAR/", exact=True).dblclick()
    explorer.get_by_role("button", name="LOG/", exact=True).dblclick()
    entry = explorer.locator("#image-entries tr[data-image-entry]", has_text="AUTH.LOG")
    expect(entry).to_be_visible()
    entry.get_by_role("button", name="Preview", exact=True).click()
    expect(explorer.locator("#image-preview")).to_contain_text(LOG.decode().strip())
    entry.get_by_role("button", name="Collect", exact=True).click()
    expect(explorer.locator("#image-file-status")).to_contain_text(member_hash, timeout=15000)
    copy = explorer.get_by_role("link", name="Download case copy")
    with page.expect_download() as downloaded:
        copy.click()
    assert Path(downloaded.value.path()).read_bytes() == LOG
    page.click("#image-analyse")
    expect(page.locator("#disk-source")).to_have_value(str(image))
    assert page.locator("#disk-source").get_attribute("readonly") is not None
    page.click("#disk-start")
    expect(page.locator("#status")).to_contain_text("1 analysis(es) added", timeout=30000)
    page.click("#tab-analyses")
    (analysis,) = _analyses(page, server)
    _grid(page, analysis)
    assert rows(page) == 1
    page.locator("#body tr[data-row] td[data-cell]").first.click()
    expect(page.locator("#details")).to_contain_text("alice")
    assert _hash(image) == original
    (file,) = _files(page, server)
    assert file["sha256"] == member_hash and file["status"] == "complete"
    page.click("#tab-imports")
    row = page.locator("#imports-rows tr[data-import]", has_text="AUTH.LOG")
    expect(row).to_be_visible()
    assert row.locator("td").last.get_attribute("title") == member_hash
