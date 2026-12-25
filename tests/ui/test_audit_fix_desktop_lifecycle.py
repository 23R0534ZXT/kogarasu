"""Benign operation-lifecycle tests: no destructive actions or parser execution."""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QMessageBox, QWidget
from test_audit_fix_desktop_state import load, new_analysis, wait_idle
from test_audit_fix_desktop_state import window as window_fixture

from fireblade.core.models import Filter, View
from fireblade.ui import case_destruction_dialog, destruction_dialog
from fireblade.ui.case_destruction_dialog import CaseDestructionDialog
from fireblade.validation.appearance import rendered_contrast
from fireblade.validation.gui_driver import GuiRun

window = window_fixture


def test_irreversible_operation_dialog_cannot_close_while_worker_is_pending(window):
    window.create_investigation("Test")
    dialog = CaseDestructionDialog(window)
    dialog.show()
    # This only simulates the lifetime of a pending worker, never its operation.
    dialog.job = object()
    try:
        dialog.reject()
        assert dialog.isVisible()
        assert not dialog.close()
    finally:
        dialog.job = None
        dialog.reject()


def test_evidence_destruction_holds_the_dialog_until_the_worker_finishes(window, monkeypatch):
    class InertJob(QObject):
        progressed = Signal(int, int, str)
        finished = Signal()

        def __init__(self, *args):
            super().__init__()
            self.error = "Inert worker finished"

        def start(self):
            pass

    case = window.create_investigation("Audit case")
    source = window.investigation_library.folder(case["id"]) / "synthetic.txt"
    source.write_text("synthetic evidence")
    errors = []
    monkeypatch.setattr(window, "error", errors.append)
    monkeypatch.setattr(destruction_dialog, "DestructionJob", InertJob)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    window.show()
    dialog = destruction_dialog.DestructionDialog(window)
    try:
        dialog.show()
        dialog.set_all(True)
        dialog.understood.setChecked(True)
        dialog.phrase.setText("DETRUIRE")
        dialog.operator.setText("Operator")
        dialog.reason.setPlainText("Synthetic test")
        dialog.go.click()
        assert isinstance(dialog.job, InertJob)
        QTest.keyClick(dialog, Qt.Key_Escape)
        QTest.keyClick(dialog, Qt.Key_Escape)
        assert dialog.isVisible() and not dialog.close()
        assert not window.close()
        dialog.job.finished.emit()
        assert dialog.close()
        assert source.read_text() == "synthetic evidence"
        assert errors == ["Destruction interrompue : Inert worker finished"]
    finally:
        if dialog.job is not None:
            dialog.job.finished.emit()
        dialog.close()


def test_case_destruction_holds_the_library_lease_during_an_inert_job(
    window, tmp_path, monkeypatch
):
    class InertJob(QObject):
        progressed = Signal(int, int, str)
        finished_ok = Signal(object)
        failed = Signal(str)
        finished = Signal()

        def __init__(self, *args):
            super().__init__()

        def start(self):
            pass

    case = window.create_investigation("Audit case")
    monkeypatch.setattr(case_destruction_dialog, "CaseDestructionJob", InertJob)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    dialog = CaseDestructionDialog(window)
    try:
        dialog.certificate.setText(str(tmp_path / "certificate.html"))
        dialog.understood.setChecked(True)
        dialog.phrase.setText(case["name"])
        dialog.start()
        assert isinstance(dialog.job, InertJob)
        with pytest.raises(ValueError, match="déjà ouvert"):
            with window.investigation_library.lease(case["id"]):
                pytest.fail("Second owner entered during case destruction")
        dialog.job.failed.emit("Inert worker finished")
        dialog.job.finished.emit()
        with window.investigation_library.lease(case["id"]):
            assert window.investigation_library.read(case["id"])["name"] == case["name"]
    finally:
        if dialog.job is not None:
            dialog.job.finished.emit()
        dialog.close()


def test_background_collection_owns_report_saves(window, tmp_path):
    collection = SimpleNamespace(
        report={"documents": []},
        output=tmp_path / "output",
        save=lambda: pytest.fail("GUI must not save the worker's running report"),
    )
    window.collection = window.disk_collection = collection
    window.disk_job = object()
    try:
        window.remember_collection_views()
    finally:
        window.disk_job = None
        window.disk_collection = window.collection = None


