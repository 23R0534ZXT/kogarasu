"""Import entry points through Chromium, with independent data and provenance checks."""

import csv
import hashlib
import io
import shutil
import sqlite3
import time
from pathlib import Path

import httpx
import pytest
from _audit import column_values, command, headers, pick_import_source, rows, total

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402


def _case_url(page, server):
    return f"{server[0]}/api/cases/{page.evaluate('state.openCase.id')}"


def _analyses(page, server):
    return httpx.get(_case_url(page, server), timeout=30).raise_for_status().json()["analyses"]


def _files(page, server):
    return (
        httpx.get(_case_url(page, server) + "/collection-files", timeout=30)
        .raise_for_status()
        .json()["files"]
    )


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _open(page, action="import-file", entry=".toolbar"):
    pick_import_source(page, action, entry=entry)


def _path(page, path, count=1):
    page.fill("#preview-server", str(path))
    page.click('[data-act="preview-path"]')
    expect(page.locator(".preview-card")).to_have_count(count)
    expect(page.locator("#preview-server")).to_be_enabled(timeout=20000)


def _upload(page, paths):
    with page.expect_file_chooser() as chooser:
        page.click("#preview-choose")
    chooser.value.set_files([str(path) for path in paths])
    expect(page.locator(".preview-card")).to_have_count(len(paths), timeout=30000)
    expect(page.locator("#preview-choose")).to_be_enabled()


def _choose_layout(page, layout):
    page.select_option("#import-layout", layout)


def _finish(page, count):
    expect(page.locator("#preview-import")).to_be_enabled(timeout=20000)
    page.click("#preview-import")
    expect(page.locator("#status")).to_contain_text(f"{count} file(s) imported", timeout=45000)
    expect(page.locator("#import-progress-modal")).to_be_hidden()
    page.wait_for_function("rowsRequest === null")


def _grid(page, analysis):
    # Supporting-file families may be collapsed by default.
    page.click("#tree-expand")
    page.locator(f'#tree .node.child[data-analysis="{analysis["index"]}"]').first.click()
    page.wait_for_function(
        "(index) => state.analysis === index && rowsRequest === null",
        arg=analysis["index"],
    )


def _assert_values(page, column, expected):
    page.wait_for_selector("#body tr[data-row]")
    assert total(page) == len(expected)
    assert rows(page) == len(expected)
    assert sorted(column_values(page, column)) == sorted(expected)


def test_partial_sqlite_read_is_visible_as_warning_in_the_real_import_workflow(
    empty_page, server, tmp_path
):
    live = tmp_path / "live.sqlite"
    source = tmp_path / "capture.sqlite"
    wal = source.with_name(source.name + "-wal")
    with sqlite3.connect(live) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE observations (ID TEXT, Label TEXT)")
        connection.execute("INSERT INTO observations VALUES ('0001','checkpointed')")
        connection.commit()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for identifier, label in (("0002", "committed"), ("0003", "interrupted copy")):
            connection.execute("INSERT INTO observations VALUES (?,?)", (identifier, label))
            connection.commit()
        shutil.copyfile(live, source)
        wal.write_bytes(live.with_name(live.name + "-wal").read_bytes()[:-17])
    before = [_hash(path) for path in (source, wal)]
    page = empty_page
    _open(page)
    _path(page, source)
    _finish(page, 1)
    expect(page.locator("#status")).to_contain_text("warnings or incomplete results")
    [analysis] = _analyses(page, server)
    _grid(page, analysis)
    _assert_values(page, "ID", ["0001", "0002"])
    assert [_hash(path) for path in (source, wal)] == before


