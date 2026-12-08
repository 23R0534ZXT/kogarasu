"""Host import jobs can stop before publishing and recover after process death."""

import base64
import json
import subprocess
import sys
import time
from pathlib import Path
from threading import Event

import pytest
from openpyxl import Workbook
from openpyxl.worksheet._read_only import ReadOnlyWorksheet
from xlrd.sheet import Sheet

from fireblade.core.engine import Case
from fireblade.web.service import Library, ServiceError


def finished(library, job):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        state = library.import_job(job)
        if state["finished"]:
            return state
        time.sleep(0.02)
    pytest.fail("Import did not finish")


@pytest.mark.parametrize("has_dimensions", (True, False))
def test_excel_worker_reports_streamed_rows_and_publication(tmp_path, monkeypatch, has_dimensions):
    source = tmp_path / "sample.xlsx"
    book = Workbook(write_only=not has_dimensions)
    sheet = book.active if has_dimensions else book.create_sheet()
    sheet.append(["Host", "Action"])
    for row in range(600):
        sheet.append([f"LAB{row}", "Logon"])
    book.save(source)
    book.close()

    reading, allow_reading, indexing, allow_indexing, publishing, allow_publishing = (
        Event() for _ in range(6)
    )
    original_rows = ReadOnlyWorksheet.iter_rows
    original_excel = Case.import_excel
    original_publish = Library._publish_import

    def observe_rows(self, *args, **kwargs):
        for number, row in enumerate(original_rows(self, *args, **kwargs)):
            if number == 300:
                reading.set()
                assert allow_reading.wait(10)
            yield row

    def observe_index(self, *args, **kwargs):
        result = original_excel(self, *args, **kwargs)
        indexing.set()
        assert allow_indexing.wait(10)
        return result

    def observe_publish(self, *args, **kwargs):
        publishing.set()
        assert allow_publishing.wait(10)
        return original_publish(self, *args, **kwargs)

    monkeypatch.setattr(ReadOnlyWorksheet, "iter_rows", observe_rows)
    monkeypatch.setattr(Case, "import_excel", observe_index)
    monkeypatch.setattr(Library, "_publish_import", observe_publish)
    library = Library(tmp_path / "cases")
    job = None
    try:
        identifier = library.create_case("Worksheet progress", "", "windows")["id"]
        job = library.start_import_job(identifier, source)["job"]
        assert reading.wait(10)
        progress = library.import_job(job)["progress"]
        assert progress is not None
        assert progress["phase"] == "reading"
        assert progress["rows"] == 256
        if has_dimensions:
            assert progress["total"] == 600
            assert progress["estimated"] and "estimated" in progress["unit"]
            assert 0 < progress["percent"] < 100
        else:
            assert progress["total"] is None and progress["percent"] is None
        allow_reading.set()

        assert indexing.wait(10)
        progress = library.import_job(job)["progress"]
        assert progress["phase"] == "indexing"
        assert progress["rows"] == 600 and progress["percent"] < 100
        allow_indexing.set()

        assert publishing.wait(10)
        progress = library.import_job(job)["progress"]
        assert progress["phase"] == "publishing"
        assert progress["rows"] == 600 and progress["percent"] < 100
        assert library.case(identifier)["analyses"] == []
        allow_publishing.set()

        result = finished(library, job)
        assert result["status"] == "complete"
        assert result["progress"]["phase"] == "done" and result["progress"]["percent"] == 100
        assert result["progress"]["rows"] == result["result"]["rows"] == 600
    finally:
        for gate in (allow_reading, allow_indexing, allow_publishing):
            gate.set()
        if job:
            finished(library, job)
        library.close()


