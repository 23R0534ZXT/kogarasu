"""Independent controls for the optional client-coverage measurement."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.audit import js_coverage


def write_dump(folder, document):
    folder.mkdir(exist_ok=True)
    (folder / "page.json").write_text(json.dumps(document), encoding="utf-8")


def script_entry(name, length, ranges=None):
    return {
        "url": "http://localhost/static/" + name,
        "functions": [
            {"functionName": "", "ranges": [{"startOffset": 0, "endOffset": length, "count": 1}]},
            *(ranges or []),
        ],
    }


def test_control_identity_distinguishes_commands_and_repeated_controls():
    from scripts.audit.controls import _tracking_script

    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None)
        try:
            page = browser.new_page()
            page.set_content(
                """
<div id="editor"><button data-draft-command="bold">Bold</button>
<button data-draft-command="italic">Italic</button>
<button class="close">Close</button><button class="close">Close</button></div>
<div id="other"><button class="close">Close</button></div>
"""
            )
            page.evaluate(_tracking_script())
            keys = page.locator("button").evaluate_all("(nodes)=>nodes.map(window.__fbKey)")
            assert len(set(keys)) == 5
        finally:
            browser.close()


def test_closing_one_context_does_not_consume_the_other_pages_capture(tmp_path):
    pytest.importorskip("playwright.sync_api")
    root = Path(__file__).resolve().parents[1]
    # The optional instrumentation patches Playwright's classes; exercise it
    # in a fresh process so the main test session isn't affected.
    script = """
import importlib.util, os
from playwright.sync_api import sync_playwright
spec=importlib.util.spec_from_file_location("coverage_test", "tests/web/conftest.py")
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None)
    first=browser.new_context()
    second=browser.new_context()
    one=first.new_page()
    two=second.new_page()
    def response(name):
        def respond(route):
            route.fulfill(content_type="text/html", body=f'<button id="{name}">{name}</button>')
        return respond
    for page, name in ((one,"first"),(two,"second")):
        page.route("**/*", response(name))
        page.goto("http://127.0.0.1/fixture")
    one.locator("#first").click()
    first.close()
    two.locator("#second").click()
    two.close()
    second.close()
    browser.close()
"""
    folder = tmp_path / "captures"
    env = dict(os.environ, FIREBLADE_JS_COVERAGE=str(folder))
    subprocess.run([sys.executable, "-c", script], cwd=root, env=env, check=True, timeout=60)
    touches = {
        key
        for path in folder.glob("*.json")
        for key in json.loads(path.read_text()).get("touched", [])
    }
    assert {"button#first", "button#second"} <= touches


def test_touched_controls_with_no_matching_revision_do_not_count(tmp_path, monkeypatch):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text('<button id="one">One</button>')
    (static / "a.js").write_text("function one() {}")
    monkeypatch.setattr(js_coverage, "STATIC", static)
    dump = tmp_path / "dump"
    write_dump(dump, {"scripts": [], "hashes": {"a.js": "old-hash"}, "touched": ["button#one"]})
    assert js_coverage.touched(dump) == set()


def test_current_document_and_script_hashes_count(tmp_path, monkeypatch):
    static = tmp_path / "static"
    static.mkdir()
    html = b'<button id="one">One</button>'
    script = b"function one() {}"
    (static / "index.html").write_bytes(html)
    (static / "a.js").write_bytes(script)
    monkeypatch.setattr(js_coverage, "STATIC", static)
    dump = tmp_path / "dump"
    write_dump(
        dump,
        {
            "revision": js_coverage.build_hash(),
            "document_hashes": [hashlib.sha1(html).hexdigest()],
            "hashes": {"a.js": hashlib.sha1(script).hexdigest()},
            "touched": ["button#one"],
        },
    )
    assert js_coverage.touched(dump) == {"button#one"}
    # A different HTML control invalidates even captures of identical scripts.
    (static / "index.html").write_bytes(b'<button id="one">Two</button>')
    assert not js_coverage.touched(dump)


def test_unhashed_script_coverage_is_not_used(tmp_path, monkeypatch):
    static = tmp_path / "static"
    static.mkdir()
    data = b"function a() {}"
    (static / "a.js").write_bytes(data)
    monkeypatch.setattr(js_coverage, "STATIC", static)
    dump = tmp_path / "dump"
    write_dump(dump, {"scripts": [script_entry("a.js", len(data))]})
    assert not js_coverage.merge(dump)


def test_a_reloaded_script_has_one_source_hash_per_capture(tmp_path, monkeypatch):
    static = tmp_path / "static"
    static.mkdir()
    data = b"function b() {}"
    (static / "a.js").write_bytes(data)
    monkeypatch.setattr(js_coverage, "STATIC", static)
    dump = tmp_path / "dump"
    stale = script_entry("a.js", len(data))
    stale["sha1"] = hashlib.sha1(b"function a() {}").hexdigest()
    current = script_entry("a.js", len(data))
    current["sha1"] = hashlib.sha1(data).hexdigest()
    current["functions"][0]["ranges"][0]["count"] = 0
    write_dump(dump, {"scripts": [stale, current], "hashes": {"a.js": current["sha1"]}})
    merged = js_coverage.merge(dump)["a.js"]
    assert not merged["ran"].any()
    assert js_coverage.merge.stale == 1


def test_js_coverage_reports_scripts_with_no_measurement(tmp_path, monkeypatch, capsys):
    static = tmp_path / "static"
    static.mkdir()
    data = b"function a() {}"
    (static / "a.js").write_bytes(data)
    (static / "b.js").write_bytes(b"function b() {}")
    monkeypatch.setattr(js_coverage, "STATIC", static)
    dump = tmp_path / "dump"
    write_dump(
        dump,
        {
            "scripts": [script_entry("a.js", len(data))],
            "hashes": {"a.js": hashlib.sha1(data).hexdigest()},
        },
    )
    assert js_coverage.main([str(dump)]) == 0
    out = capsys.readouterr().out
    assert "b.js" in out and "unmeasured" in out.lower()


def test_coverage_offsets_preserve_crlf_and_utf16_units(tmp_path, monkeypatch):
    static = tmp_path / "static"
    static.mkdir()
    source = "// example 😀\r\nfunction first() {}\r\nfunction next() {}\r\n"
    data = source.encode("utf-8")
    (static / "a.js").write_bytes(data)
    monkeypatch.setattr(js_coverage, "STATIC", static)
    dump = tmp_path / "dump"
    pos = source.index("function next")

    def units(text):
        return len(text.encode("utf-16-le")) // 2

    entry = script_entry(
        "a.js",
        units(source),
        [
            {
                "functionName": "next",
                "ranges": [
                    {
                        "startOffset": units(source[:pos]),
                        "endOffset": units(source.rstrip("\r\n")),
                        "count": 0,
                    }
                ],
            }
        ],
    )
    write_dump(dump, {"scripts": [entry], "hashes": {"a.js": hashlib.sha1(data).hexdigest()}})
    merged = js_coverage.merge(dump)["a.js"]
    assert merged["source"] == source
    assert not merged["ran"][pos]
