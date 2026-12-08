"""End-to-end offscreen Qt import qualification using ordinary synthetic evidence."""

import base64
import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook
from PySide6.QtCore import QMimeData, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QCheckBox, QDialogButtonBox, QFileDialog

from fireblade.core.models import View
from fireblade.ui.app import Window
from fireblade.ui.collection import CollectionOrganizationDialog
from fireblade.ui.dialogs import ImportDialog
from fireblade.ui.folder_picker import SourcesDialog
from fireblade.ui.start_workflow import DiskSourceDialog
from tests.ui.test_start_workflow import idle, until


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def modal(monkeypatch, cls, gesture):
    """Keep the real modal dialog/event loop; automate only the user's gestures."""
    original = cls.exec

    def run(dialog):
        QTimer.singleShot(0, lambda: gesture(dialog))
        return original(dialog)

    monkeypatch.setattr(cls, "exec", run)


def button(dialog, action=QDialogButtonBox.Ok):
    dialog.findChild(QDialogButtonBox).button(action).click()


@pytest.fixture
def workspace(qt_application, tmp_path):
    window = Window(investigation_root=tmp_path / "cases")
    errors = []
    window.error = errors.append
    case = window.create_investigation("Synthetic import qualification")
    window.resize(1280, 840)
    window.show()
    try:
        yield window, errors, case
    finally:
        if window.disk_job is not None:
            window.cancel_disk()
        until(
            qt_application,
            lambda: not window.disk_job
            and not window.disk_pool.activeThreadCount()
            and idle(window),
        )
        window.close()


def wait_documents(app, window, count):
    until(
        app,
        lambda: idle(window)
        and not window.disk_job
        and not window.disk_pool.activeThreadCount()
        and not window.open_queue
        and window.case is not None
        and len(window.documents) == count,
    )


def check_current(window, columns, expected):
    """Check both the actual model data and the unfiltered dataset independently."""
    assert window.case.headers == columns
    assert window.case.count(View()) == len(expected)
    assert [tuple(row[1:]) for row in window.case.page(View())] == expected
    assert window.model.rowCount() == len(expected)
    assert [
        tuple(
            window.model.data(window.model.index(row, col + 1), Qt.DisplayRole)
            for col in range(len(columns))
        )
        for row in range(len(expected))
    ] == [tuple("∅" if value is None else value for value in row) for row in expected]


def test_multiple_files_from_chooser_keep_each_decoding_and_provenance(
    qt_application, workspace, tmp_path, monkeypatch
):
    window, errors, data = workspace
    first = tmp_path / "été.csv"
    second = tmp_path / "winter.tsv"
    first.write_bytes("Name;Ref\nRené;0007\nMálaga;0042\n".encode("cp1252"))
    second.write_bytes("Name\tRef\n東京\t0090\n".encode("utf-16"))
    expectations = {
        digest(first): [("René", "0007"), ("Málaga", "0042")],
        digest(second): [("東京", "0090")],
    }
    seen = []

    def choose(dialog):
        source = dialog.target.text()
        separator, encoding = ("\t", "utf-16") if "winter" in source else (";", "cp1252")
        dialog.findChild(QCheckBox).click()
        dialog.separator.setCurrentIndex(dialog.separator.findData(separator))
        dialog.encoding.setCurrentIndex(dialog.encoding.findData(encoding))
        seen.append((dialog.separator.currentData(), dialog.encoding.currentData()))
        button(dialog, QDialogButtonBox.Open)

    modal(monkeypatch, ImportDialog, choose)
    monkeypatch.setattr(
        QFileDialog, "getOpenFileNames", lambda *_a, **_kw: ([str(first), str(second)], "")
    )
    window.import_csv()
    wait_documents(qt_application, window, 2)
    assert not errors
    assert seen == [(";", "cp1252"), ("\t", "utf-16")]
    for index in range(2):
        window.switch_document(index)
        until(qt_application, lambda: idle(window))
        info = window.case.info
        check_current(window, ["Name", "Ref"], expectations[info["sha256"]])
        assert digest(Path(info["path"])) == info["sha256"]
    assert window.close_investigation()
    assert window.open_investigation(data["id"])
    wait_documents(qt_application, window, 2)
    assert {doc.source_info["sha256"] for doc in window.documents} == set(expectations)