@pytest.mark.parametrize("layout", ["artifacts", "combined"])
def test_local_paths_selected_together_follow_layout_and_preserve_contents(
    empty_page, server, tmp_path, layout
):
    # Both paths are server-mounted evidence, deliberately outside the case.
    folder = tmp_path / "read-only-export"
    folder.mkdir()
    first = folder / "north.csv"
    second = folder / "south.csv"
    first.write_text("Site,Code\nNorth,010\nNorth,011\n")
    second.write_text("Site,Code\nSouth,020\n")
    before = {first: _hash(first), second: _hash(second)}
    page = empty_page
    _choose_layout(page, layout)
    _open(page, entry="menu")
    _path(page, first)
    _path(page, second, 2)
    assert "010" in page.locator(".preview-card").nth(0).inner_text()
    assert "020" in page.locator(".preview-card").nth(1).inner_text()
    _finish(page, 2)
    analyses = _analyses(page, server)
    assert len(analyses) == 1, analyses
    _assert_values(page, "Code", ["010", "011", "020"])
    report = _files(page, server)
    assert sorted((Path(file["name"]).name, file["sha256"], file["status"]) for file in report) == [
        ("north.csv", before[first], "complete"),
        ("south.csv", before[second], "complete"),
    ]
    # Importing and merging must not rewrite these acquisition bytes.
    assert {first: _hash(first), second: _hash(second)} == before


def test_workbook_with_blank_initial_sheet_still_offers_populated_sheets(
    empty_page, server, tmp_path
):
    from openpyxl import Workbook

    source = tmp_path / "inventory.xlsx"
    book = Workbook()
    book.active.title = "Blank cover"
    page = book.create_sheet("Equipment")
    page.append(["Item", "Identifier"])
    page.append(["Monitor", "00042"])
    page.append(["Laptop", "00099"])
    book.save(source)
    book.close()
    digest = _hash(source)

    browser = empty_page
    _open(browser)
    _upload(browser, [source])
    selector = browser.locator("#preview-sheet")
    expect(selector).to_be_visible(timeout=8000)
    assert selector.locator("option").all_text_contents() == ["Blank cover", "Equipment"]
    assert browser.locator("#preview-import").is_disabled(), "blank first sheet cannot be imported"
    selector.select_option("Equipment")
    expect(browser.locator(".preview-sample")).to_contain_text("00099")
    selector.select_option("Blank cover")
    expect(selector).to_be_enabled()
    assert browser.locator("#preview-import").is_disabled()
    selector.select_option("Equipment")
    expect(browser.locator(".preview-sample")).to_contain_text("00099")
    _finish(browser, 1)
    _assert_values(browser, "Identifier", ["00042", "00099"])
    assert len(_analyses(browser, server)) == 1
    (file,) = _files(browser, server)
    assert file["sha256"] == digest
    assert file["status"] == "complete"
    assert "Equipment" in browser.locator("#pane-tabs").inner_text()


# Every exposed separator (plus auto) and encoding selection (including auto/BOM).
# The values, including leading zeroes, quotes and accents, are independent literals.
@pytest.mark.parametrize(
    ("delimiter", "choice", "codec", "encoding"),
    [
        (",", ",", "utf-8", "utf-8"),
        (";", ";", "cp1252", "cp1252"),
        ("|", "|", "latin-1", "latin-1"),
        ("\t", "\t", "utf-16", "utf-16"),
        (",", "", "utf-32", "utf-32"),
        (";", "", "utf-8-sig", "auto"),
    ],
)
def test_explicit_csv_decoding_survives_preview_and_import(
    empty_page, server, tmp_path, delimiter, choice, codec, encoding
):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=delimiter)
    writer.writerow(["Name", "Code", "Detail"])
    writer.writerow(["René", "0007", f"left{delimiter}right"])
    writer.writerow(["Málaga", "0042", 'He said "hello"'])
    writer.writerow(["Zürich", "0050", "two lines\nsecond line"])
    source = tmp_path / "acquisition.csv"
    source.write_bytes(stream.getvalue().encode(codec))
    digest = _hash(source)
    page = empty_page
    # Exercise the keyboard entry point and set options before the upload.
    page.keyboard.press("Control+o")
    expect(page.locator("#import-modal")).to_be_visible()
    if encoding in ("cp1252", "latin-1"):
        # The analyst also changes options after the initial sample. Both
        # re-preview and the eventual import must use the corrected reading.
        _upload(page, [source])
        page.select_option("#preview-encoding", encoding)
        page.select_option("#preview-delimiter", choice)
    else:
        page.select_option("#preview-encoding", encoding)
        page.select_option("#preview-delimiter", choice)
        _upload(page, [source])
    preview = page.locator(".preview-sample")
    expect(preview).to_contain_text("René")
    expect(preview).to_contain_text("0042")
    expect(preview).to_contain_text(f"left{delimiter}right")
    page.select_option("#import-layout", "files")
    _finish(page, 1)
    _assert_values(page, "Code", ["0007", "0042", "0050"])
    assert column_values(page, "Name") == ["René", "Málaga", "Zürich"]
    # The DOM retains tabs and newlines inside a single cell; innerText
    # collapses this whitespace in ordinary grid presentation.
    at = headers(page).index("Detail") + 1
    assert page.locator(f"#body tr[data-row] td:nth-child({at})").all_text_contents() == [
        f"left{delimiter}right",
        'He said "hello"',
        "two lines\nsecond line",
    ]
    analyses = _analyses(page, server)
    assert len(analyses) == 1 and analyses[0]["source_info"]["sha256"] == digest
    assert _hash(source) == digest


