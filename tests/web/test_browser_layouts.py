"""The layout selector: one grid per file, per artifact family, or one for everything.

Two files chosen together in the Import dialog are one collection, and the layout says how that
collection is laid out. They used to be imported one after the other, so the family and the
combined layouts gave two grids where they promise one.

Skipped without Playwright and a Chromium; never failed for lack of them.
"""

import os
import threading

import pytest
from _audit import pick_import_source
from _browser import dismiss_feedback, serving  # noqa: E402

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
    dismiss_feedback(page)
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


@pytest.mark.skipif(bool(os.environ.get("FIREBLADE_TEST_IMAGE")), reason="holds the local writer")
@pytest.mark.parametrize("cancel", [True, False])
def test_combined_preview_is_visible_before_grid_publication(
    browser_page, host, monkeypatch, cancel
):
    from fireblade.core import family_projection

    page = browser_page
    _, tmp = host
    sources = []
    for i in range(2):
        source = tmp / f"source-{i}.csv"
        source.write_text(f"TimeCreated,Marker\n2026-01-0{i + 1}T00:00:00Z,000{i}\n")
        sources.append(str(source))
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Layout artifacts")) td >> nth=0')
    page.wait_for_function("state.openCase?.name === 'Layout artifacts'")
    page.select_option("#import-layout", "artifacts")
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", sources)
    page.click("#preview-import")
    page.wait_for_selector("#body tr[data-row]", timeout=60000)

    release = threading.Event()
    verify = family_projection.verified_reuse

    def hold_publication(collection, families):
        assert release.wait(25)
        return verify(collection, families)

    monkeypatch.setattr(family_projection, "verified_reuse", hold_publication)
    try:
        page.select_option("#import-layout", "combined")
        table = page.get_by_role("table", name="Combined grid preview")
        table.wait_for(timeout=15000)
        assert "Read-only preview" in table.locator("caption").inner_text()
        assert "0000" in table.locator("tbody tr").first.inner_text()
        assert "0001" in table.locator("tbody tr").last.inner_text()
        assert page.evaluate("state.openCase.layout") == "artifacts"
        job = page.evaluate("displayedOperation.job")
        endpoint = host[0] + f"/api/tasks/{job}/preview"
        assert page.request.get(endpoint).headers["cache-control"] == "no-store"
        if cancel:
            page.get_by_role("button", name="Keep running in background").click()
            assert page.locator("#import-preview-rows table").count() == 0
            assert page.request.post(host[0] + f"/api/tasks/{job}/cancel").ok
            assert page.request.get(host[0] + f"/api/tasks/{job}/preview").status == 404
    finally:
        release.set()
    if cancel:
        page.wait_for_function("!pendingLayoutChanges.size")
        assert page.evaluate("state.openCase.layout") == "artifacts"
    else:
        page.wait_for_function("state.openCase?.layout === 'combined'")
    assert not table.is_visible()
    assert page.request.get(host[0] + f"/api/tasks/{job}/preview").status == 404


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


def test_splitting_an_inactive_family_reveals_its_source_folders(browser_page, host):
    from contextlib import closing

    from fireblade.web.service import Library

    _, tmp = host
    root = tmp / "Evidence"
    deep = root / "Acquisition" / "Windows" / "Inventory"
    for machine in ("Client A", "Client B"):
        folder = deep / machine
        folder.mkdir(parents=True)
        (folder / f"amcache-{machine}.csv").write_text(f"Host,User\n{machine},Alice\n")
    (root / "prefetch.csv").write_text("Host,User\nControl,Bob\n")
    with closing(Library(tmp / "cases")) as library:
        identifier = next(
            c["id"] for c in library.cases()["cases"] if c["name"] == "Layout artifacts"
        )
        library.import_source(identifier, root, organization="artifacts")

    page = browser_page
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Layout artifacts")) td >> nth=0')
    tree = page.locator("#tree")
    tree.locator("[data-analysis]").filter(has_text="Prefetch").click()
    tree.get_by_role("button", name="Split Amcache into 2 grids").click()
    page.wait_for_function("state.openCase?.analyses.length === 3")
    for machine in ("Client A", "Client B"):
        branch = tree.locator("[data-group-key]").filter(has=page.get_by_text(machine, exact=True))
        assert branch.get_attribute("aria-expanded") == "true"
    assert tree.get_by_role("button", name="Reassemble Amcache").count() == 1
    assert tree.locator("[data-analysis].sel").filter(has_text="amcache-").is_visible()
    tree.get_by_role("button", name="Reassemble Amcache").first.click()
    page.wait_for_function("state.openCase?.analyses.length === 2")
    assert tree.get_by_role("button", name="Split Amcache into 2 grids").is_visible()