def workbook(path):
    book = Workbook()
    book.active.title = "Overview"
    book.active.append(["Asset", "Ref"])
    book.active.append(["Cover", "111"])
    sheet = book.create_sheet("Détails")
    sheet.append(["Asset", "Ref"])
    sheet.append(["Desk", "0005"])
    sheet.append(["Chair", "0097"])
    book.save(path)
    book.close()


def macro_enabled_workbook(path):
    # A valid macro-enabled OOXML content type, without macros or executable code.
    normal = path.with_suffix(".xlsx")
    workbook(normal)
    with (
        zipfile.ZipFile(normal) as source,
        zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for member in source.infolist():
            body = source.read(member)
            if member.filename == "[Content_Types].xml":
                body = body.replace(
                    b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
                    b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
                )
            target.writestr(member.filename, body)


@pytest.mark.parametrize("extension", [".xlsx", ".xlsm"])
def test_workbook_sheet_selected_in_file_dialog_keeps_exact_rows(
    qt_application, workspace, tmp_path, monkeypatch, extension
):
    window, errors, _ = workspace
    source = tmp_path / ("equipment" + extension)
    (macro_enabled_workbook if extension == ".xlsm" else workbook)(source)
    before = digest(source)
    chosen = []

    def choose(dialog):
        if dialog.sheet is None:
            # Let the dialog cancel normally; the assertion below catches the
            # absent selector rather than raising in Qt's event loop.
            button(dialog, QDialogButtonBox.Cancel)
            return
        chosen.extend(dialog.sheet.itemText(i) for i in range(dialog.sheet.count()))
        dialog.sheet.setCurrentIndex(dialog.sheet.findData("Détails"))
        button(dialog, QDialogButtonBox.Open)

    modal(monkeypatch, ImportDialog, choose)
    window.open_path(source)
    assert chosen == ["Overview", "Détails"], "valid workbooks must offer all sheets"
    wait_documents(qt_application, window, 1)
    assert not errors
    check_current(window, ["Asset", "Ref"], [("Desk", "0005"), ("Chair", "0097")])
    assert window.case.info["sha256"] == before == digest(source)


def test_existing_legacy_biff_workbook_reads_selected_nondefault_sheet(
    qt_application, workspace, tmp_path, monkeypatch
):
    window, errors, _ = workspace
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/legacy-workbook.json").read_text())
    source = tmp_path / "legacy.xls"
    source.write_bytes(base64.b64decode(fixture["base64"]))
    # The checked-in fixture was generated with xlwt; the second sheet contains
    # a blank, a number, booleans and identifiers stored as strings.
    target = "Preuves"
    expected_headers = ["ID", "When", "Flag", "Text"]
    expected_rows = [
        ("0001", None, "TRUE", "évidence"),
        ("9007199254740993", "45321", "FALSE", "=literal"),
    ]

    def choose(dialog):
        dialog.sheet.setCurrentIndex(dialog.sheet.findData(target))
        button(dialog, QDialogButtonBox.Open)

    modal(monkeypatch, ImportDialog, choose)
    window.open_path(source)
    wait_documents(qt_application, window, 1)
    check_current(window, expected_headers, expected_rows)
    assert window.case.info["sha256"] == digest(source)
    assert not errors


def test_multiple_ordinary_file_drop_imports_each_into_its_own_grid(
    qt_application, workspace, tmp_path, monkeypatch
):
    window, errors, _ = workspace
    first = tmp_path / "floor.csv"
    second = tmp_path / "door.csv"
    first.write_text("Label,Ref\nFloor,010\n")
    second.write_text("Label,Ref\nDoor,020\nDoor,021\n")
    expected = {
        digest(first): [("Floor", "010")],
        digest(second): [("Door", "020"), ("Door", "021")],
    }
    modal(monkeypatch, ImportDialog, lambda dialog: button(dialog, QDialogButtonBox.Open))
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in (first, second)])
    drag = QDragEnterEvent(QPointF(20, 20), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(window, drag)
    assert drag.isAccepted()
    drop = QDropEvent(QPointF(20, 20), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(window, drop)
    assert drop.isAccepted()
    wait_documents(qt_application, window, 2)
    for i in range(2):
        window.switch_document(i)
        until(qt_application, lambda: idle(window))
        check_current(window, ["Label", "Ref"], expected[window.case.info["sha256"]])
    assert not errors


@pytest.mark.parametrize("layout", ["files", "artifacts", "combined"])
def test_sources_dialog_accepts_mixed_files_and_folders_and_keeps_all_records(
    qt_application, workspace, tmp_path, monkeypatch, layout
):
    window, errors, _ = workspace
    folder = tmp_path / "source"
    folder.mkdir()
    nested = folder / "sub"
    nested.mkdir()
    first = nested / "alpha.csv"
    first.write_text("Label,Ref\nAlpha,010\nAlpha,011\n")
    second = tmp_path / "bravo.csv"
    second.write_text("Label,Ref\nBravo,020\n")
    third = tmp_path / "charlie.csv"
    third.write_text("Label,Ref\nCharlie,030\n")
    originals = {str(p): digest(p) for p in [first, second, third]}
    # The two OS chooser calls are the only mocked boundaries. The real
    # SourcesDialog and organization dialog receive actual button clicks.
    monkeypatch.setattr(
        QFileDialog, "getOpenFileNames", lambda *_a, **_kw: ([str(second), str(third)], "")
    )
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_a, **_kw: str(folder))

    def sources(dialog):
        dialog.add_folder.click()
        dialog.add_files.click()
        dialog.add_files.click()  # duplicate source selections must not create extra rows
        button(dialog)

    def organization(dialog):
        {"files": dialog.progressive, "artifacts": dialog.artifacts, "combined": dialog.combined}[
            layout
        ].click()
        button(dialog)

    modal(monkeypatch, SourcesDialog, sources)
    modal(monkeypatch, CollectionOrganizationDialog, organization)
    window.parse_collection()
    wait_documents(qt_application, window, 3 if layout == "files" else 1)
    assert not errors
    report = window.collection.report
    assert report["sources"] == [str(folder), str(second), str(third)]
    assert report["organization"] == layout
    assert len(report["files"]) == 3
    assert {f["path"]: f["sha256"] for f in report["files"]} == originals
    assert all(f["status"] == "complete" for f in report["files"])
    values = []
    for i in range(len(window.documents)):
        window.switch_document(i)
        until(qt_application, lambda: idle(window))
        headers = window.case.headers
        label = headers.index("Label") + 1
        ref = headers.index("Ref") + 1
        values.extend((row[label], row[ref]) for row in window.case.page(View()))
    assert sorted(values) == [
        ("Alpha", "010"),
        ("Alpha", "011"),
        ("Bravo", "020"),
        ("Charlie", "030"),
    ]
    assert all(digest(Path(path)) == hash_ for path, hash_ in originals.items())
    window.workbench.setCurrentIndex(1)
    panel = window.collection_report
    assert panel.proxy.rowCount() == 3
    panel.search.setText("alpha.csv")
    assert panel.proxy.rowCount() == 1
    panel.table.selectRow(0)
    panel.preview.click()
    assert "Alpha,010" in panel.details.toPlainText()
    assert "Alpha,011" in panel.details.toPlainText()


def test_automatic_query_and_parsing_threads_keep_completed_import_open(
    qt_application, tmp_path, monkeypatch
):
    from fireblade.core.settings import Settings

    source = tmp_path / "ordinary.csv"
    source.write_text("Item,Ref\nDesk,0001\n")
    modal(monkeypatch, ImportDialog, lambda dialog: button(dialog, QDialogButtonBox.Open))
    window = Window(
        settings=Settings(threads=0, memory_mb=256),
        investigation_root=tmp_path / "cases",
    )
    errors = []
    window.error = errors.append
    window.create_investigation("Automatic worker settings")
    try:
        window.preferences.parsing_threads = 0
        window.preferences.query_threads = 0
        window.apply_preferences()
        assert window.settings.threads == 0
        window.open_path(source)
        until(qt_application, lambda: idle(window) and (window.case is not None or errors))
        assert not errors, errors
        wait_documents(qt_application, window, 1)
        check_current(window, ["Item", "Ref"], [("Desk", "0001")])
        assert window.case.info["sha256"] == digest(source)
    finally:
        window.close()


@pytest.mark.parametrize("kind", ["mounted", "image"])
def test_disk_source_chooser_leaves_readonly_original_and_presents_import_report(
    qt_application, workspace, tmp_path, monkeypatch, kind
):
    from PySide6.QtWidgets import QPushButton

    from tests.core.test_disk import LOG, fat_image

    window, errors, data = workspace
    if kind == "mounted":
        source = tmp_path / "mounted"
        auth = source / "var" / "log" / "auth.log"
        auth.parent.mkdir(parents=True)
        auth.write_bytes(LOG)
        original = digest(auth)
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_a, **_kw: str(source))
    else:
        source = fat_image(tmp_path / "synthetic.raw")
        original = digest(source)
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_kw: (str(source), ""))

    def choose(dialog):
        dialog.kind.setCurrentIndex(dialog.kind.findData(kind))
        browse = next(b for b in dialog.findChildren(QPushButton) if "Parcourir" in b.text())
        browse.click()
        button(dialog)

    modal(monkeypatch, DiskSourceDialog, choose)
    window.choose_disk()
    wait_documents(qt_application, window, 1)
    assert not errors
    assert digest(auth if kind == "mounted" else source) == original
    assert window.case.count(View()) == 1
    raw = window.case.headers.index("Texte brut")
    assert window.case.page(View())[0][raw + 1] == LOG.decode().strip()
    report = window.disk_collection.report
    (artifact,) = report["disk"]["artifacts"]
    assert report["status"] == "complete"
    assert artifact["sha256"] == hashlib.sha256(LOG).hexdigest()
    assert artifact["partition"] == ("volume" if kind == "mounted" else "partition-1")
    # With no prior collection, the case's visibly selected disk import must
    # also be the report that Imports displays immediately after completion.
    assert window.case_collections_combo.count() == 1
    assert window.case_collections_combo.currentData() == str(window.disk_collection.output)
    window.workbench.setCurrentIndex(1)
    assert window.collection_report.proxy.rowCount() == 1
    assert window.collection_report.report["disk"]["extracted"] == 1
    assert window.close_investigation() and window.open_investigation(data["id"])
    wait_documents(qt_application, window, 1)
    assert window.collection_report.proxy.rowCount() == 1


