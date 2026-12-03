"""The layout selector: one grid per file, per artifact family, or one for everything.

Two files chosen together in the Import dialog are one collection, and the layout says how that
collection is laid out. They used to be imported one after the other, so the family and the
combined layouts gave two grids where they promise one.

Skipped without Playwright and a Chromium; never failed for lack of them.
"""

import os

import pytest
from _audit import pick_import_source
from _browser import serving  # noqa: E402

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

from fireblade.core.investigations import InvestigationLibrary  # noqa: E402


@pytest.fixture()
def host(tmp_path):
    root = tmp_path / "cases"
    root.mkdir()
    library = InvestigationLibrary(root)
    for layout in ("files", "artifacts", "combined"):
        library.create(f"Layout {layout}", "", "windows")
    with serving(root) as base:
        yield base, tmp_path


@pytest.fixture()
def browser_page(host):
    base, _tmp = host
    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None
        )
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no Chromium available: {exc}")
    page = browser.new_page(viewport={"width": 1400, "height": 850})
    page.errors = []
    page.on("pageerror", lambda error: page.errors.append(str(error)))
    page.goto(base + "/")
    page.wait_for_selector("#menubar")
    yield page
    assert not page.errors, page.errors
    browser.close()
    playwright.stop()


@pytest.mark.parametrize(
    ("layout", "grids", "rows"),
    [("files", ["a.csv", "b.csv"], 4), ("artifacts", 1, 4), ("combined", 1, 4)],
)
def test_two_files_chosen_together_follow_the_layout(browser_page, host, layout, grids, rows):
    _base, tmp = host
    first, second = tmp / "a.csv", tmp / "b.csv"
    first.write_text("Time,Host\n2026-11-01T10:00:00Z,PC01\n2026-11-01T10:01:00Z,PC02\n")
    second.write_text("Time,Host\n2026-11-01T10:02:00Z,PC03\n2026-11-01T10:03:00Z,PC04\n")
    page = browser_page
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick(f'tr:has(td:text-is("Layout {layout}")) td >> nth=0')
    page.wait_for_function(
        f"document.getElementById('casecombo-label').innerText.includes('Layout {layout}')"
    )
    page.select_option("#import-layout", layout)
    pick_import_source(page, "import-file")
    page.wait_for_selector("#import-modal.show")
    page.set_input_files("#preview-input", [str(first), str(second)])
    page.wait_for_function("!document.getElementById('preview-import').disabled", timeout=15000)
    page.click("#preview-import")
    page.wait_for_selector("#body tr[data-row]", timeout=60000)
    names = page.eval_on_selector_all(
        "#tree .node.child", "els => els.map(e => e.innerText.trim())"
    )
    if isinstance(grids, list):
        assert names == grids
    else:
        assert len(names) == grids, names
    # Whatever the layout, no row is lost: the footer of the first grid plus the others is 4.
    counts = page.evaluate(
        "Promise.all(state.openCase.analyses.map((a) => fetch(url(`/api/cases/${state.openCase.id}`))"
        ".then((r) => r.json()).then((c) => c.analyses.find((x) => x.index === a.index).source_info.rows)))"
    )
    assert sum(counts) == rows, counts