@pytest.mark.parametrize("mode", ["folders", "flat"])
def test_split_family_stays_at_collection_level_across_folder_pages(browser_page, host, mode):
    from contextlib import closing

    from fireblade.web.service import Library

    _, tmp = host
    root = tmp / "Evidence"
    roots = [root / f"Workstation {number:02d}" for number in range(33)]
    for folder in roots:
        folder.mkdir(parents=True)
    for folder in roots[-2:]:
        (folder / "amcache.csv").write_text(f"Host,User\n{folder.name},Alice\n")
    with closing(Library(tmp / "cases")) as library:
        identifier = next(
            c["id"] for c in library.cases()["cases"] if c["name"] == "Layout artifacts"
        )
        library.import_source(identifier, root, organization="artifacts")

    page = browser_page
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Layout artifacts")) td >> nth=0')
    page.select_option("#tree-mode", mode)
    tree = page.locator("#tree")
    tree.get_by_role("button", name="Split Amcache into 2 grids").click()
    page.wait_for_function("state.openCase?.analyses.length === 2")
    family = tree.locator("[data-group-key]").filter(
        has=page.get_by_text("Amcache (2)", exact=True)
    )
    assert family.is_visible()
    assert family.get_attribute("aria-expanded") == "true"
    shortcut = tree.locator("[data-split-analysis]").filter(has_text="Workstation 32")
    shortcut.click()
    page.locator("#body").get_by_text("Workstation 32", exact=True).wait_for()

    page.reload()
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Layout artifacts")) td >> nth=0')
    family.get_by_role("button", name="Reassemble Amcache").click()
    tree.get_by_role("button", name="Split Amcache into 2 grids").wait_for()


@pytest.mark.skipif(
    bool(os.environ.get("FIREBLADE_TEST_IMAGE")), reason="injects an in-process writer failure"
)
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


def test_mixed_case_can_choose_the_layout_displayed_for_the_previous_case(browser_page, host):
    from fireblade.web.service import Library

    page = browser_page
    _, tmp = host
    library = Library(tmp / "cases")
    cases = {item["name"]: item["id"] for item in library.cases()["cases"]}
    try:
        for case, layout, label in (
            ("Layout combined", "combined", "first"),
            ("Layout files", "combined", "second"),
            ("Layout files", "files", "third"),
        ):
            folder = tmp / label
            folder.mkdir()
            for name in ("a", "b"):
                (folder / f"{name}.csv").write_text(f"Host\n{label}-{name}\n")
            library.import_source(cases[case], folder, organization=layout)
    finally:
        library.close()
    for case in ("Layout combined", "Layout files"):
        page.click('.tabs .tab:text-is("Cases")')
        page.get_by_role("cell", name=case, exact=True).dblclick()
        page.wait_for_function("name => state.openCase?.name === name", arg=case)
    assert page.locator("#import-layout option:checked").inner_text() == "Mixed layouts"
    page.select_option("#import-layout", "combined")
    page.wait_for_function("state.openCase?.layout === 'combined'")
    assert sorted(page.evaluate("state.openCase.analyses.map(a => a.source_info.rows)")) == [2, 2]


