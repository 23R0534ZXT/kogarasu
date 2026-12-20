"""An export that cannot start yet has to say so."""


def test_the_coverage_export_says_why_it_waits(qt_application, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from tests.ui.test_investigation_tools import loaded, settle

    window, errors = loaded(qt_application, tmp_path)
    try:
        panel = window.coverage_panel
        panel.report = {
            "findings": [],
            "counts": {"error": 0, "warning": 0},
            "sources": [],
            "created": "x",
        }
        window.can_open_file = lambda *args, **kwargs: False

        def unexpected_export(*args, **kwargs):
            raise AssertionError("A blocked export must not open a dialog or queue a worker")

        with monkeypatch.context() as patch:
            patch.setattr(QFileDialog, "getSaveFileName", unexpected_export)
            patch.setattr(window, "run", unexpected_export)
            panel.export()
        status = panel.status.text().lower()
        assert "retry" in status and "no export was queued" in status, panel.status.text()
        assert not errors
    finally:
        window.close()
        settle(qt_application, window)