def test_excel_stop_before_publication_leaves_no_analysis(tmp_path, monkeypatch):
    source = tmp_path / "sample.xlsx"
    book = Workbook()
    book.active.append(["Host", "Action"])
    book.active.append(["LAB", "Logon"])
    book.save(source)
    book.close()
    entered, proceed = Event(), Event()
    original = Case.import_excel

    def wait_after_read(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        entered.set()
        assert proceed.wait(10)
        return result

    monkeypatch.setattr(Case, "import_excel", wait_after_read)
    library = Library(tmp_path / "cases")
    try:
        identifier = library.create_case("Workbooks", "", "windows")["id"]
        job = library.start_import_job(identifier, source)["job"]
        try:
            assert entered.wait(10)
            assert library.cancel_import_job(job)["cancelled"]
        finally:
            proceed.set()
        stopped = finished(library, job)
        assert stopped["status"] == "cancelled"
        assert stopped["progress"]["phase"] == "indexing"
        assert stopped["progress"]["percent"] < 100
        assert library.case(identifier)["analyses"] == []
        assert list((library.library.folder(identifier) / "collections").glob("table-*")) == []
    finally:
        library.close()


def test_legacy_excel_worker_reports_an_exact_sheet_total(tmp_path, monkeypatch):
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/legacy-workbook.json").read_text())
    source = tmp_path / "sample.xls"
    source.write_bytes(base64.b64decode(fixture["base64"]))
    reading, proceed = Event(), Event()
    original = Sheet.row_slice

    def observe_row(self, row, *args, **kwargs):
        if row == 1:
            reading.set()
            assert proceed.wait(10)
        return original(self, row, *args, **kwargs)

    monkeypatch.setattr(Sheet, "row_slice", observe_row)
    library = Library(tmp_path / "cases")
    job = None
    try:
        identifier = library.create_case("Legacy worksheet progress", "", "windows")["id"]
        job = library.start_import_job(identifier, source, sheet="Preuves")["job"]
        assert reading.wait(10)
        progress = library.import_job(job)["progress"]
        assert progress["phase"] == "reading" and progress["total"] == 2
        assert not progress["estimated"] and progress["percent"] < 100
        proceed.set()
        result = finished(library, job)
        assert result["progress"]["rows"] == result["result"]["rows"] == 2
        assert result["progress"]["percent"] == 100
    finally:
        proceed.set()
        if job:
            finished(library, job)
        library.close()


CHECKPOINT = """
from pathlib import Path
from sys import argv
from threading import Event

from fireblade.core.collection import Collection
from fireblade.web.service import Library

original = Collection._merge
def hold(self, entry, documents):
    original(self, entry, documents)
    if documents:
        self.save()
        Path(argv[5]).write_text(self.output.name)
        Event().wait()

Collection._merge = hold
library = Library(argv[1])
library.start_import_job(argv[2], argv[3], organization=argv[4], delimiter=";")
Event().wait()
"""


@pytest.mark.parametrize("layout", ["files", "combined"])
def test_restart_resumes_a_durable_collection_without_duplicate_rows(tmp_path, layout):
    source = tmp_path / "evidence"
    source.mkdir()
    for number in range(5):
        (source / f"{number}.csv").write_text(f"Host;Action\nLAB{number};Logon\n", encoding="utf-8")
    root = tmp_path / "cases"
    library = Library(root)
    identifier = library.create_case("Interrupted", "", "windows")["id"]
    library.close()

    marker = tmp_path / "saved.txt"
    with subprocess.Popen(
        [sys.executable, "-c", CHECKPOINT, str(root), identifier, str(source), layout, str(marker)]
    ) as process:
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not marker.is_file() and process.poll() is None:
                time.sleep(0.02)
            assert marker.is_file()
        finally:
            process.kill()
            process.wait(timeout=10)

    library = Library(root)
    try:
        (collection,) = library.imports(identifier)["collections"]
        assert collection["resumable"] and collection["counts"] == {"complete": 1, "pending": 4}
        name = collection["name"]
        folder = library.library.folder(identifier) / "collections" / name
        before = json.loads((folder / "collection.json").read_text(encoding="utf-8"))
        existing = Path(before["documents"][0]["path"])
        outcome = finished(library, library.resume_import_job(identifier, name)["job"])
        assert outcome["status"] == "complete", outcome
        assert not library.imports(identifier)["collections"][0]["resumable"]
        with pytest.raises(ServiceError, match="cannot be resumed"):
            library.resume_import_job(identifier, name)
        after = json.loads((folder / "collection.json").read_text(encoding="utf-8"))
        assert existing in {
            Path(doc["path"]) for doc in after.get("raw_documents", after["documents"])
        }
        reference = library.create_case("Continuous", "", "windows")["id"]
        library.import_source(reference, source, organization=layout, delimiter=";")

        def hosts(case_id):
            analyses = library.case(case_id)["analyses"]
            rows = []
            for item in analyses:
                page = library.rows(case_id, item["index"], groups=[], limit=20)
                column = page["columns"].index("Host")
                rows.extend(row[column] for row in page["rows"])
            return sorted(rows)

        assert hosts(identifier) == hosts(reference) == [f"LAB{number}" for number in range(5)]
    finally:
        library.close()


def test_resuming_an_import_from_the_imports_tab(tmp_path):
    import httpx
    from _browser import browser_page, serving

    from fireblade.core.collection import Collection, ToolPack
    from fireblade.core.errors import cancellation_scope
    from fireblade.core.settings import Settings

    root = tmp_path / "cases"
    library = Library(root)
    identifier = library.create_case("Recovery workspace", "", "windows")["id"]
    folder = library.library.folder(identifier)
    library.close()
    source = tmp_path / "Pending evidence"
    source.mkdir()
    for number in range(2):
        (source / f"{number}.csv").write_text(f"Host,Action\nLAB{number},Logon\n", encoding="utf-8")
    cancel = Event()
    job = "import-" + "a" * 32
    collection = Collection(
        source,
        folder / "collections" / job,
        ToolPack(tmp_path / "tools"),
        settings=Settings(threads=1),
    )
    collection.report["host_import"] = {}
    collection.ready = lambda _docs: cancel.set()
    with cancellation_scope(cancel):
        assert collection.parse()["status"] == "cancelled"

    with serving(root) as base, browser_page(base, "Recovery workspace", wait_rows=False) as page:
        page.click("#tab-imports")
        button = page.get_by_role("button", name="Resume import · Pending evidence (1 pending)")
        button.click()
        page.wait_for_function("state.openCase.analyses.length === 2")
        # The completed operation must release the real job/progress controls;
        # the old singleton importJobState was replaced by independent jobs.
        page.locator("#background-jobs").wait_for(state="hidden")
        page.locator("#import-progress-modal").wait_for(state="hidden")
        button.wait_for(state="hidden")
        payload = httpx.get(f"{base}/api/cases/{identifier}/imports").raise_for_status().json()
        assert payload["collections"][0]["counts"] == {"complete": 2}
