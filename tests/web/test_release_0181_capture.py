"""Real document navigations distinguish the Host page from native downloads."""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")


def _capture(tmp_path, mode):
    project = Path(__file__).resolve().parents[2]
    program = textwrap.dedent(
        r"""
        import hashlib
        import json
        import sys
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from pathlib import Path

        import httpx

        directory, mode, project = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
        sys.path[:0] = [str(project / "tests/web"), str(project), str(project / "src")]
        # This fresh process imports FOLDER and installs its own Playwright hooks.
        import conftest
        from _browser import browser_page, serving
        from playwright.sync_api import expect
        from scripts.audit import js_coverage
        from fireblade.core.investigations import InvestigationLibrary
        from tests.core.test_disk import LOG, fat_image

        captures = directory / "captures"
        root = directory / "cases"
        root.mkdir(parents=True)
        name = "Capture " + mode
        identifier = InvestigationLibrary(root).create(name)["id"]
        image = fat_image(directory / "small-fat.raw")
        foreign = b"<!doctype html><html><body><h1>Unrelated rendered document</h1><button id='foreign-control'>Unrelated control</button></body></html>"
        foreign_server = None
        result = {"mode": mode}
        with serving(root) as base:
            if mode == "native-download":
                registered = httpx.post(
                    f"{base}/api/cases/{identifier}/disk-images",
                    json={"source": str(image)}, timeout=30
                ).raise_for_status().json()
                assert registered["source"] == str(image)
            with browser_page(base, name, wait_rows=False) as page:
                if mode == "native-download":
                    page.get_by_role("tab", name="Disk explorer", exact=True).click()
                    panel = page.get_by_role("tabpanel", name="Disk explorer", exact=True)
                    panel.get_by_role("button", name="VAR/", exact=True).click()
                    panel.get_by_role("button", name="LOG/", exact=True).click()
                    row = panel.locator("#image-entries tr", has_text="AUTH.LOG")
                    row.get_by_role("button", name="Collect", exact=True).click()
                    link = panel.get_by_role("link", name="Download case copy", exact=True)
                    expect(link).to_be_visible()
                    with page.expect_download() as downloaded:
                        link.click()
                    data = Path(downloaded.value.path()).read_bytes()
                    result["download_matches"] = data == LOG
                    result["download_sha256"] = hashlib.sha256(data).hexdigest()
                    result["expected_sha256"] = hashlib.sha256(LOG).hexdigest()
                else:
                    class Handler(BaseHTTPRequestHandler):
                        def do_GET(self):
                            self.send_response(200)
                            self.send_header("Content-Type", "text/html; charset=utf-8")
                            self.send_header("Content-Length", str(len(foreign)))
                            self.end_headers()
                            self.wfile.write(foreign)
                        def log_message(self, *_args):
                            pass
                    foreign_server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
                    threading.Thread(target=foreign_server.serve_forever, daemon=True).start()
                    page.goto(f"http://127.0.0.1:{foreign_server.server_port}/")
                    expect(page.get_by_role("heading", name="Unrelated rendered document")).to_be_visible()
                    page.get_by_role("button", name="Unrelated control").click()
                    result["foreign_document_sha1"] = hashlib.sha1(foreign).hexdigest()
            if foreign_server is not None:
                foreign_server.shutdown()
                foreign_server.server_close()
        payloads = [json.loads(p.read_text()) for p in captures.glob("*.json")]
        js_coverage.touched(captures)
        result.update(
            count=len(payloads),
            valid=js_coverage.touched.valid,
            rejected=js_coverage.touched.stale,
            captures=[
                {key: payload[key] for key in ("document_hashes", "capture_errors")}
                for payload in payloads
            ],
        )
        print("CAPTURE_RESULT=" + json.dumps(result))
        """
    )
    program = (
        "import json, pytest\ntry:\n"
        + textwrap.indent(program, "    ")
        + "\nexcept pytest.skip.Exception as error:\n"
        + "    print('CAPTURE_SKIP=' + json.dumps(str(error)))\n"
    )
    environment = dict(os.environ)
    environment["FIREBLADE_JS_COVERAGE"] = str(tmp_path / "captures")
    environment.pop("FIREBLADE_TEST_IMAGE", None)
    completed = subprocess.run(
        [sys.executable, "-c", program, str(tmp_path), mode, str(project)],
        env=environment,
        cwd=project,
        capture_output=True,
        text=True,
        timeout=60,
    )
    (tmp_path / "capture-process.stdout").write_text(completed.stdout)
    (tmp_path / "capture-process.stderr").write_text(completed.stderr)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    skipped = [line for line in completed.stdout.splitlines() if line.startswith("CAPTURE_SKIP=")]
    if skipped:
        pytest.skip(json.loads(skipped[0].removeprefix("CAPTURE_SKIP=")))
    lines = [line for line in completed.stdout.splitlines() if line.startswith("CAPTURE_RESULT=")]
    assert len(lines) == 1, completed.stdout
    return json.loads(lines[0].removeprefix("CAPTURE_RESULT="))


def test_native_download_keeps_verified_host_html_capture(tmp_path):
    result = _capture(tmp_path, "native-download")
    assert result["download_matches"]
    assert result["download_sha256"] == result["expected_sha256"]
    assert result["count"] == 1
    assert result["valid"] == 1
    assert result["rejected"] == 0
    assert len(result["captures"][0]["document_hashes"]) == 1
    assert result["captures"][0]["capture_errors"] == []


def test_real_navigation_to_foreign_html_excludes_capture(tmp_path):
    result = _capture(tmp_path, "foreign-html")
    assert result["count"] == 1
    assert result["valid"] == 0
    assert result["rejected"] == 1
    hashes = result["captures"][0]["document_hashes"]
    assert len(hashes) == 2
    assert result["foreign_document_sha1"] in hashes
    assert result["captures"][0]["capture_errors"] == []