def test_collection_retry_reader_dialog_reads_real_unrecognized_text(
    qt_application, workspace, tmp_path, monkeypatch
):
    from fireblade.ui.collection_report import ReaderDialog

    window, errors, _ = workspace
    folder = tmp_path / "capture"
    folder.mkdir()
    (folder / "ordinary.csv").write_text("Ref\n0001\n")
    # Text chosen in a general collection is deliberately not auto-interpreted
    # by legacy Desktop, but the manual reader must retain each source line.
    source = folder / "notes.txt"
    source.write_text("Inventory office desk\nInventory office chair\n", encoding="utf-8")
    before = digest(source)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(folder))

    def choose(dialog):
        dialog.add_folder.click()
        button(dialog)

    def organization(dialog):
        dialog.progressive.click()
        button(dialog)

    modal(monkeypatch, SourcesDialog, choose)
    modal(monkeypatch, CollectionOrganizationDialog, organization)
    window.parse_collection()
    wait_documents(qt_application, window, 1)
    entry = next(e for e in window.collection.report["files"] if e["path"] == str(source))
    assert entry["status"] == "unsupported"
    window.workbench.setCurrentIndex(1)
    panel = window.collection_report
    panel.search.setText(source.name)
    panel.table.selectRow(0)
    modal(monkeypatch, ReaderDialog, lambda dialog: button(dialog))
    panel.analyse_button.click()
    wait_documents(qt_application, window, 2)
    assert not errors
    check = window.case.headers.index("Texte") + 1
    assert [row[check] for row in window.case.page(View())] == [
        "Inventory office desk",
        "Inventory office chair",
    ]
    assert entry["status"] == "complete" and entry["sha256"] == before
    assert digest(source) == before