def test_multiple_uploaded_name_collisions_keep_both_original_bytes(empty_page, server, tmp_path):
    first = tmp_path / "north" / "capture.csv"
    second = tmp_path / "south" / "capture.csv"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text("Ref,Place\n001,North\n")
    second.write_text("Ref,Place\n002,South\n003,South\n")
    expected = {_hash(first): ["001"], _hash(second): ["002", "003"]}
    page = empty_page
    _open(page)
    _upload(page, [first, second])
    expect(page.locator(".preview-card").nth(0)).to_contain_text("North")
    expect(page.locator(".preview-card").nth(1)).to_contain_text("South")
    page.select_option("#import-layout", "files")
    _finish(page, 2)
    analyses = _analyses(page, server)
    assert len(analyses) == 2
    for analysis in analyses:
        _grid(page, analysis)
        digest = analysis["source_info"]["sha256"]
        _assert_values(page, "Ref", expected[digest])
        assert _hash(Path(analysis["source_info"]["path"])) == digest
    assert {item["source_info"]["sha256"] for item in analyses} == set(expected)
    assert {file["sha256"] for file in _files(page, server)} == set(expected)


@pytest.mark.parametrize("layout", ["files", "artifacts", "combined"])
def test_nested_browser_folder_has_exact_data_and_relative_sources(
    empty_page, server, tmp_path, layout
):
    folder = tmp_path / "acquisition"
    paths = [folder / "north" / "events.csv", folder / "south" / "events.csv"]
    for p in paths:
        p.parent.mkdir(parents=True)
    paths[0].write_text("Name;Code\nÉmile;011\n", encoding="latin-1")
    paths[1].write_text("Name;Code\nInès;021\nInès;022\n", encoding="latin-1")
    expected = {_hash(paths[0]): ["011"], _hash(paths[1]): ["021", "022"]}
    page = empty_page
    _choose_layout(page, layout)
    # The folder keyboard entrance has its own chooser, and the worker
    # selector describes this operation, not the persistent preference.
    page.keyboard.press("Control+Shift+i")
    expect(page.locator("#import-modal")).to_be_visible()
    page.select_option("#preview-delimiter", ";")
    page.select_option("#preview-encoding", "latin-1")
    with page.expect_file_chooser() as chooser:
        page.click("#preview-choose")
    chooser.value.set_files(str(folder))
    expect(page.locator("#preview-note")).to_contain_text("2 file(s) ready", timeout=30000)
    expect(page.locator("#import-space")).to_contain_text("Available case storage")
    if page.locator("#import-threads").is_enabled():
        page.locator("#import-threads").press("Home")
    _finish(page, 2)
    analyses = _analyses(page, server)
    if layout == "files":
        assert len(analyses) == 2
        for analysis in analyses:
            _grid(page, analysis)
            _assert_values(page, "Code", expected[analysis["source_info"]["sha256"]])
    else:
        assert len(analyses) == 1
        _assert_values(page, "Code", ["011", "021", "022"])
    # Verify both relative paths remain independent and the bytes are unchanged.
    report = _files(page, server)
    assert len(report) == 2
    assert {(Path(f["path"]).parent.name, Path(f["path"]).name) for f in report} == {
        ("north", "events.csv"),
        ("south", "events.csv"),
    }
    assert {f["sha256"] for f in report} == set(expected)
    assert all(f["status"] == "complete" and _hash(Path(f["path"])) == f["sha256"] for f in report)
    page.click("#tab-imports")
    expect(page.locator("#imports-summary")).to_contain_text("2 file(s) read, 0 not read")
    page.click("#imports-refresh")
    expect(page.locator("#imports-rows tr[data-import]")).to_have_count(2)


