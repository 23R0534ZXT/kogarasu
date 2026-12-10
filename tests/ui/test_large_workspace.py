"""Large Desktop sessions are metadata-first; rows are verified on access."""

import shutil
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt

from fireblade.core.engine import Case
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.sessions import write_session
from fireblade.ui.app import Window
from fireblade.ui.navigation import AnalysisNavigator
from fireblade.ui.start_workflow import StartWorkflowMixin


def settle(app, window):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        app.processEvents()
        if (
            not window.jobs
            and not window.pool.activeThreadCount()
            and (window.model is None or not window.model.jobs)
            and not window.tabs.pending
        ):
            return
        time.sleep(0.005)
    raise AssertionError("Desktop workspace did not settle")


def source_analysis(tmp_path, name, value):
    source = tmp_path / f"{name}.csv"
    source.write_text(f"Value\n{value}\n", encoding="utf-8")
    case = Case(tmp_path / f"{name}.timeline")
    try:
        info = case.import_csv(source)
    finally:
        case.close()
    return AnalysisSnapshot(str(case.path), info, View(), b"")


def test_large_session_only_opens_active_and_verifies_inactive_on_access(
    qt_application, tmp_path, monkeypatch
):
    valid = source_analysis(tmp_path, "valid", "original")
    replacement = source_analysis(tmp_path, "replacement", "changed")
    docs = []
    for i in range(80):
        path = tmp_path / f"grid-{i:03}.timeline"
        shutil.copyfile(replacement.path if i == 17 else valid.path, path)
        docs.append(AnalysisSnapshot(str(path), valid.source_info, View(), b""))
    session = tmp_path / "workspace.fireblade-session"
    write_session(session, docs, 0)

    window = Window(require_case=False)
    errors, opened, refreshes = [], [], []
    window.error = errors.append
    open_verified = window.open_verified_snapshot
    refresh = window.sync_tabs

    def tracked_open(snapshot):
        opened.append(snapshot.path)
        return open_verified(snapshot)

    def tracked_refresh():
        refreshes.append(True)
        refresh()

    monkeypatch.setattr(window, "open_verified_snapshot", tracked_open)
    monkeypatch.setattr(window, "sync_tabs", tracked_refresh)
    try:
        assert window.load_session(session)
        settle(qt_application, window)
        assert len(window.documents) == 80
        assert opened == [docs[0].path]
        assert window.case.path == tmp_path / "grid-000.timeline"

        # Existing-index switching must not rebuild the full workspace tree.
        refreshes.clear()
        window.switch_document(79)
        settle(qt_application, window)
        assert opened == [docs[0].path, docs[79].path]
        assert window.active_document == 79 and not refreshes
        assert window.model.data(window.model.index(0, 1)) == "original"

        current = window.case
        window.switch_document(17)
        settle(qt_application, window)
        assert errors and "remplacée" in str(errors[-1])
        assert window.case is current and window.active_document == 79

        # A file removed after metadata-only load must never be recreated.
        missing = tmp_path / "grid-018.timeline"
        missing.unlink()
        window.switch_document(18)
        settle(qt_application, window)
        assert not missing.exists() and window.case is current
        assert "introuvable" in str(errors[-1])

        # Explicit recovery still uses full validation, including inactive DBs.
        shutil.copyfile(valid.path, missing)
        with pytest.raises(RuntimeError, match="remplacée"):
            window.validate_session(session, with_closed=True, eager=True)
        assert window.case is current
    finally:
        settle(qt_application, window)
        window.close()


def test_small_session_still_refuses_invalid_inactive_analysis(qt_application, tmp_path):
    valid = source_analysis(tmp_path, "valid", "original")
    replacement = source_analysis(tmp_path, "replacement", "changed")
    invalid = AnalysisSnapshot(replacement.path, valid.source_info, View(), b"")
    session = tmp_path / "small.fireblade-session"
    write_session(session, [valid, invalid], 0)
    window = Window(require_case=False)
    errors = []
    window.error = errors.append
    try:
        window.attach(Case(valid.path))
        settle(qt_application, window)
        current = window.case
        assert window.load_session(session) is False
        assert errors and "remplacée" in str(errors[-1])
        assert window.case is current and len(window.documents) == 1
    finally:
        window.close()


def test_large_navigation_search_and_active_selection(qt_application, tmp_path, monkeypatch):
    from fireblade.core import profiles

    matched = []
    detect = profiles.detect_profile

    def tracked(headers):
        matched.append(headers)
        return detect(headers)

    monkeypatch.setattr(profiles, "detect_profile", tracked)
    docs = [
        AnalysisSnapshot(
            str(tmp_path / f"analysis-{i:04}.timeline"),
            {"path": str(tmp_path / f"source-{i:04}.csv"), "headers": ["Value"]},
            View(),
            b"",
        )
        for i in range(1500)
    ]
    nav = AnalysisNavigator()
    try:
        nav.refresh(docs, 1499, [], grouping="families")
        assert matched == [("Value",)]
        assert len(nav._open_items) == 1500
        assert nav.tree.currentItem().data(0, Qt.UserRole) == 1499
        signature = nav.signature
        nav.select_active(0)
        assert nav.tree.currentItem().data(0, Qt.UserRole) == 0
        assert nav.signature is signature

        nav.search.setText("source-1499")
        nav.filter()
        assert nav._open_items[0].isHidden()
        assert not nav._open_items[1499].isHidden()
        nav.search.clear()
        nav.filter()
        assert not nav._open_items[0].isHidden()
    finally:
        nav.close()


def test_progressive_drain_does_not_cancel_at_one_thousand_analyses():
    documents = [
        dict(path=f"/work/grid-{i}.timeline", source={"path": f"source-{i}.csv"}, view={})
        for i in range(1200)
    ]
    calls = []
    window = SimpleNamespace(
        _disk_pending=documents + documents[:5],
        can_open_file=lambda: True,
        disk_pool=SimpleNamespace(activeThreadCount=lambda: 0),
        documents=[],
        closed_documents=[],
        case=object(),
        _analysis_origins={},
        _background_last_publish=0.0,
        _background_publish_interval=0.15,
        _background_last_save=0.0,
        _background_save_interval=1.0,
        sync_tabs=lambda: calls.append("sync"),
        persist_investigation=lambda **kw: calls.append(kw),
    )
    StartWorkflowMixin.drain_disk_documents(window)
    assert len(window.documents) == 1200 and not window._disk_pending
    assert calls == ["sync", {"automatic": True, "refresh_ui": False}]
