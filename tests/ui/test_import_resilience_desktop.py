"""Ordinary worker transitions observed through the live Qt workspace."""

import threading
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialogButtonBox, QFileDialog

from fireblade.core.collection import Collection
from fireblade.core.models import View
from fireblade.ui.collection import CollectionOrganizationDialog
from fireblade.ui.dialogs import ImportDialog
from fireblade.ui.folder_picker import SourcesDialog
from tests.ui import test_import_audit_desktop as audit
from tests.ui.test_start_workflow import idle, until

workspace = audit.workspace


def test_new_background_collection_selects_its_own_receipt_during_read_and_after_error(
    qt_application, workspace, tmp_path, monkeypatch
):
    window, errors, _ = workspace
    first, second = [tmp_path / name / "readings.csv" for name in ("North", "South")]
    for path, code in [(first, "0001"), (second, "0002")]:
        path.parent.mkdir()
        path.write_text(f"Ref\n{code}\n")
    before = {path: audit.digest(path) for path in (first, second)}
    folders = iter([first.parent, second.parent, second.parent])
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(next(folders)))

    def choose(dialog):
        dialog.add_folder.click()
        audit.button(dialog)

    def layout(dialog):
        dialog.progressive.click()
        audit.button(dialog)

    audit.modal(monkeypatch, SourcesDialog, choose)
    audit.modal(monkeypatch, CollectionOrganizationDialog, layout)
    window.parse_collection()
    audit.wait_documents(qt_application, window, 1)
    original = window.collection
    audit.check_current(window, ["Ref"], [("0001",)])
    assert original.report["files"][0]["sha256"] == before[first]

    reached, release = threading.Event(), threading.Event()
    emitted = []
    monkeypatch.setattr(window, "report_collection_failure", emitted.append)

    def temporarily_unavailable(self, pending):
        reached.set()
        if not release.wait(25):
            raise TimeoutError("test did not release import")
        raise OSError("Temporary storage interruption")

    with monkeypatch.context() as patch:
        patch.setattr(Collection, "_run_entries", temporarily_unavailable)
        try:
            window.parse_collection()
            until(qt_application, reached.is_set)
            working = window.collection
            assert working is not original
            assert window.disk_stop.isEnabled()
            assert window.case_collections_combo.currentData() == str(working.output)
            saved = window.investigation_library.read(window.active_investigation["id"])
            assert saved["active_collection"] == str(working.output)
            window.refresh_collection_report_live()
            assert window.collection_report.report["status"] == "running"
            assert window.collection_report.report["files"][0]["path"] == str(second)
            assert not window.close_investigation()

            # An unrelated live grid read also blocks switching reports. Qt
            # has already moved the combo by the time it emits activated.
            query_started, query_release = threading.Event(), threading.Event()

            def read_grid():
                query_started.set()
                if not query_release.wait(15):
                    raise TimeoutError("test did not release grid")
                return window.case.count(View())

            counts = []
            window.run(read_grid, counts.append)
            try:
                until(qt_application, query_started.is_set)
                window.workbench.setCurrentIndex(1)
                QTest.keyClick(window.case_collections_combo, Qt.Key_Up)
                assert window.collection is working
                assert window.case_collections_combo.currentData() == str(working.output)
            finally:
                query_release.set()
                until(qt_application, lambda: idle(window))
            assert counts == [1]
        finally:
            release.set()
            until(qt_application, lambda: window.disk_job is None and idle(window))
    assert emitted == ["Temporary storage interruption"]
    assert working.report["status"] == "error"
    assert window.collection_report.report["status"] == "error"
    assert not window.disk_stop.isEnabled() and not window.report_timer.isActive()
    audit.check_current(window, ["Ref"], [("0001",)])

    window.parse_collection()
    audit.wait_documents(qt_application, window, 2)
    assert not errors
    assert window.collection is not working
    assert window.collection.report["files"][0]["sha256"] == before[second]
    window.switch_document(1)
    until(qt_application, lambda: idle(window))
    audit.check_current(window, ["Ref"], [("0002",)])
    assert {path: audit.digest(path) for path in before} == before


def test_retry_after_bad_decoding_reuses_the_requested_analysis_destination(
    qt_application, workspace, tmp_path, monkeypatch
):
    window, errors, _ = workspace
    source = tmp_path / "reading.csv"
    source.write_bytes(b"City,Code\nGen\xe8ve,0009\n")
    before = audit.digest(source)
    targets = []

    def choose(dialog):
        targets.append(Path(dialog.target.text()))
        encoding = "utf-8" if len(targets) == 1 else "cp1252"
        dialog.encoding.setCurrentIndex(dialog.encoding.findData(encoding))
        audit.button(dialog, QDialogButtonBox.Open)

    audit.modal(monkeypatch, ImportDialog, choose)
    window.open_path(source)
    until(qt_application, lambda: idle(window) and len(errors) == 1)
    assert "utf-8" in str(errors[0]).lower()
    assert not window.documents and window.case is None
    assert not targets[0].exists(), "a failed read must release its unused destination"
    window.open_path(source)
    audit.wait_documents(qt_application, window, 1)
    assert targets[0] == targets[1] == window.case.path
    audit.check_current(window, ["City", "Code"], [("Genève", "0009")])
    assert window.case.info["sha256"] == audit.digest(source) == before


