"""Exact evidence navigation and honest busy-export feedback over synthetic rows."""

import json
import time

from PySide6.QtWidgets import QApplication
from test_audit_fix_desktop_state import load, new_analysis, wait_idle
from test_audit_fix_desktop_state import window as window_fixture

from fireblade.core.collection import Collection, ToolPack
from fireblade.core.models import Filter, View

window = window_fixture


def prepared_alert(window, tmp_path):
    wanted = window.settings.page_size + 5
    header = "Timestamp,RuleTitle,Level,Computer,RecordID,Fireblade_EVTX_Source\n"
    body = "".join(
        f"2026-01-02T12:00:00Z,Sample,high,HostA,{number},ordinary.evtx\n"
        for number in range(1, wanted + 1)
    )
    alert = new_analysis(tmp_path, "alerts", header + body)
    load(window, alert)
    source_info = dict(window.case.info)
    window.set_view(View(groups=[1]))
    wait_idle(window)
    # The saved alert view contains a collapsed group and the requested source
    # ID is outside even an ungrouped first page. No actual reader is invoked.
    plain = new_analysis(tmp_path, "context")
    load(window, plain)
    source = tmp_path / "evidence"
    source.mkdir()
    collection = Collection(source, tmp_path / "collection", ToolPack(tmp_path / "unused"))
    collection.report["documents"] = [
        {"path": str(alert), "source": source_info, "view": json.loads(View().to_json())},
    ]
    collection.report["status"] = "complete"
    window.collection = collection
    window._context_navigation = dict(alert_analysis=str(alert), alert_row=wanted)
    return alert, plain, wanted


def test_return_to_alert_resolves_exact_deep_source_id(window, tmp_path):
    alert, _plain, wanted = prepared_alert(window, tmp_path)
    try:
        window.return_to_alerts()
        wait_idle(window)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            QApplication.processEvents()
            current = window.selected_evidence_row()
            if current and current[0] == wanted:
                break
            time.sleep(0.01)
        assert window.case.path == alert
        assert window.view.filters == [Filter(-1, "eq", str(wanted))]
        current = window.selected_evidence_row()
        assert current and current[0] == wanted and current[1]["RecordID"] == str(wanted)
        assert window.case.count(window.view) == 1
        window.restore_alert_view()
        wait_idle(window)
        assert window.view.groups == [1] and not window.view.filters
    finally:
        window.collection = None


def test_missing_alert_reference_preserves_the_current_analysis(window, tmp_path):
    _alert, plain, wanted = prepared_alert(window, tmp_path)
    window._context_navigation["alert_row"] = wanted + 1
    errors = []
    original = window.error
    window.error = errors.append
    try:
        window.return_to_alerts()
        wait_idle(window)
        assert window.case.path == plain
        assert errors
    finally:
        window.error = original
        window.collection = None


def test_busy_coverage_export_says_explicitly_it_was_not_queued(window):
    panel = window.coverage_panel
    window.busy = True
    try:
        panel.export()
        assert "no export was queued" in panel.status.text().casefold()
        assert not window.jobs
    finally:
        window.busy = False
