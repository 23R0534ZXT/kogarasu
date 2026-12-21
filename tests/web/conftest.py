"""Optional V8 coverage of the Host client, collected over the browser tests.

``FIREBLADE_JS_COVERAGE=<folder>`` makes every page a browser test opens record which parts of
the client's scripts ran; each page writes one JSON file when its browser closes. The files are
merged and read by ``scripts/audit/js_coverage.py``, which lists the functions no test ever ran.
Without the variable nothing changes.

The same pages also keep the list of controls the test touched (a click, a change, a key, a
right click): ``scripts/audit/controls.py`` compares it with every control the client offers.
"""

import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from scripts.audit.control_tracking import TRACK

FOLDER = os.environ.get("FIREBLADE_JS_COVERAGE")


if FOLDER:
    try:
        from playwright.sync_api import Browser, BrowserContext, Page
    except ImportError:  # no Playwright here: the browser tests are skipped anyway
        Browser = BrowserContext = Page = None

    _recording: list = []

    def _record(page):
        """Start V8's precise block coverage on the page (Playwright for Python has no wrapper)."""
        if any(existing is page for existing, _session, _record in _recording):
            return
        record = {
            "revision": None,
            "document_hashes": set(),
            "document_error": False,
            "capture_errors": [],
        }
        session = None
        try:
            from scripts.audit.js_coverage import build_hash

            page.add_init_script(TRACK)
            session = page.context.new_cdp_session(page)
            session.send("Debugger.enable")
            session.send("Profiler.enable")
            session.send("Profiler.startPreciseCoverage", {"callCount": True, "detailed": True})
            record["revision"] = build_hash()

            def remember_document(response):
                if response.request.resource_type != "document" or response.status != 200:
                    return
                try:
                    if response.request.frame != page.main_frame:
                        return
                    headers = response.headers
                    disposition = (
                        headers.get("content-disposition", "").split(";", 1)[0].strip().casefold()
                    )
                    if disposition == "attachment":
                        return  # A native download does not replace the rendered Host page.
                    content_type = (
                        headers.get("content-type", "").split(";", 1)[0].strip().casefold()
                    )
                    if not content_type:
                        record["document_error"] = True  # Do not certify an unknown document type.
                        return
                    if content_type not in ("text/html", "application/xhtml+xml"):
                        return
                    record["document_hashes"].add(hashlib.sha1(response.body()).hexdigest())
                except Exception:  # noqa: BLE001 - an unverifiable page must not count as coverage
                    record["document_error"] = True

            page.on("response", remember_document)
        except Exception as error:  # noqa: BLE001 - diagnose capture failure without failing the application test
            record["capture_errors"].append(f"Could not start coverage: {error}")
        _recording.append((page, session, record))
        page.on("close", lambda *_args: _dump_selected(lambda candidate: candidate is page))

    def _dump_selected(matches):
        # One context may close while another is still collecting. Leave every
        # unrelated page registered and preserve its subsequent events.
        selected = [item for item in _recording if matches(item[0])]
        _recording[:] = [item for item in _recording if not matches(item[0])]
        if not selected:
            return
        out = Path(FOLDER)
        out.mkdir(parents=True, exist_ok=True)
        for page, session, record in selected:
            try:
                touched = page.evaluate("[...(window.__fbTouched || [])]")
            except Exception as error:  # noqa: BLE001 - a page that is closed or still loading
                record["capture_errors"].append(f"Could not read touched controls: {error}")
                touched = []
            try:
                entries = session.send("Profiler.takePreciseCoverage")["result"] if session else []
            except Exception as error:  # noqa: BLE001 - the page is already gone
                record["capture_errors"].append(f"Could not read precise coverage: {error}")
                entries = []
            kept = [
                {
                    "url": entry["url"],
                    "scriptId": entry["scriptId"],
                    "functions": entry["functions"],
                }
                for entry in entries
                if "/static/" in entry["url"]
            ]
            # The offsets V8 reports only mean something against the very file that ran.
            hashes = {}
            verified = []
            for entry in kept:
                name = urlsplit(entry["url"]).path.rsplit("/static/", 1)[-1]
                try:
                    source = session.send(
                        "Debugger.getScriptSource", {"scriptId": entry["scriptId"]}
                    )["scriptSource"]
                    digest = hashlib.sha1(source.encode("utf-8")).hexdigest()
                    hashes[name] = digest
                    verified.append({**entry, "sha1": digest})
                except Exception as error:  # noqa: BLE001 - do not label an unknown revision as the checkout
                    record["document_error"] = True
                    record["capture_errors"].append(f"Could not verify script source: {error}")
                    continue
            if kept or touched or record["capture_errors"]:
                document = {
                    "scripts": verified,
                    "touched": touched,
                    "hashes": hashes,
                    "revision": record["revision"],
                    "document_hashes": []
                    if record["document_error"]
                    else sorted(record["document_hashes"]),
                    "capture_errors": record["capture_errors"],
                }
                (out / f"{uuid.uuid4().hex}.json").write_text(
                    json.dumps(document), encoding="utf-8"
                )

    if Browser is not None:
        _new_page = Browser.new_page
        _browser_close = Browser.close
        _context_new_page = BrowserContext.new_page
        _context_close = BrowserContext.close
        _page_close = Page.close

        def new_page(self, *args, **kwargs):
            page = _new_page(self, *args, **kwargs)
            _record(page)
            return page

        def context_new_page(self, *args, **kwargs):
            page = _context_new_page(self, *args, **kwargs)
            _record(page)
            return page

        def browser_close(self, *args, **kwargs):
            _dump_selected(lambda page: page.context.browser is self)
            return _browser_close(self, *args, **kwargs)

        def context_close(self, *args, **kwargs):
            _dump_selected(lambda page: page.context is self)
            return _context_close(self, *args, **kwargs)

        def page_close(self, *args, **kwargs):
            _dump_selected(lambda page: page is self)
            return _page_close(self, *args, **kwargs)

        Browser.new_page = new_page
        BrowserContext.new_page = context_new_page
        Browser.close = browser_close
        BrowserContext.close = context_close
        Page.close = page_close


