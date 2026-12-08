"""Generate the desktop client export through its actual options dialog."""

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QCheckBox, QDialog, QFileDialog, QMainWindow, QMessageBox

from fireblade.ui.case_commands import CaseCommandsMixin, ClientReportDialog


@pytest.mark.parametrize("choose_counts", [False, True])
def test_the_desktop_export_offers_only_optional_aggregate_counts(
    tmp_path, monkeypatch, choose_counts
):
    class Window(CaseCommandsMixin, QMainWindow):
        @property
        def hayabusa_panel(self):
            pytest.fail("A client report must not load the raw detector panel")

        @property
        def graph_panel(self):
            pytest.fail("A client report must not infer an attack graph")

        def export_destination_is_safe(self, target):
            from fireblade.core.paths import ensure_export_destination

            ensure_export_destination(target, documents=self.documents)
            return True

        def run(self, work, done, *, exclusive):
            assert exclusive
            done(work())

    def accept(dialog):
        counts = dialog.detector_counts
        assert set(dialog.findChildren(QCheckBox)) == {counts, dialog.coverage}
        assert counts.text() in (
            "Inclure le volume des détections automatiques non validées",
            "Include counts of unvalidated automated detections",
        )
        assert not counts.isChecked()
        if choose_counts:
            counts.click()
        dialog.coverage.setChecked(False)
        return QDialog.Accepted

    target = tmp_path / "report.html"
    monkeypatch.setattr(ClientReportDialog, "exec", accept)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(target), ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.No)
    window = Window()
    window.active_investigation = {"name": "Acme", "id": "a" * 32}
    window.investigation_library = SimpleNamespace(folder=lambda identifier: tmp_path)
    window.closed_documents = []
    window.documents = [
        SimpleNamespace(
            path=str(tmp_path / "import.timeline"),
            source_info={
                "path": str(tmp_path / "alerts.csv"),
                "headers": ["Timestamp", "RuleTitle", "Level", "Computer"],
                "rows": 38,
            },
        )
    ]
    window.client_report()
    page = target.read_text(encoding="utf-8")
    assert ("<h3>Détections automatiques non validées</h3>" in page) == choose_counts
    assert "Acme" in page and "alerts.csv" in page
    assert "constat" not in window.statusBar().currentMessage()


def test_switching_cases_in_the_save_dialog_cannot_mix_source_attribution(tmp_path, monkeypatch):
    class Window(CaseCommandsMixin, QMainWindow):
        def error(self, message):
            self.errors.append(message)

        def run(self, *args, **kwargs):
            pytest.fail("The original client's report cannot consume the next client's documents")

    window = Window()
    window.errors = []
    window.active_investigation = {"name": "First client", "id": "1" * 32}
    window.investigation_library = SimpleNamespace(folder=lambda identifier: tmp_path)
    window.documents = []
    target = tmp_path / "report.html"

    def switch_case(*args):
        window.active_investigation = {"name": "Second client", "id": "2" * 32}
        return str(target), ""

    monkeypatch.setattr(ClientReportDialog, "exec", lambda self: QDialog.Accepted)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", switch_case)
    window.client_report()
    assert window.errors and not target.exists()
