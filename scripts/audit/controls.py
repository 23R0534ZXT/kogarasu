"""Every control the Host client offers, and which of them the tests ever touched.

The browser tests, run with ``FIREBLADE_JS_COVERAGE=<folder>``, record each control an event
reached (see ``tests/web/conftest.py``). This script opens the client, lists every control in it
(buttons, links, fields, menu entries, tabs, toolbar commands) with the same naming, and prints the
ones nothing touched, grouped by the window or the tab they belong to::

    python -m scripts.audit.controls <folder>

The list is taken from the live page, so it holds what a person could press, not what the source
mentions. Controls a script creates later (rows, chips, rule lines) are covered by the JavaScript
coverage instead (``scripts/audit/js_coverage.py``).
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

from scripts.audit import js_coverage
from scripts.audit.control_tracking import TRACK

ROOT = Path(__file__).resolve().parents[2]

SELECTOR = (
    "button, a, input, select, textarea, summary, [role=button], "
    "[data-act], [data-menu], [data-tab], [data-sub]"
)

AREA = r"""
(selector) => {
  const key = window.__fbKey;
  const area = (el) => {
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      if (n.id && /-modal$/.test(n.id)) return "window: " + n.id.replace(/-modal$/, "");
      if (n.id && /-view$/.test(n.id)) return "tab: " + n.id.replace(/-view$/, "");
      if (n.classList && n.classList.contains("menu")) return "menu: " + (n.dataset.for || "");
      if (n.classList && n.classList.contains("menubar")) return "menu bar";
      if (n.classList && n.classList.contains("toolbar")) return "toolbar";
      if (n.classList && n.classList.contains("tabs")) return "tabs";
      if (n.id === "row-menu") return "cell menu";
      if (n.id === "artifacts") return "artifact tree";
      if (n.id === "update-band") return "update band";
    }
    return "page";
  };
  const seen = new Map();
  const collisions = [];
  for (const el of document.querySelectorAll(selector)) {
    const k = key(el);
    if (!k) continue;
    if (seen.has(k)) collisions.push(k);
    else seen.set(k, area(el));
  }
  return {entries: [...seen.entries()], collisions};
}
"""


def _tracking_script() -> str:
    return TRACK


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def inventory() -> dict[str, str]:
    """The controls of the page, by name, each with the window or tab that holds it."""
    import uvicorn
    from playwright.sync_api import sync_playwright

    from fireblade.core.investigations import InvestigationLibrary
    from fireblade.web.server import create_app

    with tempfile.TemporaryDirectory(prefix="fb-controls-") as directory:
        root = Path(directory)
        InvestigationLibrary(root).create("Inventory", "", "windows")
        port = _free_port()
        server = uvicorn.Server(
            uvicorn.Config(create_app(root), host="127.0.0.1", port=port, log_level="warning")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 30
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("Control inventory server did not start")
                time.sleep(0.05)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None
                )
                try:
                    page = browser.new_page(viewport={"width": 1500, "height": 900})
                    page.add_init_script(_tracking_script())
                    page.goto(f"http://127.0.0.1:{port}/")
                    page.wait_for_selector("#menubar", state="attached")
                    measured = page.evaluate(AREA, SELECTOR)
                    if measured["collisions"]:
                        raise RuntimeError(
                            "Duplicate control identities: " + ", ".join(measured["collisions"])
                        )
                    return dict(measured["entries"])
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=30)
            if thread.is_alive():
                raise RuntimeError("Control inventory server did not stop")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", help="the FIREBLADE_JS_COVERAGE folder")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(ROOT / "src"))
    touched = js_coverage.touched(Path(args.folder))
    print(
        f"{js_coverage.touched.valid} current capture(s); {js_coverage.touched.stale} stale or unverifiable"
    )
    if not js_coverage.touched.valid:
        print("No control coverage for this checkout")
        return 2
    everything = inventory()
    if not everything:
        print("No controls found in the page")
        return 2
    missing = {key: area for key, area in everything.items() if key not in touched}
    print(f"{len(everything) - len(missing)}/{len(everything)} controls of the page were touched")
    by_area: dict[str, list[str]] = {}
    for key, area in sorted(missing.items()):
        by_area.setdefault(area, []).append(key)
    for area, keys in sorted(by_area.items()):
        print(f"\n{area} — {len(keys)} untouched")
        for key in keys:
            print(f"  {key}")
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