# -- The fixtures every browser test of the audit shares -------------------------------------------


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """A Host over an empty cases folder, for the length of a module: (url, cases, evidence)."""
    from _browser import serving

    root = tmp_path_factory.mktemp("audit-cases")
    with serving(root) as base:
        yield base, root, tmp_path_factory.mktemp("audit-evidence")


def make_case(server, name, csv_text=None, organization="files"):
    """A case in the server's library, holding ``events.csv`` imported when ``csv_text`` is given."""
    from fireblade.core.investigations import InvestigationLibrary

    base, root, evidence = server
    identifier = InvestigationLibrary(root).create(name, "", "windows")["id"]
    (evidence / identifier).mkdir()
    if csv_text is not None:
        source = evidence / identifier / "events.csv"
        source.write_text(csv_text, encoding="utf-8", newline="")
        started = httpx.post(
            f"{base}/api/cases/{identifier}/import-jobs",
            data={"source": str(source), "organization": organization},
            timeout=30,
        )
        assert started.status_code == 200, started.text
        job = started.json()["job"]
        deadline = time.monotonic() + 60
        with httpx.Client(base_url=base, timeout=30) as client:
            while True:
                state = client.get(f"/api/import-jobs/{job}").raise_for_status().json()
                if state.get("status") not in ("running", "pending", "queued"):
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
        assert state.get("status") == "complete", state
    return identifier


@pytest.fixture()
def page(server, request):
    """A fresh case of sixty rows for every test, open on its Analyses tab.

    The view an analyst leaves behind (sorts, hidden columns, filters) is saved with the case, and
    one command's effect must not become the next one's.
    """
    from _audit import standard_csv
    from _browser import browser_page

    name = "Audit " + request.node.name[:44]
    make_case(server, name, standard_csv())
    with browser_page(server[0], name) as opened:
        opened.context.grant_permissions(["clipboard-read", "clipboard-write"])
        yield opened


@pytest.fixture()
def empty_page(server, request):
    """A fresh case with nothing imported yet, open on its Analyses tab."""
    from _browser import browser_page

    name = "Empty " + request.node.name[:44]
    make_case(server, name)
    with browser_page(server[0], name, wait_rows=False) as opened:
        opened.context.grant_permissions(["clipboard-read", "clipboard-write"])
        yield opened
