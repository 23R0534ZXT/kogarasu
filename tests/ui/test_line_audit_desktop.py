"""Synthetic inputs exercising case isolation and Desktop audit regressions."""

import threading

import pytest
from PySide6.QtWidgets import QDialogButtonBox
from test_audit_fix_desktop_state import load, new_analysis, wait_idle
from test_audit_fix_desktop_state import window as window_fixture

from fireblade.core.models import View
from fireblade.ui import hayabusa
from fireblade.ui.cross_search import WorkspaceSearch

window = window_fixture


def test_navigation_handles_a_collection_receipt_with_the_wrong_shape(window, tmp_path):
    (tmp_path / "collection.json").write_text("[{}]", encoding="utf-8")
    window.investigation_collections = [{"path": str(tmp_path), "name": "Damaged receipt"}]
    window.refresh_navigation()
    assert str(tmp_path) in window._navigation_origin_cache
    assert window._navigation_origin_cache[str(tmp_path)] == {}


def test_folder_import_reports_an_unavailable_destination(window, tmp_path, monkeypatch):
    path = tmp_path / "not-a-directory"
    path.write_text("existing file")
    errors = []
    monkeypatch.setattr(window, "investigation_data_directory", lambda _name: path)
    monkeypatch.setattr(window, "error", errors.append)
    window._folder_queue = [([str(tmp_path)], "files")]
    window.start_next_folder()
    assert len(errors) == 1 and isinstance(errors[0], FileExistsError)
    assert window.disk_job is None and not window._folder_queue


def test_cross_search_samples_events_even_with_a_grouped_view(window, tmp_path):
    load(
        window,
        new_analysis(tmp_path, "grouped", "Host,Message\nlab,match one\nlab,match two\n"),
    )
    window.documents[0].view = View(groups=[0])
    [hit] = WorkspaceSearch(window.documents, window.settings, window.case).find(
        "match", respect_filters=True
    )
    assert hit.count == 2
    assert hit.sample == ["lab · match one", "lab · match two"]


def test_side_by_side_is_safe_before_opening_a_required_case(qt_application, tmp_path):
    from fireblade.ui.app import Window

    window = Window(require_case=True, investigation_root=tmp_path / "cases")
    try:
        index = window.timeline_tab_index
        assert not window.workbench.isTabEnabled(index)
        window.workspace_layout.side_by_side()
        assert index not in window.workbench.panels
    finally:
        window.close()


def test_coverage_waits_for_a_pending_import(window, monkeypatch):
    observed = []
    panel = window.coverage_panel
    monkeypatch.setattr(panel, "_audit", lambda: observed.append("started"))
    window.disk_job = object()
    try:
        panel.launch()
        assert panel._waiting and not observed
    finally:
        window.disk_job = None
    panel._start_when_idle()
    assert observed == ["started"]


def load_findings(window, tmp_path):
    load(
        window,
        new_analysis(
            tmp_path,
            "findings",
            "Timestamp,RuleTitle,Level,Computer\n"
            "2026-02-01T10:00:00Z,First finding,low,lab\n"
            "2026-02-02T10:00:00Z,Second finding,critical,lab\n",
        ),
    )
    return window.hayabusa_panel


def test_a_filtered_map_dispatches_to_the_visible_finding(window, tmp_path):
    panel = load_findings(window, tmp_path)
    panel.reload()
    panel.filter_box.setText("First finding")
    original = panel._visible[0]
    if original == 0:
        panel.filter_box.setText("Second finding")
        original = panel._visible[0]
    assert original == 1
    panel.maps[panel._active].group_selected.emit(0)
    assert panel.selected == original


def test_hayabusa_fallback_runs_on_a_worker_and_bounds_the_full_population(
    window, tmp_path, monkeypatch
):
    panel = load_findings(window, tmp_path)
    read = panel.read_rows
    started = []

    def sql_error(_case):
        raise RuntimeError("Synthetic failure from the grouping query")

    def observed_read(case):
        started.append(threading.get_ident())
        return read(case)

    monkeypatch.setattr(hayabusa, "group_alerts_sql", sql_error)
    monkeypatch.setattr(panel, "read_rows", observed_read)
    panel.reload()
    wait_idle(window)
    assert panel.mode == "python" and panel.summary["hits"] == 2
    assert started and started[0] != threading.get_ident()
    for limit in ("FALLBACK_ROWS", "FALLBACK_BYTES"):
        with monkeypatch.context() as limited:
            limited.setattr(hayabusa, limit, 1)
            with pytest.raises(ValueError, match="fallback limit"):
                read(window.case)


def test_model_install_can_retry_and_large_progress_keeps_its_value(window, qt_application):
    chooser = hayabusa.ModelChooser(512)
    try:
        assert chooser.model() is None
        assert not chooser.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).isEnabled()
    finally:
        chooser.close()
    panel = window.hayabusa_panel
    panel.setup_button.setEnabled(False)
    panel.install_failed("Synthetic download failure")
    assert panel.setup_button.isEnabled()
    job = hayabusa.InstallJob(panel)
    job.progress.connect(panel.install_progress)
    job.progress.emit(2**31, 2**32)
    assert panel.progress_label.text().startswith("50% of 4096 MB")
    panel.install_job = job
    try:
        assert not window.close()
    finally:
        panel.install_finished()


def test_process_pivot_filters_the_first_index_without_an_event_date(window, tmp_path):
    load(
        window,
        new_analysis(
            tmp_path,
            "pivots",
            "Timestamp,Process\n2026-02-01T10:00:00Z,launcher.exe\n2026-02-02T10:00:00Z,other.exe\n",
        ),
    )
    window.pivot_launch({"token": "launcher.exe", "host": "lab"})
    wait_idle(window)
    panel = window.timeline_panel
    assert panel.applied_filters["text"] == "launcher.exe"
    assert panel.model.rowCount() == 1
    assert "launcher.exe" in panel.stats.text()


def test_changing_cases_hides_and_discards_global_search_results(window, tmp_path):
    window.show()
    window.create_investigation("First case")
    load(window, new_analysis(tmp_path, "first", "Name,Details\nlab,private-marker\n"))
    window.search.setText("private-marker")
    window.find_workspace()
    wait_idle(window)
    assert "private-marker" in window.search_panel.details.text()
    window.create_investigation("Second case")
    assert window.search_dock.isHidden()
    assert not window.search_panel.results
    assert not window.search_panel.details.text() and not window.search_panel.text.text()
    assert not window.search.text()