def test_drop_multiple_benign_files_opens_preview_and_reads_them(empty_page, server):
    page = empty_page
    # Browser drops expose a DataTransfer with File objects. The same drop
    # listener handles actual desktop file drag-and-drop.
    data = page.evaluate_handle(
        r"""() => {
          const transfer = new DataTransfer();
          transfer.items.add(new File(["Label,Count\nAlpha,17\n"], "alpha.csv", {type: "text/csv"}));
          transfer.items.add(new File(["Label,Count\nBravo,28\n"], "bravo.csv", {type: "text/csv"}));
          return transfer;
        }"""
    )
    page.dispatch_event("body", "drop", {"dataTransfer": data})
    expect(page.locator("#import-modal")).to_be_visible()
    expect(page.locator(".preview-card")).to_have_count(2)
    page.select_option("#import-layout", "files")
    _finish(page, 2)
    observed = {}
    for analysis in _analyses(page, server):
        _grid(page, analysis)
        _assert_values(page, "Label", ["Alpha" if analysis["label"] == "alpha.csv" else "Bravo"])
        observed[column_values(page, "Label")[0]] = column_values(page, "Count")[0]
    assert observed == {"Alpha": "17", "Bravo": "28"}


def test_repeated_source_rows_are_distinct_import_instances(empty_page, server, tmp_path):
    from openpyxl import Workbook

    source = tmp_path / "observations.xlsx"
    book = Workbook()
    book.active.title = "Part A"
    book.active.append(["Value"])
    book.active.append(["first record"])
    other = book.create_sheet("Part B")
    other.append(["Value"])
    other.append(["second record"])
    book.save(source)
    book.close()

    page = empty_page
    for sheet, expected in (("Part A", "first record"), ("Part B", "second record")):
        _open(page)
        _path(page, source)
        page.select_option("#preview-sheet", sheet)
        expect(page.locator(".preview-sample")).to_contain_text(expected)
        _finish(page, 1)
    analyses = _analyses(page, server)
    assert len(analyses) == 2
    for analysis in analyses:
        _grid(page, analysis)
        _assert_values(
            page, "Value", ["first record" if "Part A" in analysis["label"] else "second record"]
        )
    page.click("#tab-imports")
    table = page.locator("#imports-rows tr[data-import]")
    expect(table).to_have_count(2)
    assert sorted(table.locator("td:nth-child(5)").all_text_contents()) == sorted(
        item["label"] for item in analyses
    )
    for sheet, value in [("Part A", "first record"), ("Part B", "second record")]:
        row = table.filter(has_text=sheet)
        row.click()
        assert page.locator("#imports-rows tr[data-import].sel").count() == 1
        page.click('[data-act="import-view-file"]')
        expect(page.locator("#collected-preview-body")).to_contain_text(value)
        page.keyboard.press("Escape")


