"""Regression checks over small synthetic case workspaces (audit DT-01–DT-08)."""

import json
import time
import zipfile
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog

from fireblade.core.engine import Case
from fireblade.core.models import Filter, View
from fireblade.core.sessions import read_session
from fireblade.ui.app import Window
from fireblade.ui.column_manager import ColumnManager


def wait_idle(window, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if (
            not window.busy
            and not window.jobs
            and not window.pool.activeThreadCount()
            and not (window.model and window.model.jobs)
            and not window.tabs.pending
        ):
            QApplication.processEvents()
            return
        time.sleep(0.005)
    pytest.fail("Desktop did not settle")


@pytest.fixture
def window(tmp_path):
    w = Window(
        require_case=False,
        investigation_root=tmp_path / "cases",
        rule_path=tmp_path / "rules.json",
    )
    errors = []
    w.error = errors.append
    yield w
    wait_idle(w)
    assert w.close()
    assert not errors


def new_analysis(tmp_path, name, text="Name,Note\nalice,test\n"):
    source = tmp_path / (name + ".csv")
    source.write_text(text, encoding="utf-8")
    db = tmp_path / (name + ".timeline")
    case = Case(db)
    try:
        case.import_csv(source)
    finally:
        case.close()
    return db


def load(window, path):
    window.load_case(path)
    wait_idle(window)


def document_names(documents):
    return [Path(doc.path).stem for doc in documents]


def test_reopen_closed_from_normal_file_open_restores_saved_view(window, tmp_path):
    window.create_investigation("Test case")
    a, b = (new_analysis(tmp_path, name) for name in ("A", "B"))
    load(window, a)
    load(window, b)
    window.set_view(View(search="alice"))
    wait_idle(window)
    window.close_document(1)
    wait_idle(window)
    load(window, b)
    assert window.save_investigation()
    opened, active, closed = read_session(
        window.investigation_library.session_path(window.active_investigation), with_closed=True
    )
    assert document_names(opened) == ["A", "B"]
    assert active == 1
    assert opened[active].view.search == "alice"
    assert not closed


def test_portable_export_keeps_closed_analysis(window, tmp_path):
    window.create_investigation("Test case")
    for name in ("A", "B"):
        load(window, new_analysis(tmp_path, name))
    window.close_document(1)
    wait_idle(window)
    target = tmp_path / "portable.fireblade-case"
    window.export_investigation_package(target, include_sources=True)
    wait_idle(window)
    with zipfile.ZipFile(target) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert len([name for name in archive.namelist() if name.endswith(".timeline")]) == 2
    assert [Path(doc["source"]["path"]).stem for doc in manifest["documents"]] == ["A", "B"]
    assert [doc.get("closed", False) for doc in manifest["documents"]] == [False, True]


@pytest.mark.parametrize("closed_only", [False, True])
def test_load_standalone_session_replaces_old_closed_analyses(window, tmp_path, closed_only):
    for name in ("A", "B"):
        load(window, new_analysis(tmp_path, name))
    window.close_document(1)
    wait_idle(window)
    if closed_only:
        window.close_document(0)
        wait_idle(window)
    target = tmp_path / "saved.fireblade-session"
    window.save_session(target)
    assert target.is_file()
    # Replace the workspace with a distinct collection of closed tabs.
    window.documents = []
    window.closed_documents = []
    window.detach()
    load(window, new_analysis(tmp_path, "C"))
    window.close_document(0)
    wait_idle(window)
    assert window.load_session(target)
    wait_idle(window)
    assert document_names(window.documents) == ([] if closed_only else ["A"])
    assert document_names(window.closed_documents) == (["B", "A"] if closed_only else ["B"])
    if closed_only:
        assert window.active_document == -1 and window.case is None
    else:
        assert window.case.path.stem == "A"


def test_header_operators_act_on_the_correct_column(window, tmp_path):
    load(
        window,
        new_analysis(
            tmp_path,
            "grid",
            "Name,Category,Last\nalice,A,orange\nalice-extended,B,orange-extended\n",
        ),
    )
    window.set_view(View(filters=[Filter(0, "contains", "alice"), Filter(2, "contains", "orange")]))
    wait_idle(window)
    header = window.tree.header()
    exact = next(a for a in header.operators[1].menu().actions() if "Égal à (exact)" in a.text())
    exact.trigger()
    wait_idle(window)
    assert [(f.column, f.operator, f.value) for f in window.view.filters] == [
        (2, "contains", "orange"),
        (0, "eq", "alice"),
    ]
    assert window.case.count(window.view) == 1
    assert header.controls[1][0].text() == "alice"
    assert header.operators[1].text() == "="
    window.reset()
    wait_idle(window)
    assert header.operators[1].text() == "∈"


def test_header_null_operator_does_not_require_input(window, tmp_path):
    load(window, new_analysis(tmp_path, "grid", "Name,Note\nalice,\nbob,test\n"))
    header = window.tree.header()
    header.set_operator(1, 2, "empty", "Vide")
    wait_idle(window)
    assert window.case.count(window.view) == 1
    assert window.view.filters == [Filter(1, "empty", "")]
    header.set_operator(1, 2, "contains", "Contient")
    wait_idle(window)
    assert window.case.count(window.view) == 2
    assert not window.view.filters


def test_column_manager_keeps_both_pinned_sides_and_widths(window, tmp_path):
    load(window, new_analysis(tmp_path, "grid", "Name,Category,Last\nalice,A,orange\n"))
    window.set_view(View(pinned_columns=[0], right_pinned_columns=[2]))
    wait_idle(window)
    window.tree.frozen.setColumnWidth(1, 210)
    window.tree.right_frozen.setColumnWidth(3, 230)

    def accept():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, ColumnManager):
            dialog.accept()
        elif isinstance(dialog, QDialog):
            dialog.reject()

    QTimer.singleShot(50, accept)
    window.columns()
    wait_idle(window)
    assert window.visible_columns() == [0, 1, 2]
    assert window.view.pinned_columns == [0]
    assert window.view.right_pinned_columns == [2]
    assert window.tree.isColumnHidden(1) and window.tree.isColumnHidden(3)
    assert window.tree.frozen.columnWidth(1) == 210
    assert window.tree.right_frozen.columnWidth(3) == 230