def test_the_layout_changes_on_the_fly_on_what_is_already_imported(browser_page, host):
    """Choosing another layout after the import lays the same rows out again, both ways."""
    _base, tmp = host
    first, second = tmp / "a.csv", tmp / "b.csv"
    first.write_text("Time,Host\n2026-11-01T10:00:00Z,PC01\n2026-11-01T10:01:00Z,PC02\n")
    second.write_text("Time,Host\n2026-11-01T10:02:00Z,PC03\n2026-11-01T10:03:00Z,PC04\n")
    page = browser_page
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Layout artifacts")) td >> nth=0')
    page.wait_for_function(
        "document.getElementById('casecombo-label').innerText.includes('Layout artifacts')"
    )
    page.select_option("#import-layout", "artifacts")
    pick_import_source(page, "import-file")
    page.wait_for_selector("#import-modal.show")
    page.set_input_files("#preview-input", [str(first), str(second)])
    page.wait_for_function("!document.getElementById('preview-import').disabled", timeout=15000)
    page.click("#preview-import")
    page.wait_for_selector("#body tr[data-row]", timeout=60000)

    def grids():
        return page.eval_on_selector_all(
            "#tree .node.child", "els => els.map(e => e.innerText.trim())"
        )

    assert len(grids()) == 1, grids()
    page.click("#grid-tools")
    page.click('.menu.show [data-act="group-column"]')
    page.locator("#group-levels [data-group-level]").last.check()
    page.click('[data-act="group-apply"]')
    page.wait_for_selector("#body tr[data-group]")
    for layout, expected in (("files", 2), ("combined", 1), ("artifacts", 1), ("files", 2)):
        page.select_option("#import-layout", layout)
        assert (
            "Large cases can take several minutes"
            in page.locator("#import-progress-note").inner_text()
        )
        page.wait_for_function(
            "document.getElementById('status').innerText.match(/Layout changed|Already laid out/)",
            timeout=60000,
        )
        page.wait_for_selector("#body tr[data-row]", timeout=60000)
        assert page.locator("#group-chips .gchip").count() == 0
        assert len(grids()) == expected, (layout, grids())
        total = page.evaluate(
            "fetch(url(`/api/cases/${state.openCase.id}`)).then((r) => r.json())"
            ".then((c) => c.analyses.reduce((n, a) => n + a.source_info.rows, 0))"
        )
        assert total == 4, (layout, total)


def test_inspect_sources_then_split_and_reassemble_from_tree(browser_page, host):
    _base, tmp = host
    page = browser_page
    files = []
    for index, name in enumerate(("amcache-a.csv", "amcache-b.csv", "prefetch-a.csv")):
        path = tmp / name
        path.write_text(f"Host,User\nPC{index},Alice{index}\n")
        files.append(str(path))
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Layout artifacts")) td >> nth=0')
    page.wait_for_function("state.openCase?.name === 'Layout artifacts'")
    page.select_option("#import-layout", "artifacts")
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", files)
    page.click("#preview-import")
    page.locator("#tree [data-analysis]").filter(has_text="Amcache").first.click(timeout=60000)
    page.click("[data-grid-provenance]")
    page.locator("#integrity-modal h3").filter(has_text="Merged source files").wait_for(
        timeout=3000
    )
    page.get_by_role("searchbox", name="Find a source").fill("amcache-b.csv")
    assert page.locator("#integrity-body [data-source-row]").count() == 1
    page.locator("#integrity-body [data-source-row]").click()
    page.wait_for_function("!document.querySelector('#integrity-modal.show')")
    page.locator("#source-row-modal.show [data-act='settings-close']").click()
    page.get_by_role("button", name="Split Amcache into 2 grids").click()
    page.wait_for_function("state.openCase?.analyses.length === 3")
    page.get_by_role("button", name="Reassemble Amcache").first.click()
    page.wait_for_function("state.openCase?.analyses.length === 2")


def test_layout_failure_refreshes_published_grids_before_retry(browser_page, host, monkeypatch):
    from fireblade.web.service import Library

    page = browser_page
    _, tmp = host
    library = Library(tmp / "cases")
    identifier = next(
        case["id"] for case in library.cases()["cases"] if case["name"] == "Layout files"
    )
    for label in ("first", "second"):
        source = tmp / label
        source.mkdir()
        (source / "one.csv").write_text(f"Host\n{label}-1\n")
        (source / "two.csv").write_text(f"Host\n{label}-2\n")
        library.import_source(identifier, source, organization="artifacts")
    library.close()
    publish = Library._merge_session
    attempts = []

    def interrupted(self, *args, **kwargs):
        if kwargs.get("drop_paths"):
            attempts.append(args[1])
            if len(attempts) == 2:
                raise OSError("Temporary session write failure")
        return publish(self, *args, **kwargs)

    monkeypatch.setattr(Library, "_merge_session", interrupted)
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Layout files")) td >> nth=0')
    page.wait_for_function("state.openCase?.analyses.length === 2")
    page.select_option("#import-layout", "files")
    page.wait_for_function(
        "!document.getElementById('import-layout').disabled && "
        "document.getElementById('status').textContent.includes('Temporary session write failure')"
    )
    assert page.evaluate("state.openCase.analyses.length") == 3
    page.select_option("#import-layout", "files")
    page.wait_for_function("state.openCase?.analyses.length === 4")