def test_mixed_file_and_workbook_selection_uses_layout_for_plain_files(
    empty_page, server, tmp_path
):
    from openpyxl import Workbook

    first = tmp_path / "alpha.csv"
    first.write_text("Record,Code\nAlpha,001\n")
    second = tmp_path / "beta.csv"
    second.write_text("Record,Code\nBeta,002\nBeta,003\n")
    source = tmp_path / "book.xlsx"
    book = Workbook()
    book.active.title = "Overview"
    book.active.append(["Record", "Code"])
    book.active.append(["Not selected", "999"])
    sheet = book.create_sheet("Inventory")
    sheet.append(["Record", "Code"])
    sheet.append(["Inventory record", "007"])
    book.save(source)
    book.close()
    page = empty_page
    _choose_layout(page, "artifacts")
    _open(page)
    _upload(page, [first, source, second])
    page.select_option("#preview-sheet", "Inventory")
    expect(page.locator(".preview-card", has_text="book.xlsx")).to_contain_text("Inventory record")
    _finish(page, 3)
    analyses = _analyses(page, server)
    assert len(analyses) == 2, "two CSV files of the selected layout + one independent worksheet"
    for analysis in analyses:
        _grid(page, analysis)
        expected = ["007"] if "Inventory" in analysis["label"] else ["001", "002", "003"]
        _assert_values(page, "Code", expected)
    report = _files(page, server)
    assert len(report) == 3
    assert {f["sha256"] for f in report} == {_hash(first), _hash(second), _hash(source)}


def test_two_local_folders_and_a_file_follow_one_combined_layout(empty_page, server, tmp_path):
    north = tmp_path / "north"
    south = tmp_path / "south"
    north.mkdir()
    south.mkdir()
    first = north / "events.csv"
    second = south / "events.csv"
    third = tmp_path / "notes.csv"
    first.write_text("Record,Code\nNorth,001\nNorth,002\n")
    second.write_text("Record,Code\nSouth,003\n")
    third.write_text("Record,Code\nAdditional,004\n")
    page = empty_page
    _choose_layout(page, "combined")
    _open(page, "import-folder")
    _path(page, north)
    _path(page, south, 2)
    _path(page, third, 3)
    if page.locator("#import-threads").is_enabled():
        page.locator("#import-threads").press("Home")
    _finish(page, 3)
    assert len(_analyses(page, server)) == 1
    _assert_values(page, "Code", ["001", "002", "003", "004"])
    report = _files(page, server)
    assert {f["path"]: f["sha256"] for f in report} == {
        str(p): _hash(p) for p in (first, second, third)
    }


def test_local_archives_selected_together_reuse_confirmed_password(empty_page, server, tmp_path):
    pyzipper = pytest.importorskip("pyzipper")
    password = "audit-fixture-password"
    paths = []
    for name, code in (("alpha", "001"), ("beta", "002")):
        path = tmp_path / f"{name}.zip"
        with pyzipper.AESZipFile(path, "w", encryption=pyzipper.WZ_AES) as archive:
            archive.setpassword(password.encode())
            archive.writestr(f"{name}.csv", f"Record,Code\n{name},{code}\n".encode())
        paths.append(path)

    page = empty_page
    _open(page)
    for i, path in enumerate(paths, 1):
        _path(page, path, i)
    page.select_option("#import-layout", "files")
    page.click("#preview-import")
    prompts = []
    deadline = time.monotonic() + 30
    prompt = page.locator("#ask-modal.show input[type=password]")
    try:
        while time.monotonic() < deadline:
            if prompt.count() and prompt.is_visible():
                prompts.append(page.locator("#ask-note").inner_text())
                prompt.fill(password)
                prompt.press("Enter")
            if not page.locator("#import-progress-modal").is_visible():
                break
            page.wait_for_timeout(100)
        expect(page.locator("#status")).to_contain_text("2 file(s) imported")
    finally:
        if prompt.count() and prompt.is_visible():
            page.locator('#ask-modal [data-act="ask-cancel"]').click()
    assert len(prompts) == 1, prompts
    analyses = _analyses(page, server)
    assert len(analyses) == 2
    observed = []
    for analysis in analyses:
        _grid(page, analysis)
        observed.extend(column_values(page, "Code"))
    assert sorted(observed) == ["001", "002"]
    assert {_hash(p) for p in paths}.issubset({f["sha256"] for f in _files(page, server)})