def test_stop_folder_import_then_resume_same_receipt_without_record_loss(
    qt_application, workspace, tmp_path, monkeypatch
):
    import threading

    from PySide6.QtWidgets import QMessageBox

    from fireblade.core.collection import Collection

    window, errors, _ = workspace
    folder = tmp_path / "capture"
    folder.mkdir()
    first = folder / "first.csv"
    second = folder / "second.csv"
    first.write_text("Ref\n0001\n")
    second.write_text("Ref\n0002\n0003\n")
    before = {str(p): digest(p) for p in (first, second)}
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(folder))

    def choose(dialog):
        dialog.add_folder.click()
        button(dialog)

    def organization(dialog):
        dialog.progressive.click()
        button(dialog)

    modal(monkeypatch, SourcesDialog, choose)
    modal(monkeypatch, CollectionOrganizationDialog, organization)
    reached, release = threading.Event(), threading.Event()
    publish = Collection.publish_results

    def pause(collection, start, entry):
        publish(collection, start, entry)
        reached.set()
        release.wait(15)

    # Stop at an actual completed-source checkpoint. Nothing about the reader,
    # persistence, cancellation or recovery path is mocked.
    monkeypatch.setattr(Collection, "publish_results", pause)
    window.preferences.parsing_threads = 1
    try:
        window.parse_collection()
        until(qt_application, lambda: reached.is_set() and window.case is not None and idle(window))
        assert window.disk_stop.isEnabled()
        window.disk_stop.click()
        release.set()
        wait_documents(qt_application, window, 1)
    finally:
        release.set()
    output = window.collection.output
    assert window.collection.report["status"] == "cancelled"
    assert len(window.investigation_collections) == 1
    assert not errors

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(output))

    def approve():
        confirmation = QApplication.activeModalWidget()
        if isinstance(confirmation, QMessageBox):
            confirmation.button(QMessageBox.Yes).click()

    QTimer.singleShot(0, approve)
    window.reopen_collection()
    wait_documents(qt_application, window, 2)
    assert not errors
    assert window.collection.output == output
    assert window.collection.report["status"] == "complete"
    assert len(window.investigation_collections) == 1
    assert {f["path"]: f["sha256"] for f in window.collection.report["files"]} == before
    values = []
    for index in range(2):
        window.switch_document(index)
        until(qt_application, lambda: idle(window))
        values.extend(row[1] for row in window.case.page(View()))
    assert sorted(values) == ["0001", "0002", "0003"]
    assert {p: digest(Path(p)) for p in before} == before