@pytest.mark.parametrize("family_change", [False, True], ids=["all-grids", "one-family"])
def test_layout_change_waits_for_pending_grid_preferences(browser_page, host, family_change):
    from fireblade.web.service import Library

    page = browser_page
    _, tmp = host
    root = tmp / "evidence"
    root.mkdir()
    (root / "amcache-a.csv").write_text("Name,Value\na,1\n")
    (root / "amcache-b.csv").write_text("Name,Value\nb,2\n")
    service = Library(tmp / "cases")
    try:
        identifier = next(
            c["id"] for c in service.cases()["cases"] if c["name"] == "Layout artifacts"
        )
        service.import_source(identifier, root, organization="artifacts")
    finally:
        service.close()
    page.click('.tabs .tab:text-is("Cases")')
    page.dblclick('tr:has(td:text-is("Layout artifacts")) td >> nth=0')
    page.wait_for_selector("#body tr[data-row]")

    tasks = []
    page.on(
        "request",
        lambda r: tasks.append(r.post_data_json)
        if r.url.endswith("/tasks") and r.method == "POST"
        else None,
    )

    def fail_save(route):
        if route.request.method == "POST":
            route.fulfill(status=400, json={"detail": "Grid preferences could not be saved"})
        else:
            route.continue_()

    page.route("**/display", fail_save)
    # Schedule a preference write and use the selector before its debounce fires.
    # An index can point to another source immediately after either layout operation.
    change = """family => {
        state.widths[1] = 192;
        saveLayoutSoon();
        if (family) document.querySelector('#tree [data-family-layout]').click();
        else {
          const select = document.getElementById('import-layout');
          select.value = 'files';
          select.dispatchEvent(new Event('change'));
        }
    }"""
    page.evaluate(change, family_change)
    page.wait_for_function("!pendingLayoutChanges.size && !pendingLayouts.size")
    assert not tasks
    assert "Grid preferences could not be saved" in page.locator("#status").inner_text()
    assert page.input_value("#import-layout") == "artifacts"
    assert page.evaluate("state.openCase.analyses.length") == 1

    page.unroute("**/display", fail_save)
    requests = []
    page.on(
        "request",
        lambda r: requests.append(r.url.rsplit("/", 1)[-1]) if r.method == "POST" else None,
    )
    page.evaluate(change, family_change)
    page.wait_for_function("!pendingLayoutChanges.size && state.openCase.analyses.length === 2")
    assert requests.index("display") < requests.index("tasks")


def test_slow_grid_preference_save_does_not_block_another_cases_layout(browser_page, host):
    from fireblade.web.service import Library

    page = browser_page
    _, tmp = host
    source = tmp / "evidence"
    source.mkdir()
    (source / "first.csv").write_text("ID\n1\n")
    (source / "second.csv").write_text("ID\n2\n")
    library = Library(tmp / "cases")
    try:
        cases = {item["name"]: item["id"] for item in library.cases()["cases"]}
        for name in ("Layout files", "Layout artifacts"):
            library.import_source(cases[name], source, organization="files")
    finally:
        library.close()

    def open_case(name):
        page.click('.tabs .tab:text-is("Cases")')
        page.get_by_role("cell", name=name, exact=True).dblclick()
        page.wait_for_function(
            "name => state.openCase?.name === name && rowsRequest === null", arg=name
        )

    open_case("Layout files")
    slow = "**/cases/" + cases["Layout files"] + "/analyses/0/display"
    held = []
    page.route(
        slow,
        lambda route: held.append(route) if route.request.method == "POST" else route.continue_(),
    )
    with page.expect_request(
        lambda request: request.method == "POST" and request.url.endswith("/display")
    ):
        page.evaluate("() => { state.widths[1] = 192; saveLayoutSoon(); }")
    try:
        open_case("Layout artifacts")
        # This case's own display preference must still reach the service first.
        with page.expect_request("**/cases/" + cases["Layout artifacts"] + "/tasks", timeout=8000):
            page.evaluate("() => { state.widths[1] = 220; saveLayoutSoon(); }")
            page.select_option("#import-layout", "artifacts")
        page.wait_for_function(
            "state.openCase?.layout === 'artifacts' && !pendingLayoutChanges.size"
        )
        page.evaluate(
            "() => { window.allLayoutsSaved = false; "
            "flushLayouts().then(() => { window.allLayoutsSaved = true; }); }"
        )
        assert not page.evaluate("window.allLayoutsSaved")
    finally:
        for route in held:
            route.continue_()
    page.wait_for_function("window.allLayoutsSaved && !pendingLayouts.size")