def test_preview_and_import_generic_text_json_and_binary_inventory(empty_page, server, tmp_path):
    plain = tmp_path / "observations.txt"
    plain.write_text("Blue desk\nRed chair\n", encoding="utf-8")
    data = tmp_path / "inventory.json"
    data.write_text('[{"Item":"Monitor","Count":2},{"Item":"Printer","Count":1}]')
    binary = tmp_path / "sample.bin"
    binary.write_bytes(b"\x00\x01\x00\x02" * 8)
    sources = [plain, data, binary]
    page = empty_page
    _open(page)
    _upload(page, sources)
    expect(page.locator(".preview-card", has_text="observations.txt")).not_to_contain_text(
        "No reader"
    )
    expect(page.locator(".preview-card", has_text="inventory.json")).to_contain_text(
        "Readers that would run: Files"
    )
    expect(page.locator(".preview-card", has_text="sample.bin")).to_contain_text(
        "Readers that would run: Inventory"
    )
    page.select_option("#import-layout", "files")
    _finish(page, 3)
    analyses = _analyses(page, server)
    assert len(analyses) == 3
    for analysis in analyses:
        _grid(page, analysis)
        if analysis["label"] == "observations.txt":
            assert rows(page) == 2
            expect(page.locator("#body")).to_contain_text("Blue desk")
            expect(page.locator("#body")).to_contain_text("Red chair")
        elif analysis["label"] == "inventory.json":
            _assert_values(page, "Item", ["Monitor", "Printer"])
            assert column_values(page, "Count") == ["2", "1"]
        else:
            assert rows(page) == 1
            expect(page.locator("#body")).to_contain_text(_hash(binary))
            assert column_values(page, "Size") == ["32"]
    expected = {source.name: _hash(source) for source in sources}
    report = _files(page, server)
    # Binary inventory has one generated CSV receipt in addition to the
    # acquired files. Distinguish it from the original evidence paths and bytes.
    evidence = server[1] / page.evaluate("state.openCase.id") / "evidence"
    acquired = [f for f in report if Path(f["path"]).is_relative_to(evidence)]
    assert {f["name"]: f["sha256"] for f in acquired} == expected
    assert all(_hash(Path(f["path"])) == f["sha256"] for f in acquired)
    produced = [f for f in report if f not in acquired]
    assert len(produced) == 1 and produced[0]["name"] == "Files inventory.csv"
    assert _hash(Path(produced[0]["path"])) == produced[0]["sha256"]


def test_portable_case_chooser_roundtrip_preserves_uploaded_values_and_fingerprint(
    empty_page, server, tmp_path
):
    source = tmp_path / "fixture.csv"
    source.write_text("Item,Serial\nDesk,00001\nChair,00002\n", encoding="utf-8")
    original = _hash(source)
    page = empty_page
    _open(page)
    _upload(page, [source])
    page.select_option("#import-layout", "files")
    _finish(page, 1)
    _assert_values(page, "Serial", ["00001", "00002"])
    identifier = page.evaluate("state.openCase.id")
    bundle = tmp_path / "qualification.fireblade"
    with page.expect_download(timeout=45000) as downloaded:
        command(page, "export-portable")
    downloaded.value.save_as(str(bundle))
    page.click("#tab-cases")
    with page.expect_file_chooser() as selected:
        page.locator('#cases-view [data-act="import-portable"]:visible').first.click()
    with page.expect_response("**/import-package", timeout=45000) as imported:
        selected.value.set_files(str(bundle))
    assert imported.value.ok, imported.value.text()
    payload = imported.value.json()
    assert payload["id"] != identifier
    expect(page.locator("#status")).to_contain_text("Portable case imported")
    page.locator("tr[data-case]").filter(has_text=payload["name"]).first.dblclick()
    page.wait_for_function(
        "(id) => state.openCase?.id === id && rowsRequest === null", arg=payload["id"]
    )
    page.click("#tab-analyses")
    _assert_values(page, "Serial", ["00001", "00002"])
    assert column_values(page, "Item") == ["Desk", "Chair"]
    (analysis,) = _analyses(page, server)
    assert analysis["source_info"]["sha256"] == original
    assert _hash(Path(analysis["source_info"]["path"])) == original