def test_disk_image_picker_lists_supported_standalone_and_split_extensions(
    qt_application, workspace, tmp_path, monkeypatch
):
    from PySide6.QtWidgets import QPushButton

    from tests.core.test_disk import LOG, fat_image

    window, errors, _ = workspace
    image = fat_image(tmp_path / "oracle.raw")
    data = image.read_bytes()
    first = tmp_path / "capture.001"
    second = tmp_path / "capture.002"
    boundary = 720 * 1024
    first.write_bytes(data[:boundary])
    second.write_bytes(data[boundary:])
    before = {p: digest(p) for p in (first, second)}
    offered = []

    def pick(_dialog, _title, _directory, filters):
        offered.extend(filters.split(";;")[0].partition("(")[2].rstrip(")").split())
        return str(first), filters.split(";;")[0]

    monkeypatch.setattr(QFileDialog, "getOpenFileName", pick)

    def choose(dialog):
        dialog.kind.setCurrentIndex(dialog.kind.findData("image"))
        browse = next(b for b in dialog.findChildren(QPushButton) if "Parcourir" in b.text())
        browse.click()
        button(dialog)

    modal(monkeypatch, DiskSourceDialog, choose)
    window.choose_disk()
    wait_documents(qt_application, window, 1)
    assert not errors
    assert set(offered) >= {
        "*.raw",
        "*.img",
        "*.dd",
        "*.e01",
        "*.000",
        "*.001",
        "*.vhd",
        "*.vhdx",
        "*.vdi",
        "*.qcow2",
        "*.vmdk",
    }
    assert window.case.count(View()) == 1
    raw = window.case.headers.index("Texte brut") + 1
    assert window.case.page(View())[0][raw] == LOG.decode().strip()
    assert {p: digest(p) for p in before} == before


def test_explicit_tle_plugin_chooser_imports_readonly_synthetic_rows(
    qt_application, workspace, tmp_path, monkeypatch
):
    import os
    import shutil

    from PySide6.QtWidgets import QInputDialog

    helper = os.environ.get("FIREBLADE_PLUGIN_HOST")
    fixture = os.environ.get("FIREBLADE_PLUGIN_FIXTURE")
    if not helper or not fixture or not Path(helper).is_file() or not Path(fixture).is_file():
        pytest.skip("Build the benign managed reader QA fixture and helper first")
    plugin = tmp_path / Path(fixture).name
    shutil.copyfile(fixture, plugin)
    source = tmp_path / "capture.csv"
    source.write_text("Label,Code,Comment\nRenée,0001\nAndré,0002,extra\n")
    before = {p: digest(p) for p in (source, plugin)}
    window, errors, _ = workspace
    dialogs = iter([str(plugin), str(source)])
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_kw: (next(dialogs), ""))
    offered = []

    def choose_reader(_parent, _title, _text, labels, *_):
        offered.extend(labels)
        choice = next(
            (label for label in labels if label.endswith("FixtureStringDictionaryReader")), ""
        )
        return choice, bool(choice)

    monkeypatch.setattr(QInputDialog, "getItem", choose_reader)
    modal(monkeypatch, ImportDialog, lambda dialog: button(dialog, QDialogButtonBox.Open))
    window.import_with_tle_plugin()
    wait_documents(qt_application, window, 1)
    assert not errors
    assert any(name.endswith("FixtureStringDictionaryReader") for name in offered)
    check_current(
        window,
        ["Label", "Code", "Comment"],
        [("Renée", "0001", None), ("André", "0002", "extra")],
    )
    assert window.case.info["sha256"] == before[source]
    assert window.case.info["plugin"]["sha256"] == before[plugin]
    assert {p: digest(p) for p in before} == before