def test_first_timeline_correlation_filters_the_index(window, tmp_path):
    load(
        window,
        new_analysis(
            tmp_path,
            "events",
            "Timestamp,User\n2026-01-02T00:00:00Z,alice\n2026-01-03T00:00:00Z,bob\n",
        ),
    )
    assert window.timeline_panel.store is None
    window.correlate_value(1, "alice")
    wait_idle(window)
    panel = window.timeline_panel
    assert panel.query.text() == "alice"
    assert panel.applied_filters["text"] == "alice"
    assert panel.model.rowCount() == 1


def test_timeline_settings_default_in_new_workspace(window):
    panel = window.timeline_panel
    panel.exact.setChecked(True)
    panel.bookmarks.setChecked(True)
    panel.respect.setChecked(True)
    panel.undated.setChecked(False)
    panel.pivot_note = "Previous selection"
    panel.pending_pivot = {"token": "old"}
    panel.reset_workspace()
    panel.load_state()
    assert not panel.exact.isChecked()
    assert not panel.bookmarks.isChecked()
    assert not panel.respect.isChecked()
    assert panel.undated.isChecked()
    assert panel.pivot_note is None
    assert panel.pending_pivot is None


def test_hayabusa_bookmarks_actual_source_row_ids(window, tmp_path):
    load(
        window,
        new_analysis(
            tmp_path,
            "alerts",
            "Timestamp,RuleTitle,Level,Computer,Channel\n"
            "2026-01-02T12:00:00Z,Sample,high,HostA,Log\n"
            "2026-01-02T12:01:00Z,Sample,high,HostA,Log\n",
        ),
    )
    panel = window.hayabusa_panel
    panel.reload()
    panel.bookmark(panel.groups[0])
    assert window.case.bookmarks() == {1: "", 2: ""}


def test_hayabusa_clears_stale_evidence_on_document_change(window, tmp_path):
    load(
        window,
        new_analysis(
            tmp_path,
            "alerts",
            "Timestamp,RuleTitle,Level,Computer\n2026-01-02T12:00:00Z,Sample,high,HostA\n",
        ),
    )
    panel = window.hayabusa_panel
    panel.reload()
    assert panel.summary["hits"] == 1
    load(window, new_analysis(tmp_path, "plain"))
    panel.reload()
    assert not panel.groups
    assert panel.summary["hits"] == 0
    assert not panel._pack
    assert not panel.explanation.toPlainText()


def test_closed_analyses_stay_in_the_export_guard(window, tmp_path, monkeypatch):
    load(window, new_analysis(tmp_path, "A"))
    load(window, new_analysis(tmp_path, "B"))
    window.close_document(1)
    wait_idle(window)
    checked = []

    def policy(target, *, documents, **kwargs):
        checked.extend(document.path for document in documents)

    # Inspect the inventory delivered to the guard without writing to any evidence.
    monkeypatch.setattr("fireblade.core.paths.ensure_export_destination", policy)
    assert window.export_destination_is_safe(tmp_path / "new-export.csv")
    assert {Path(path).stem for path in checked} == {"A", "B"}


def test_closed_only_portable_export_keeps_its_full_inventory(window, tmp_path):
    window.create_investigation("Closed-only case")
    load(window, new_analysis(tmp_path, "A"))
    window.close_document(0)
    wait_idle(window)
    target = tmp_path / "all-closed.fireblade-case"
    window.export_investigation_package(target, include_sources=True)
    wait_idle(window)
    with zipfile.ZipFile(target) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert len(manifest["documents"]) == 1
        assert manifest["documents"][0]["closed"] is True
        assert manifest["active"] == -1


def test_hayabusa_bookmarks_entire_sql_finding_beyond_evidence_sample(window, tmp_path):
    header = "Timestamp,RuleTitle,Level,Computer,Channel\n"
    rows = "2026-01-02T12:00:00Z,Sample,high,HostA,Log\n" * 205
    load(window, new_analysis(tmp_path, "many-alerts", header + rows))
    panel = window.hayabusa_panel
    panel.reload()
    assert len(panel.groups) == 1 and panel.groups[0].count == 205
    assert len(panel.groups[0].samples) < 205
    panel.bookmark(panel.groups[0])
    wait_idle(window)
    assert set(window.case.bookmarks()) == set(range(1, 206))