def test_profile_error_after_database_commit_keeps_a_reopenable_analysis(
    qt_application, workspace, tmp_path, monkeypatch
):
    from fireblade.core import profiles

    window, errors, _ = workspace
    source = tmp_path / "coast.csv"
    source.write_text("Station,Code\nCoast,0092\n")
    before = audit.digest(source)
    targets = []

    def choose(dialog):
        targets.append(Path(dialog.target.text()))
        audit.button(dialog, QDialogButtonBox.Open)

    def profile_unavailable(*_):
        raise OSError("Temporary profile read failure")

    audit.modal(monkeypatch, ImportDialog, choose)
    with monkeypatch.context() as patch:
        patch.setattr(profiles, "prepare_case_profile", profile_unavailable)
        window.open_path(source)
        until(qt_application, lambda: idle(window) and bool(errors))
    assert errors == ["Temporary profile read failure"]
    [target] = targets
    assert target.is_file()
    window.open_path(target)
    audit.wait_documents(qt_application, window, 1)
    audit.check_current(window, ["Station", "Code"], [("Coast", "0092")])
    assert window.case.info["sha256"] == audit.digest(source) == before


def test_stopping_direct_import_at_validation_releases_its_name_for_retry(
    qt_application, workspace, tmp_path, monkeypatch
):
    from fireblade.core.engine import Case

    window, errors, _ = workspace
    source = tmp_path / "wind.csv"
    source.write_text("Station,Code\nWest,0004\nEast,0010\n")
    before = audit.digest(source)
    targets = []

    def choose(dialog):
        targets.append(Path(dialog.target.text()))
        audit.button(dialog, QDialogButtonBox.Open)

    audit.modal(monkeypatch, ImportDialog, choose)
    validating, release = threading.Event(), threading.Event()
    real_import = Case.import_csv

    def gated(case, path, delimiter, encoding, progress):
        def checkpoint(message):
            progress(message)
            if message == "Validation de l’analyse…":
                validating.set()
                if not release.wait(15):
                    raise TimeoutError("test did not release validation")

        return real_import(case, path, delimiter, encoding, checkpoint)

    with monkeypatch.context() as patch:
        patch.setattr(Case, "import_csv", gated)
        try:
            window.open_path(source)
            until(qt_application, validating.is_set)
            window.cancel_action.trigger()
        finally:
            release.set()
        until(qt_application, lambda: idle(window) and window.case is None)
    assert not errors and not window.documents and not targets[0].exists()
    window.open_path(source)
    audit.wait_documents(qt_application, window, 1)
    assert targets == [window.case.path, window.case.path]
    audit.check_current(window, ["Station", "Code"], [("West", "0004"), ("East", "0010")])
    assert window.case.info["sha256"] == audit.digest(source) == before


def test_storage_error_returning_from_commit_preserves_the_written_analysis(
    qt_application, workspace, tmp_path, monkeypatch
):
    from fireblade.core.engine import Case

    window, errors, _ = workspace
    source = tmp_path / "rain.csv"
    source.write_text("Station,Code\nCity,0043\n")
    before = audit.digest(source)
    targets = []

    def choose(dialog):
        targets.append(Path(dialog.target.text()))
        audit.button(dialog, QDialogButtonBox.Open)

    class LostCommitResponse:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, query, *args):
            result = self.connection.execute(query, *args)
            if query == "COMMIT":
                raise OSError("Storage interrupted after commit")
            return result

    real_import = Case.import_csv

    def import_with_storage_interruption(case, *args):
        connection = case.db
        case.db = LostCommitResponse(connection)
        try:
            return real_import(case, *args)
        finally:
            case.db = connection

    audit.modal(monkeypatch, ImportDialog, choose)
    with monkeypatch.context() as patch:
        patch.setattr(Case, "import_csv", import_with_storage_interruption)
        window.open_path(source)
        until(qt_application, lambda: idle(window) and bool(errors))
    assert errors == ["Storage interrupted after commit"]
    [target] = targets
    assert target.is_file(), "the database committed before the caller received the I/O error"
    window.open_path(target)
    audit.wait_documents(qt_application, window, 1)
    audit.check_current(window, ["Station", "Code"], [("City", "0043")])
    assert window.case.info["sha256"] == audit.digest(source) == before