def test_folder_binary_inventory_counts_original_sources_not_generated_csv(
    empty_page, server, tmp_path
):
    folder = tmp_path / "capture"
    folder.mkdir()
    first = folder / "a.bin"
    second = folder / "b.bin"
    text = folder / "notes.txt"
    first.write_bytes(b"\x00\x01\x00\x02" * 8)
    second.write_bytes(b"\x00\x05\x00\x06" * 10)
    text.write_text("Inventory note A\nInventory note B\n")
    expected = {p.name: _hash(p) for p in (first, second, text)}
    page = empty_page
    _open(page, "import-folder")
    _path(page, folder)
    expect(page.locator(".preview-card")).to_contain_text("3 file(s)")
    expect(page.locator("#preview-import")).to_be_enabled()
    page.select_option("#import-layout", "files")
    page.click("#preview-import")
    expect(page.locator("#status")).to_contain_text("file(s) imported", timeout=30000)
    assert "3 file(s) imported" in page.locator("#status").inner_text()
    analyses = _analyses(page, server)
    assert len(analyses) == 2
    for analysis in analyses:
        _grid(page, analysis)
        assert rows(page) == 2
        if analysis["label"] == "notes.txt":
            expect(page.locator("#body")).to_contain_text("Inventory note A")
            expect(page.locator("#body")).to_contain_text("Inventory note B")
        else:
            assert sorted(column_values(page, "Name")) == ["a.bin", "b.bin"]
            expect(page.locator("#body")).to_contain_text(expected["a.bin"])
            expect(page.locator("#body")).to_contain_text(expected["b.bin"])
    report = _files(page, server)
    assert {f["name"]: f["sha256"] for f in report if not f.get("generated")} == expected
    (generated,) = [f for f in report if f.get("generated")]
    assert generated["name"] == "Files inventory.csv"
    assert generated["sha256"] == _hash(Path(generated["path"]))
    page.click("#tab-imports")
    expect(page.locator("#imports-summary")).to_contain_text(
        "3 file(s) read, 0 not read, 1 generated reader output(s)"
    )
    row = page.locator("#imports-rows tr[data-import]", has_text="Files inventory.csv")
    expect(row.locator("td").first).to_contain_text("generated output")
    assert row.locator("td").last.get_attribute("title") == generated["sha256"]


def test_mixed_preview_does_not_submit_workbook_without_a_readable_header(
    empty_page, server, tmp_path
):
    from openpyxl import Workbook

    good = tmp_path / "readable.csv"
    good.write_text("Label,Ref\nObservation,001\n")
    blank = tmp_path / "blank.xlsx"
    workbook = Workbook()
    workbook.active.title = "Cover"
    workbook.save(blank)
    workbook.close()
    page = empty_page
    _open(page)
    _upload(page, [good, blank])
    expect(
        page.locator(".preview-card", has_text="blank.xlsx").locator(".preview-bad")
    ).to_be_visible()
    expect(page.locator("#preview-note")).to_contain_text("1 could not be previewed")
    page.select_option("#import-layout", "files")
    _finish(page, 1)
    (analysis,) = _analyses(page, server)
    assert analysis["label"] == "readable.csv"
    _assert_values(page, "Ref", ["001"])
    (file,) = _files(page, server)
    assert file["name"] == "readable.csv" and file["sha256"] == _hash(good)


