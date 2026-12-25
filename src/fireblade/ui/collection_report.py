"""Filterable collection outcome table, with actions on what could not be read."""

from collections import Counter
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSplitter,
    QTableView,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from fireblade.core import report_actions as actions
from fireblade.core.i18n import translate
from fireblade.ui.flow_layout import FlowLayout

STATUSES = {
    "pending": "En attente",
    "running": "En cours",
    "complete": "Terminé",
    "complete_with_warnings": "Terminé avec avertissements",
    "unsupported": "Non reconnu",
    "skipped": "Ignoré",
    "error": "Erreur",
    "cancelled": "Interrompu",
    "attention": "À vérifier",
    "no_output": "Aucune sortie",
    "companion": "Journal de transaction",
    "deleted": "Supprimé",
    "duplicate": "Doublon",
}

PREVIEW_LIMIT = 64 * 1024


def outcome(entry):
    state = entry["status"]
    # An entry parked by the examiner keeps its state, but leaves the working counts.
    if entry.get("ignored"):
        return "ignored"
    # A file can be "attention" because one of several readers failed.
    # Keep that failure discoverable in the error filter and counters.
    if state in ("error", "cancelled") or any(
        run["status"] in ("error", "cancelled") for run in entry.get("runs", [])
    ):
        return "errors"
    if state in ("complete_with_warnings", "attention", "no_output"):
        return "warnings"
    if state in ("unsupported", "skipped", "deleted"):
        return "unsupported"
    # A duplicate is neither a success nor a failure: it is evidence already read,
    # and the report has to say so instead of counting it twice.
    if state == "duplicate":
        return "duplicate"
    return "complete" if state == "complete" else "other"


def preview_text(path, limit=PREVIEW_LIMIT):
    """Readable preview of any file: text when it decodes, bytes otherwise.

    The point is to recognise a file without opening another tool, so the preview
    must never fail: an unreadable file comes back as a message, and a binary file
    is shown as bytes rather than as mojibake.
    """
    path = Path(path)
    try:
        with path.open("rb") as stream:
            data = stream.read(limit)
        size = path.stat().st_size
    except OSError as error:
        return translate("Fichier illisible : ") + str(error)
    if not data:
        return translate("Fichier vide (0 octet).")
    controls = sum(1 for byte in data if (byte < 32 and byte not in (9, 10, 13)) or byte == 127)
    if b"\0" in data or controls > len(data) // 20:
        rows = []
        for offset in range(0, len(data), 16):
            block = data[offset : offset + 16]
            printable = "".join(chr(b) if 32 <= b < 127 else "." for b in block)
            rows.append(
                f"{offset:08x}  " + " ".join(f"{b:02x}" for b in block).ljust(47) + "  " + printable
            )
        text = "\n".join(rows)
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")
    if size > len(data):
        text += "\n\n" + translate("Aperçu tronqué : {} premiers octets sur {}.").format(
            len(data), size
        )
    return text


