"""Data/annotation export commands and destination protection."""

import copy
from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QMessageBox,
)


class ExportCommandsMixin:
    def export_annotations(self):
        if not self.case or self.busy:
            return
        target, _ = QFileDialog.getSaveFileName(
            self,
            "Exporter les signets et notes de la vue filtrée",
            "signets.csv",
            "CSV (*.csv);;Excel (*.xlsx)",
        )
        if not target:
            return
        if not self.export_destination_is_safe(target):
            return
        view, case = copy.deepcopy(self.view), self.case
        view.bookmarks_only = True
        self.run(
            lambda: case.export(target, view, include_annotations=True),
            self.coverage_panel.export_done,
            exclusive=True,
            coverage_stage="Export",
            coverage_context=target,
        )

    def export_csv(self):
        if not self.case or self.busy:
            return
        target, _ = QFileDialog.getSaveFileName(
            self, "Exporter les résultats filtrés", "resultats.csv", "CSV (*.csv);;Excel (*.xlsx)"
        )
        if not target:
            return
        if not self.export_destination_is_safe(target):
            return
        columns = self.visible_columns()
        if not columns:
            self.error("Choisissez au moins une colonne visible à exporter")
            return
        grouped = False
        if self.view.groups:
            dialog = QDialog(self)
            dialog.setWindowTitle("Export")
            form = QFormLayout(dialog)
            choice = QComboBox()
            choice.addItem("Lignes filtrées", False)
            choice.addItem("Comptages par groupe", True)
            form.addRow("Contenu", choice)
            buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            form.addRow(buttons)
            try:
                if dialog.exec() != QDialog.Accepted:
                    return
                grouped = bool(choice.currentData())
            finally:
                dialog.deleteLater()
        case, view = self.case, copy.deepcopy(self.view)
        self.statusBar().showMessage("Export en cours…")
        self.run(
            lambda: case.export(target, view, grouped, columns=columns),
            self.coverage_panel.export_done,
            exclusive=True,
            coverage_stage="Export",
            coverage_context=target,
        )

    def export_destination_is_safe(self, target, *, all_cases=False):
        from fireblade.core.paths import ensure_export_destination
        from fireblade.core.sessions import read_session

        data = getattr(self, "active_investigation", None)
        current = [
            collection
            for collection in (
                getattr(self, "collection", None),
                getattr(self, "disk_collection", None),
            )
            if collection
        ]
        reports, directories = [], []
        for collection in current:
            report = self.collection_read_snapshot(collection)
            if report is not None:
                reports.append(report)
            else:
                directories.append(str(collection.output))
                # Before the worker publishes its first checkpoint, still
                # protect the selected root(s) and the output directory.
                reports.append(
                    dict(
                        source=str(getattr(collection, "root", "")),
                        sources=[str(path) for path in getattr(collection, "sources", ()) or ()],
                        files=[],
                        disk=dict(source=str(getattr(collection, "disk_source", ""))),
                    )
                )
        loaded = {str(collection.output.resolve()) for collection in current}
        directories.extend(
            entry["path"]
            for entry in getattr(self, "investigation_collections", [])
            if str(Path(entry["path"]).resolve()) not in loaded
        )
        try:
            ensure_export_destination(
                target,
                documents=[*self.documents, *self.closed_documents],
                rule_path=self.rule_store.path,
                case_folder=self.investigation_library.folder(data["id"]) if data else None,
                reports=reports,
                collection_directories=directories,
            )
            if all_cases:
                cases, errors = self.investigation_library.list()
                if errors:
                    raise ValueError("Inventaire des cases incomplet : " + "; ".join(errors[:3]))
                for item in cases:
                    if data and item["id"] == data["id"]:
                        continue
                    archive = item.get("storage_archive") or {}
                    session = self.investigation_library.session_path(item)
                    opened, _, closed = (
                        read_session(session, with_closed=True) if session else ([], -1, [])
                    )
                    ensure_export_destination(
                        target,
                        documents=[*opened, *closed],
                        case_folder=self.investigation_library.folder(item["id"]),
                        collection_directories=[entry["path"] for entry in item["collections"]],
                        protected=[archive["path"]] if archive.get("path") else [],
                    )
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.error(str(exc))
            return False
        return True

    def integrity(self):
        if self.case and self.case.info:
            info = self.case.info
            QMessageBox.information(
                self,
                "Provenance de l’import",
                f"Source : {info['path']}\nOctets : {info['size']}\nLignes : {info['rows']}\nSHA-256 à l’import :\n{info['sha256']}\n\nLa source est lue sans modification. L’identifiant de ligne correspond à l’ordre des enregistrements CSV, hors en-tête (un enregistrement peut occuper plusieurs lignes physiques).",
            )
