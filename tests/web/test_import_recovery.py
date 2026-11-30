"""Host import jobs can stop before publishing and recover after process death."""

import json
import subprocess
import sys
import time
from pathlib import Path
from threading import Event

import pytest
from openpyxl import Workbook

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
        assert finished(library, job)["status"] == "cancelled"
        assert library.case(identifier)["analyses"] == []
        assert list((library.library.folder(identifier) / "collections").glob("table-*")) == []
    finally:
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
        page.wait_for_function(
            "state.openCase.analyses.length === 2 && importJobState.job === null"
        )
        button.wait_for(state="hidden")
        payload = httpx.get(f"{base}/api/cases/{identifier}/imports").raise_for_status().json()
        assert payload["collections"][0]["counts"] == {"complete": 2}
