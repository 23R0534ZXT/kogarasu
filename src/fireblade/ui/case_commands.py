"""Window commands that span a case: the client report and the destruction of evidence."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
)

from fireblade.core import case_workspace, client_report


class ClientReportDialog(QDialog):
    def __init__(self, parent=None, default_title="", analyst=""):
        super().__init__(parent)
        self.setWindowTitle("Rapport client")
        self.resize(520, 300)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.title = QLineEdit(default_title)
        self.analyst = QLineEdit(analyst)
        form.addRow("Titre :", self.title)
        form.addRow("Analyste :", self.analyst)
        layout.addLayout(form)
        self.coverage = QCheckBox("Inclure le contrôle de couverture")
        self.coverage.setChecked(True)
        layout.addWidget(self.coverage)
        self.detector_counts = QCheckBox(
            "Inclure le volume des détections automatiques non validées"
        )
        layout.addWidget(self.detector_counts)
        note = QLabel(
            "Le rapport présente le périmètre du dossier, les sources importées, les indicateurs "
            "confirmés et les actions consignées. Le volume optionnel correspond aux lignes "
            "importées de chaque export au format Hayabusa."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Générer…")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def options(self):
        return dict(
            title=self.title.text().strip(),
            analyst=self.analyst.text().strip(),
            coverage=self.coverage.isChecked(),
            include_detector_counts=self.detector_counts.isChecked(),
        )


class CaseCommandsMixin:
    """Two commands the case needs and no document-level mixin owns."""

    def destroy_case(self):
        """Delete the whole case: evidence, analyses, tracking, history, then the folder."""
        from fireblade.ui.case_destruction_dialog import CaseDestructionDialog

        if self.active_investigation is None:
            self.error("Ouvrez le case à supprimer.")
            return
        if not self.can_switch_investigation():
            return
        dialog = CaseDestructionDialog(self, self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def after_case_destroyed(self, case):
        """The folder is gone: the window must not keep pointing at it."""
        if (
            self.active_investigation
            and case
            and self.active_investigation.get("id") == case.get("id")
        ):
            self.clear_investigation_workspace()
            self.active_investigation = None
            self.refresh_investigations()
            self.update_investigation_badge()
            self.statusBar().showMessage("Case détruit : " + str(case.get("name", "")))

    def destroy_evidence(self):
        from fireblade.ui.destruction_dialog import DestructionDialog

        if self.active_investigation is None:
            self.error("Ouvrez le case dont les preuves doivent être détruites.")
            return
        if not self.can_switch_investigation():
            return
        dialog = DestructionDialog(self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
        panel = getattr(self, "operations_panel", None)
        if panel is not None:
            panel.refresh()

    def client_report(self):
        if self.active_investigation is None:
            self.error("Ouvrez un case avant de générer son rapport client.")
            return
        case = dict(self.active_investigation)
        folder = self.investigation_library.folder(case["id"])
        try:
            workspace = case_workspace.load(folder)
        except (OSError, ValueError) as exc:
            self.error(str(exc))
            return
        default = "Rapport d'investigation — " + (workspace["client"].get("name") or case["name"])
        dialog = ClientReportDialog(self, default, workspace["engagement"].get("lead", ""))
        try:
            if dialog.exec() != QDialog.Accepted:
                return
            options = dialog.options()
        finally:
            dialog.deleteLater()
        if not options["title"]:
            self.error("Le titre du rapport est requis.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Enregistrer le rapport client",
            "rapport-client.html",
            "Rapport HTML (*.html);;Rapport PDF (*.pdf)",
        )
        if not path:
            return
        if (self.active_investigation or {}).get("id") != case["id"]:
            self.error("Le dossier actif a changé. Relancez le rapport depuis le dossier voulu.")
            return
        if not self.export_destination_is_safe(path):
            return
        coverage = None
        if options["coverage"]:
            try:
                self.coverage_panel.ensure_context()
                coverage = self.coverage_panel.report
            except Exception:
                coverage = None
        documents = [*self.documents, *self.closed_documents]
        destruction_records = workspace.get("destruction") or []
        pdf = Path(path).suffix.casefold() == ".pdf"

        def work():
            document = client_report.build(
                title=options["title"],
                case_name=case["name"],
                case_id=case["id"],
                workspace=workspace,
                documents=documents,
                include_detector_counts=options["include_detector_counts"],
                coverage=coverage,
                destruction=destruction_records,
                analyst=options["analyst"],
            )
            document["path"] = client_report.write(path, document, pdf=pdf)
            return document

        def done(document):
            self.statusBar().showMessage(
                f"Rapport client créé : {document['iocs']} indicateur(s) confirmé(s), "
                f"{document['open_actions']} action(s) ouverte(s) · {document['path']}"
            )
            if (
                QMessageBox.question(self, "Rapport client", "Rapport enregistré.\n\nL'ouvrir ?")
                == QMessageBox.Yes
            ):
                QDesktopServices.openUrl(QUrl.fromLocalFile(document["path"]))

        self.statusBar().showMessage("Génération du rapport client…")
        self.run(work, done, exclusive=True)