class ReaderDialog(QDialog):
    """Choose how to read a file the collection could not identify."""

    READERS = (
        (
            "text",
            "Texte",
            "Une ligne par ligne ; un horodatage est gardé seulement s'il ouvre la ligne.",
        ),
        ("html", "Page HTML enregistrée", "Texte visible et liens, sans navigateur ni dépendance."),
        (
            "pdf",
            "PDF (couche texte)",
            "Le texte du document, page par page ; un scan reste non lu.",
        ),
        ("csv", "Tableau CSV / TSV", "Colonnes importées telles quelles, sans réinterprétation."),
        (
            "sqlite",
            "SQLite (tables brutes)",
            "Toutes les tables utilisateur lisibles, sans restriction de mappage de colonnes.",
        ),
    )

    def __init__(self, path, parent=None, *, sources=None):
        super().__init__(parent)
        self.setWindowTitle(translate("Relancer avec un lecteur"))
        self.resize(580, 390)
        layout = QVBoxLayout(self)
        name = QLabel(str(path))
        name.setWordWrap(True)
        layout.addWidget(name)
        from fireblade.core import generic_files, pdfreader

        sources = [path] if sources is None else sources
        sqlite_available = bool(sources) and all(
            generic_files.classify(source) == "sqlite" for source in sources
        )
        self._choices = []
        for code, label, hint in self.READERS:
            choice = QRadioButton(translate(label))
            choice.setProperty("reader", code)
            layout.addWidget(choice)
            self._choices.append(choice)
            reason = QLabel(translate(hint))
            reason.setWordWrap(True)
            reason.setIndent(24)
            layout.addWidget(reason)
            if code == "pdf" and not pdfreader.available():
                # Never offer a reader that cannot read: say what is missing instead.
                choice.setEnabled(False)
                reason.setText(
                    translate("Extension pypdf absente : installez-la pour lire un PDF.")
                )
            if code == "sqlite" and not sqlite_available:
                choice.setEnabled(False)
                reason.setText(translate("Choisissez uniquement des bases SQLite reconnues."))
        self._choices[0].setChecked(True)
        note = QLabel(
            translate(
                "Le fichier est lu, jamais modifié. Son empreinte SHA-256 est relevée, et une "
                "lecture ultérieure sera refusée si le fichier change."
            )
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(translate("Analyser"))
        buttons.button(QDialogButtonBox.Cancel).setText(translate("Annuler"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def reader(self):
        for choice in self._choices:
            if choice.isChecked():
                return choice.property("reader")
        return "text"


class OutcomeModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.entries)

    def columnCount(self, parent=QModelIndex()):
        return 5

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return translate(["État", "Fichier", "Lecteurs", "Motif", "Sorties"][section])

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        entry = self.entries[index.row()]
        if role == Qt.ToolTipRole:
            return str(entry.get("path", ""))
        if role == Qt.DisplayRole:
            # During proxy sorting Qt repeatedly asks for one particular cell,
            # so do not also compute the other four display values.
            column = index.column()
            if column == 0:
                status = translate(STATUSES.get(entry["status"], entry["status"]))
                if entry["status"] == "attention" and outcome(entry) == "errors":
                    status += translate(" · erreur de lecteur")
                if entry.get("ignored"):
                    status += translate(" · écarté")
                return status
            if column == 1:
                return str(entry.get("path", ""))
            if column == 2:
                return ", ".join(entry.get("tools", []))
            if column == 3:
                return translate(str(entry.get("error") or entry.get("reason") or ""))
            if column == 4:
                return sum(len(run.get("outputs", [])) for run in entry.get("runs", []))


class OutcomeFilter(QSortFilterProxyModel):
    status = ""
    query = ""

    def filterAcceptsRow(self, row, parent):
        entry = self.sourceModel().entries[row]
        if self.status and outcome(entry) != self.status:
            return False
        if not self.query:
            return True
        return (
            self.query
            in (
                str(entry.get("path", ""))
                + " "
                + str(entry.get("error", ""))
                + " "
                + " ".join(entry.get("tools", []))
            ).casefold()
        )


def row_signature(entry):
    """The fields which can affect table cells, sorting or filters.

    Keep immutable values rather than previous entry dictionaries: a caller may
    update an existing entry in-place when a reader completes.
    """
    return (
        entry.get("path"),
        entry["status"],
        bool(entry.get("ignored")),
        outcome(entry),
        tuple(entry.get("tools", [])),
        entry.get("error"),
        entry.get("reason"),
        sum(len(run.get("outputs", [])) for run in entry.get("runs", [])),
    )


def elapsed_text(seconds):
    """Two units at most: '2 min 40 s', '1 h 05'."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60:02d} s"
    return f"{seconds // 3600} h {(seconds % 3600) // 60:02d}"


class CollectionReport(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self._row_signatures = []
        self.report = None
        self.on_changed = None
        self.on_analyse = None
        self.on_export = None
        self.on_retry = None
        self.read_only = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.PlainText)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        # Where the import stands. Without it a folder of a hundred and nineteen files
        # looks asleep for twenty minutes.
        progress_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(12)
        self.progress_text = QLabel()
        self.progress_text.setTextFormat(Qt.PlainText)
        progress_row.addWidget(self.progress_bar, 1)
        progress_row.addWidget(self.progress_text)
        self.progress_widget = QWidget()
        self.progress_widget.setLayout(progress_row)
        self.progress_widget.setVisible(False)
        layout.addWidget(self.progress_widget)
        row = QHBoxLayout()
        self.status = QComboBox()
        for label, value in [
            ("Tous les fichiers", ""),
            ("Réussis", "complete"),
            ("Avertissements / à vérifier", "warnings"),
            ("Erreurs / interrompus", "errors"),
            ("Non reconnus / ignorés", "unsupported"),
            ("Doublons", "duplicate"),
            ("Écartés du bilan", "ignored"),
        ]:
            self.status.addItem(label, value)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Chercher un fichier ou un lecteur…")
        self.search.setClearButtonEnabled(True)
        row.addWidget(self.status)
        row.addWidget(self.search, 1)
        layout.addLayout(row)
        self.preview = QPushButton("Voir le fichier")
        self.preview.clicked.connect(self.show_preview)
        self.analyse_button = QPushButton("Relancer avec un lecteur…")
        self.analyse_button.clicked.connect(self.analyse_with_reader)
        self.copy_button = QPushButton("Copier les non traités…")
        self.copy_button.clicked.connect(self.copy_unprocessed)
        self.export_button = QPushButton("Exporter la liste…")
        self.export_button.clicked.connect(self.export_list)
        self.ignore_button = QPushButton("Écarter du bilan")
        self.ignore_button.clicked.connect(self.toggle_ignored)
        self.remove_button = QPushButton("Supprimer…")
        self.remove_button.clicked.connect(self.remove_current)
        self.open_folder = QPushButton("Ouvrir les résultats")
        self.open_folder.clicked.connect(self.open_results)
        actions_row = QWidget()
        buttons = FlowLayout(actions_row)
        # A flow layout, so six actions wrap instead of forcing the window wider than
        # the 1024-pixel screens the desktop checks run on.
        for button in (
            self.preview,
            self.analyse_button,
            self.copy_button,
            self.export_button,
            self.ignore_button,
            self.remove_button,
            self.open_folder,
        ):
            buttons.addWidget(button)
        layout.addWidget(actions_row)
        complete = QPushButton("Bilan complet")
        complete.clicked.connect(lambda: self.details.setPlainText(self.toPlainText()))
        history = QPushButton("Historique…")
        history.setToolTip(
            "Fichier par fichier : ce qui a été importé, écarté, refusé, et pourquoi."
        )
        history.clicked.connect(self.show_history)
        tail = QHBoxLayout()
        tail.addWidget(complete)
        tail.addWidget(history)
        tail.addStretch()
        layout.addLayout(tail)
        self.splitter = QSplitter(Qt.Vertical)
        self.table = QTableView()
        self.model = OutcomeModel(self)
        self.proxy = OutcomeFilter(self)
        self.proxy.setSourceModel(self.model)
        self.table.setModel(self.proxy)
        # Open in acquisition order. Eagerly sorting every file's translated
        # status before the analyst even looks at the list is especially costly
        # on large receipts. A header click still requests ordinary Qt sorting.
        self.table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.setColumnWidth(0, 190)
        self.table.setColumnWidth(1, 330)
        self.table.setColumnWidth(2, 130)
        self.table.setColumnWidth(3, 230)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.details = QTextBrowser()
        self.details.setOpenExternalLinks(False)
        self.splitter.addWidget(self.table)
        self.splitter.addWidget(self.details)
        self.splitter.setSizes([380, 160])
        layout.addWidget(self.splitter, 1)
        self.status.currentIndexChanged.connect(self.filter)
        self.search.textChanged.connect(self.filter)
        self.table.selectionModel().currentChanged.connect(self.show_entry)
        self.table.doubleClicked.connect(lambda *_: self.show_preview())
        self.refresh_buttons()

    def summary_text(self):
        counts = Counter(signature[3] for signature in self._row_signatures)
        # The template is translated before formatting, so the English entry can
        # be found: a formatted string never matches a table entry.
        head = translate(
            "{} fichiers · {} réussis · {} à vérifier · {} erreurs/interrompus · "
            "{} non reconnus/ignorés · {} doublons · {} autres/compagnons · {} écartés"
        ).format(
            len(self.model.entries),
            counts["complete"],
            counts["warnings"],
            counts["errors"],
            counts["unsupported"],
            counts["duplicate"],
            counts["other"],
            counts["ignored"],
        )
        sources = self.report.get("sources") or [self.report.get("source", "")]
        origin = (
            list(sources)[0] if len(sources) == 1 else translate("{} sources").format(len(sources))
        )
        tail = translate("Import : {} · {} analyses · Source : {}").format(
            translate(STATUSES.get(self.report["status"], self.report["status"])),
            len(self.report.get("documents", [])),
            origin,
        )
        verification = self.report.get("verification")
        if verification:
            # The number a reader needs is the one that could be wrong.
            tail += "\n" + translate("Vérification : {} analyses contrôlées · {} en échec").format(
                verification.get("checked", 0), verification.get("broken", 0)
            )
        if self.report.get("journal_error"):
            tail += "\n" + translate("Journal incomplet : {}").format(self.report["journal_error"])
        return head + "\n" + tail

    def show_progress(self, report):
        """The counters of a running import, or nothing when there is nothing to watch."""
        state = (report or {}).get("progress") or {}
        running = (report or {}).get("status") in ("running", "pending") and not state.get(
            "finished"
        )
        self.progress_widget.setVisible(bool(running))
        if not running:
            return
        percent = float(state.get("percent") or 0)
        self.progress_bar.setValue(int(max(0.0, min(100.0, percent)) * 10))
        parts = [
            translate("{} / {} fichiers").format(state.get("done", 0), state.get("total", 0)),
            translate("en cours : {}").format(state.get("current") or translate("inventaire")),
        ]
        if int(state.get("rows") or 0) > 0:
            parts.append(
                translate("lignes : {}").format(
                    f"{int(state.get('rows') or 0):,}".replace(",", " ")
                )
            )
        if state.get("remaining"):
            parts.append(translate("reste ≈ {}").format(elapsed_text(state["remaining"])))
        parts.append(f"{percent:.1f} %")
        self.progress_text.setText(" · ".join(parts))

    def set_report(self, report, text):
        self.report = report
        self._text = text
        self.show_progress(report)
        self.model.beginResetModel()
        self.model.entries = list(report.get("files", [])) if report else []
        self._row_signatures = [row_signature(entry) for entry in self.model.entries]
        self.model.endResetModel()
        self.open_folder.setEnabled(report is not None)
        self.copy_button.setEnabled(report is not None)
        self.export_button.setEnabled(report is not None)
        self.refresh_buttons()
        if report:
            self.summary.setText(self.summary_text())
        else:
            self.summary.setText(
                "Aucune collecte ouverte. Importez un dossier ou reprenez une collecte existante."
            )
        self.details.setPlainText(
            translate(
                "Sélectionnez un fichier pour lire ses avertissements, sa provenance et ses sorties. "
                "« Voir le fichier » affiche un aperçu de son contenu, sans jamais modifier la preuve."
            )
            if report
            else self.toPlainText()
        )
        self.filter()

    def refresh(self, report, text):
        """A collection that is still running: rows appear, states change.

        A reset at every file would drop the selection and the scroll position on
        every tick, so rows are only appended and the cells already shown are the
        only ones repainted.
        """
        self.show_progress(report)
        self.report = report
        self._text = text
        entries = list(report.get("files", [])) if report else []
        model = self.model
        shown = model.entries
        signatures = [row_signature(entry) for entry in entries]
        previous = self._row_signatures
        self._row_signatures = signatures
        if len(entries) < len(shown) or any(
            signatures[index][0] != previous[index][0] for index in range(len(shown))
        ):
            model.beginResetModel()
            model.entries = entries
            model.endResetModel()
        else:
            if len(entries) > len(shown):
                model.beginInsertRows(QModelIndex(), len(shown), len(entries) - 1)
                model.entries = entries
                model.endInsertRows()
            else:
                model.entries = entries
            # Notify only changed existing rows; the dynamic proxy will update
            # those rows' sort/filter positions, including during an append.
            changes = []
            for index, old in enumerate(previous):
                if signatures[index] != old:
                    if changes and changes[-1][1] == index - 1:
                        changes[-1] = (changes[-1][0], index)
                    else:
                        changes.append((index, index))
            # A large batch of scattered changes is cheaper to announce once.
            if len(changes) > 128:
                changes = [(changes[0][0], changes[-1][1])]
            for first, last in changes:
                model.dataChanged.emit(
                    model.index(first, 0), model.index(last, model.columnCount() - 1)
                )
        self.open_folder.setEnabled(True)
        self.copy_button.setEnabled(True)
        self.export_button.setEnabled(True)
        self.summary.setText(self.summary_text())
        self.refresh_buttons()
        return True

    def filter(self, *_):
        self.proxy.status = self.status.currentData()
        self.proxy.query = self.search.text().strip().casefold()
        self.proxy.invalidate()

    def current_entry(self):
        current = self.table.currentIndex()
        if not current.isValid():
            return None
        return self.model.entries[self.proxy.mapToSource(current).row()]

    def show_history(self):
        """The whole import, one row per file, with a way to try the refusals again."""
        if not self.report:
            return
        from fireblade.ui.import_history import ImportHistoryDialog

        dialog = ImportHistoryDialog(
            self.report,
            on_retry=None if self.read_only else self.retry_paths,
            parent=self,
        )
        dialog.exec()
        dialog.deleteLater()

    def retry_paths(self, paths, reader):
        """Hand the ticked files to the window, one reader for all of them."""
        if self.read_only:
            return
        if callable(self.on_retry):
            self.on_retry(paths, reader)
        elif callable(self.on_analyse):
            for path in paths:
                self.on_analyse(path, reader)

    def set_read_only(self, value):
        self.read_only = bool(value)
        self.refresh_buttons()

    def refresh_buttons(self):
        entry = self.current_entry()
        usable = entry is not None and entry.get("status") != "deleted"
        self.preview.setEnabled(usable)
        editable = usable and not self.read_only
        self.analyse_button.setEnabled(editable and callable(self.on_analyse))
        self.ignore_button.setEnabled(editable)
        self.remove_button.setEnabled(editable)
        self.ignore_button.setText(
            "Réintégrer au bilan" if entry and entry.get("ignored") else "Écarter du bilan"
        )

    def notify(self):
        if callable(self.on_changed):
            self.on_changed()

    def update_current_outcome(self):
        row = self.proxy.mapToSource(self.table.currentIndex()).row()
        if row >= 0:
            self._row_signatures[row] = row_signature(self.model.entries[row])
            self.model.dataChanged.emit(
                self.model.index(row, 0), self.model.index(row, self.model.columnCount() - 1)
            )
            self.summary.setText(self.summary_text())
        self.details.clear()
        self.show_entry(self.table.currentIndex())
        self.notify()

    def show_entry(self, current, *_):
        self.refresh_buttons()
        if not current.isValid():
            return
        entry = self.model.entries[self.proxy.mapToSource(current).row()]
        lines = [
            str(entry.get("path", "")),
            "État : " + STATUSES.get(entry["status"], entry["status"]),
        ]
        if entry.get("ignored"):
            lines += ["Écarté du bilan : décision de l'analyste, le fichier reste décrit ici."]
        if entry.get("sha256"):
            lines += ["SHA-256 : " + entry["sha256"]]
        if entry.get("error"):
            lines += [entry["error"]]
        for run in entry.get("runs", []):
            lines += [
                "",
                run["tool"] + " : " + STATUSES.get(run["status"], run["status"]),
                run.get("error", ""),
            ]
            lines += run.get("warnings", [])
            for member in run.get("linux_logs", run.get("catscale", {})).get("members", []):
                if member["status"] in ("error", "unsupported", "skipped"):
                    lines += [
                        member["status"] + " · " + member["path"] + " : " + member.get("reason", "")
                    ]
            for output in run.get("outputs", []):
                lines += ["Sortie : " + str(output.get("csv", ""))]
        self.details.setPlainText("\n".join(lines))

    def show_preview(self):
        entry = self.current_entry()
        if not entry:
            return
        self.details.setPlainText(
            str(entry.get("path", "")) + "\n\n" + preview_text(entry.get("path", ""))
        )

    def analyse_with_reader(self):
        """Ask how to read this file, then hand the decision to the collection."""
        entry = self.current_entry()
        if self.read_only or not entry or not callable(self.on_analyse):
            return
        dialog = ReaderDialog(entry.get("path", ""), self)
        accepted = dialog.exec()
        reader = dialog.reader()
        dialog.deleteLater()
        if accepted != QDialog.DialogCode.Accepted:
            return
        self.on_analyse(str(entry.get("path", "")), reader)

    def copy_unprocessed(self):
        if not self.report:
            return
        pending = [
            e
            for e in self.model.entries
            if outcome(e) in ("unsupported", "errors") or e.get("status") == "no_output"
        ]
        if not pending:
            QMessageBox.information(self, "Rien à copier", "Tous les fichiers ont été traités.")
            return
        destination = QFileDialog.getExistingDirectory(
            self, "Dossier de destination des fichiers non traités"
        )
        if not destination:
            return
        result = actions.copy_unprocessed(pending, destination, self.report.get("source"))
        QMessageBox.information(
            self,
            "Copie terminée",
            translate("{} fichiers copiés, {} déjà présents, {} échecs.\n\nDossier : {}").format(
                len(result["copied"]),
                len(result["skipped"]),
                len(result["failed"]),
                result["destination"],
            ),
        )
        if result["failed"]:
            self.details.setPlainText(
                "\n".join(f"{path} : {reason}" for path, reason in result["failed"])
            )

    def export_list(self):
        if not self.report:
            return
        target, _ = QFileDialog.getSaveFileName(
            self, "Exporter la liste des fichiers", "bilan-import.csv", "CSV (*.csv)"
        )
        if not target or (callable(self.on_export) and not self.on_export(target)):
            return
        visible = [
            self.model.entries[self.proxy.mapToSource(self.proxy.index(row, 0)).row()]
            for row in range(self.proxy.rowCount())
        ]
        try:
            actions.export_rows(visible, target, translate)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, translate("Export impossible"), str(exc))
            return
        QMessageBox.information(self, "Liste exportée", target)

    def toggle_ignored(self):
        entry = self.current_entry()
        if self.read_only or not entry:
            return
        actions.set_ignored(entry, not entry.get("ignored"))
        self.update_current_outcome()

    def remove_current(self):
        entry = self.current_entry()
        if self.read_only or not entry:
            return
        path = str(entry.get("path", ""))
        answer = QMessageBox.warning(
            self,
            translate("Supprimer le fichier ?"),
            translate(
                "%s\n\nLe fichier sera supprimé du disque. Son empreinte SHA-256 restera dans le bilan, et la "
                "suppression est refusée si le fichier a changé depuis la collecte.\n\nContinuer ?"
            )
            % path,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            record = actions.remove_source(entry)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, translate("Suppression impossible"), translate(str(error)))
            return
        entry.update(record)
        self.update_current_outcome()

    def open_results(self):
        if self.report:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self.report["output"]))))

    def toPlainText(self):
        return self._text() if callable(self._text) else self._text

    def setPlainText(self, text):
        self._text = text
        self.details.setPlainText(text)