@pytest.mark.parametrize("bulk", [False, True], ids=["row", "ticked"])
def test_sqlite_retry_targets_the_selected_receipt_not_an_equal_path(
    empty_page, server, tmp_path, bulk
):
    import json
    import sqlite3

    source = tmp_path / "catalog.sqlite"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE equipment (Item TEXT, Ref TEXT)")
        connection.executemany(
            "INSERT INTO equipment VALUES (?, ?)", [("Desk", "0001"), ("Chair", "0002")]
        )
        connection.execute("CREATE TABLE notes (Ticket TEXT, Detail TEXT)")
        connection.execute("INSERT INTO notes VALUES (?, ?)", ("010", "Inspection complete"))
    original = _hash(source)
    page = empty_page
    # Distinct recorded options let the examiner retain two separate reads
    # of this same original path. SQLite reader data itself remains unchanged.
    for codec in ("utf-8", "latin-1"):
        _open(page)
        page.select_option("#preview-encoding", codec)
        _path(page, source)
        expect(page.locator("#preview-import")).to_be_enabled()
        page.click("#preview-import")
        # Even a duplicate or a missing mapped reader has a distinct receipt
        # and remains an ordinary candidate for explicit raw-table re-reading.
        page.wait_for_function(
            """() => !document.querySelector('#import-progress-modal.show') &&
               (document.querySelector('#status').innerText.includes('file(s) imported') ||
                document.querySelector('#status').innerText.startsWith('Import failed'))""",
            timeout=30000,
        )
    reports = _files(page, server)
    assert len(reports) == 2
    assert {f["path"] for f in reports} == {str(source)}
    case = page.evaluate("state.openCase.id")

    def recorded_runs(collection):
        receipt = server[1] / case / "collections" / collection / "collection.json"
        recorded = json.loads(receipt.read_text())["files"]
        (file,) = [f for f in recorded if f["path"] == str(source)]
        return len(file["runs"])

    before = {file["collection"]: recorded_runs(file["collection"]) for file in reports}
    page.click("#tab-imports")
    page.click("#retry-open")
    page.select_option("#report-filter", "all")
    matches = page.locator(".retry-line", has_text="catalog.sqlite")
    expect(matches).to_have_count(2)
    chosen = matches.last.locator("[data-report-aside]").get_attribute("data-collection")
    other = matches.first.locator("[data-report-aside]").get_attribute("data-collection")
    assert chosen and other and chosen != other
    if bulk:
        matches.last.locator("input[data-retry-tick]").check()
        page.select_option("#retry-bulk-reader", "sqlite")
        expect(page.locator("#retry-bulk-reader option:checked")).to_have_text(
            "SQLite (raw tables)"
        )
        trigger = page.locator("#retry-bulk-run")
    else:
        matches.last.locator("select").select_option("sqlite")
        expect(matches.last.locator("select option:checked")).to_have_text("SQLite (raw tables)")
        trigger = matches.last.locator("[data-retry-run]")
    with page.expect_response(lambda response: response.url.endswith("/retry")) as retried:
        trigger.click()
    assert retried.value.ok
    assert retried.value.url.endswith(f"/collections/{chosen}/retry"), (
        "selected receipt was not used"
    )
    result = retried.value.json()
    assert result["analyses_added"] == 2
    assert recorded_runs(chosen) == before[chosen] + 1
    assert recorded_runs(other) == before[other]
    page.wait_for_function(
        "state.openCase?.analyses.some(a => a.source_info.parser === 'SQLiteTables') && rowsRequest === null"
    )
    page.click("#tab-analyses")
    raw = [
        item
        for item in _analyses(page, server)
        if item["source_info"].get("parser") == "SQLiteTables"
    ]
    assert len(raw) == 2
    assert {item["collection"]["key"] for item in raw} == {chosen}
    for analysis in raw:
        _grid(page, analysis)
        info = analysis["source_info"]
        assert info["sha256"] == original
        if info["reader_table"] == "equipment":
            _assert_values(page, "Ref", ["0001", "0002"])
            assert column_values(page, "Item") == ["Desk", "Chair"]
        else:
            assert info["reader_table"] == "notes"
            _assert_values(page, "Ticket", ["010"])
            assert column_values(page, "Detail") == ["Inspection complete"]
    assert _hash(source) == original