def test_sqlite_retry_choice_reads_all_actual_tables_without_changing_source(
    qt_application, workspace, tmp_path, monkeypatch
):
    import sqlite3

    from fireblade.core.collection import ToolPack
    from fireblade.ui.collection_report import ReaderDialog

    window, errors, _ = workspace
    folder = tmp_path / "export"
    folder.mkdir()
    ordinary = folder / "marker.csv"
    ordinary.write_text("Marker\noriginal\n")
    database = folder / "catalog.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE equipment (Item TEXT, Ref TEXT)")
        connection.executemany(
            "INSERT INTO equipment VALUES (?, ?)", [("Desk", "0001"), ("Chair", "0002")]
        )
        connection.execute("CREATE TABLE notes (Ticket TEXT, Detail TEXT)")
        connection.execute("INSERT INTO notes VALUES (?, ?)", ("010", "Inspection complete"))
    before = digest(database)
    # The ordinary collection cannot run an absent mapped tool; the explicit
    # SQLite reader itself remains available from the shared read-only core.
    monkeypatch.setattr(window, "toolpack", lambda: ToolPack(tmp_path / "no-external-readers"))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(folder))

    def choose_sources(dialog):
        dialog.add_folder.click()
        button(dialog)

    def organization(dialog):
        dialog.progressive.click()
        button(dialog)

    modal(monkeypatch, SourcesDialog, choose_sources)
    modal(monkeypatch, CollectionOrganizationDialog, organization)
    window.parse_collection()
    wait_documents(qt_application, window, 1)
    window.workbench.setCurrentIndex(1)
    panel = window.collection_report
    panel.search.setText(database.name)
    panel.table.selectRow(0)
    offered = []

    def choose_reader(dialog):
        raw = next((c for c in dialog._choices if c.property("reader") == "sqlite"), None)
        offered.append(raw is not None and raw.isEnabled())
        if offered[-1]:
            raw.click()
            button(dialog)
        else:
            button(dialog, QDialogButtonBox.Cancel)

    modal(monkeypatch, ReaderDialog, choose_reader)
    panel.analyse_button.click()
    assert offered == [True], "a real SQLite source must offer its raw reader"
    wait_documents(qt_application, window, 3)
    assert not errors
    expected = {
        ("Item", "Ref"): ("equipment", [("Desk", "0001"), ("Chair", "0002")]),
        ("Ticket", "Detail"): ("notes", [("010", "Inspection complete")]),
    }
    for index in range(3):
        window.switch_document(index)
        until(qt_application, lambda: idle(window))
        columns = tuple(window.case.headers)
        if columns == ("Marker",):
            check_current(window, ["Marker"], [("original",)])
            continue
        table, values = expected.pop(columns[:2])
        assert columns[2:] == ("Fireblade_ArtifactSource", "Fireblade_Parser")
        check_current(
            window,
            list(columns),
            [(*row, str(database), "SQLiteTables") for row in values],
        )
        assert window.case.info["sha256"] == before
        assert window.case.info["reader_table"] == table
        assert window.case.info["reader_table_count"] == 2
        assert table in window.case.info["label"]
    assert not expected
    assert digest(database) == before
    entry = next(
        item for item in window.collection.report["files"] if item["path"] == str(database)
    )
    assert entry["sha256"] == before and entry["status"] == "attention"
    assert entry["runs"][0]["status"] == "error", "retain the original unavailable-reader diagnosis"
    retry = entry["runs"][-1]
    assert retry["tool"] == "SQLiteTables" and retry["status"] == "complete"
    assert len(retry["outputs"]) == 2

    # Text sources and a mixed bulk selection must not advertise SQLite.
    for path, sources in ((ordinary, [ordinary]), (database, [database, ordinary])):
        dialog = ReaderDialog(str(path), sources=[str(item) for item in sources])
        try:
            raw = next(c for c in dialog._choices if c.property("reader") == "sqlite")
            assert not raw.isEnabled()
        finally:
            dialog.close()