def test_retry_selection_runs_every_requested_file_once(window, tmp_path, monkeypatch):
    requested = [str(tmp_path / name) for name in ("a.txt", "b.txt", "c.txt")]
    calls = []
    reports = {"documents": [], "files": []}

    def analyse(path, reader):
        calls.append((path, reader))
        return {"path": path, "runs": []}

    collection = SimpleNamespace(
        analyse_single=analyse, report=reports, save=lambda: None, output=tmp_path / "output"
    )
    window.collection = collection
    # The collection worker is the external boundary; run the batched callable
    # deterministically rather than invoking any readers.
    started = []

    def start(fn):
        if not started:
            started.append(fn())

    monkeypatch.setattr(window, "start_collection_job", start)
    try:
        window.collection_report.retry_paths(requested, "reader")
        assert calls == [(path, "reader") for path in requested]
        assert len(started) == 1
    finally:
        window.collection = None


def test_timeline_rebuilds_after_perimeter_changes(window, tmp_path):
    load(
        window,
        new_analysis(
            tmp_path, "A", "Timestamp,User\n2026-01-02T00:00:00Z,alice\n2026-01-03T00:00:00Z,bob\n"
        ),
    )
    panel = window.timeline_panel
    window.show_timeline()
    wait_idle(window)
    assert panel.model.rowCount() == 2
    # Filtered chronology must rebuild when respect changes, and read the
    # current view rather than the snapshot from the first index.
    window.set_view(View(filters=[Filter(1, "eq", "alice")]))
    wait_idle(window)
    panel.respect.setChecked(True)
    panel.apply_query()
    wait_idle(window)
    assert panel.model.rowCount() == 1
    load(
        window,
        new_analysis(tmp_path, "B", "Timestamp,User\n2026-01-04T00:00:00Z,charlie\n"),
    )
    window.set_view(View())
    wait_idle(window)
    window.show_timeline()
    wait_idle(window)
    assert panel.model.rowCount() == 2


def test_pixel_check_rejects_nontext_contrast(qt_application):
    class Blank(QWidget):
        def paintEvent(self, event):
            painter = QPainter(self)
            painter.fillRect(self.rect(), Qt.white)
            painter.fillRect(15, 15, 8, 8, Qt.black)
            painter.end()

    widget = Blank()
    widget.resize(120, 80)
    widget.show()
    try:
        with pytest.raises(AssertionError):
            rendered_contrast(widget)
    finally:
        widget.close()


def test_pixel_check_accepts_real_contrast_text(qt_application):
    label = QLabel("Sample word")
    label.setStyleSheet("color: black; background: white; font-size: 20px")
    label.resize(180, 40)
    label.show()
    try:
        assert rendered_contrast(label)["contrast"] >= 4.5
    finally:
        label.close()


def test_qa_settle_waits_for_a_pending_workspace_switch(qt_application, window):
    # Exercise the real settle, not a fake status oracle. A pending switch is
    # completed by the event loop after a deterministic timer.
    window._collection_open_pending = True
    QTimer.singleShot(40, lambda: setattr(window, "_collection_open_pending", False))
    run = SimpleNamespace(app=qt_application, window=window, errors=[])
    try:
        GuiRun.settle(run, timeout=2)
        assert not window._collection_open_pending
    finally:
        window._collection_open_pending = False


def test_batch_retry_continues_after_an_individual_read_refusal(window, tmp_path, monkeypatch):
    paths = [str(tmp_path / name) for name in ("missing.txt", "sample.txt")]
    observed = []

    def analyse(path, reader):
        observed.append(path)
        if path == paths[0]:
            raise ValueError("Synthetic missing file")
        return {"path": path, "runs": []}

    collection = SimpleNamespace(
        analyse_single=analyse,
        report={"documents": [], "files": []},
        save=lambda: None,
        output=tmp_path / "output",
    )
    window.collection = collection
    monkeypatch.setattr(window, "start_collection_job", lambda fn: fn())
    try:
        window.collection_report.retry_paths(paths, "text")
        assert observed == paths
        assert window._reader_retry_errors == [(paths[0], "Synthetic missing file")]
    finally:
        window.collection = None
