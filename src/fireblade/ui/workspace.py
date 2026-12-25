"""Tabs hold small snapshots. Only the active tab owns a DuckDB connection."""

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFileDialog, QSplitter, QVBoxLayout, QWidget

from fireblade.core.engine import Case
from fireblade.core.models import analysis_tab_labels
from fireblade.core.sessions import read_session, write_session
from fireblade.ui.workspace_tabs import WorkspaceTabs


class WorkspaceMixin:
    # A large receipt is a metadata workspace, not a queue of database opens.
    # Small sessions retain the original whole-session validation; larger ones
    # validate each inactive analysis on access. Explicit recovery can still
    # request full validation before replacing its saved session.
    EAGER_SESSION_LIMIT = 64

    def setup_workspace(self):
        self.documents, self.active_document = [], -1
        self.closed_documents = []
        self._analysis_labels = {}
        content = self.takeCentralWidget()
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.tabs = WorkspaceTabs()
        self.tabs.setExpanding(False)
        self.tabs.setTabsClosable(True)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.currentChanged.connect(self.switch_document)
        self.tabs.tabCloseRequested.connect(self.close_document)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        body_layout.addWidget(self.tabs)
        body_layout.addWidget(content)
        from fireblade.ui.navigation import AnalysisNavigator

        self.navigator = AnalysisNavigator()
        self.navigator.activated.connect(self.switch_document)
        self.navigator.reopened.connect(self.reopen_closed_analysis)
        self.navigator.grouping_changed.connect(
            lambda value: self.set_navigation_option("navigation_grouping", value)
        )
        self.workspace_splitter = QSplitter(Qt.Horizontal)
        self.workspace_splitter.addWidget(self.navigator)
        self.workspace_splitter.addWidget(body)
        self.workspace_splitter.setStretchFactor(1, 1)
        self.workspace_splitter.setSizes([210, 1000])
        layout.addWidget(self.workspace_splitter)
        self.navigation_action = QAction("Navigation des analyses", self)
        self.navigation_action.setCheckable(True)
        self.navigation_action.setChecked(True)
        self.navigation_action.toggled.connect(lambda _: self.refresh_navigation())
        self.navigator.close_requested.connect(lambda: self.navigation_action.setChecked(False))
        view_menu = next(
            a.menu() for a in self.menuBar().actions() if a.text().replace("&", "") == "Affichage"
        )
        view_menu.addAction(self.navigation_action)
        self.setCentralWidget(wrapper)
        self.tabs.hide()
        self.refresh_navigation()

    def refresh_navigation(self):
        if not hasattr(self, "navigator"):
            return
        collections = list(getattr(self, "investigation_collections", []))
        current = getattr(self, "collection", None)
        if current and not any(c["path"] == str(current.output) for c in collections):
            collections.append(dict(path=str(current.output), name=current.root.name))
        current_report = self.collection_read_snapshot(current) if current else None
        contexts = current_report.get("contexts") if isinstance(current_report, dict) else None
        for context in contexts if isinstance(contexts, list) else []:
            if isinstance(context, dict) and isinstance(context.get("analysis"), str):
                self._analysis_labels[context["analysis"]] = (
                    str(context.get("rule", ""))[:120]
                    + " · ± "
                    + str(context.get("minutes", 0))
                    + " min"
                )
        origins = dict(getattr(self, "_analysis_origins", {}))
        # Read saved provenance only once per collection, never open inactive databases.
        cache = getattr(self, "_navigation_origin_cache", {})
        for item in collections:
            path = item["path"]
            if path not in cache:
                try:
                    report = Path(path) / "collection.json"
                    if current_report is not None and current and path == str(current.output):
                        data = current_report
                    elif report.is_file() and report.stat().st_size < 32 * 1024 * 1024:
                        data = json.loads(report.read_text(encoding="utf-8"))
                    else:
                        data = {}
                    if isinstance(data, dict):
                        documents = data.get("documents")
                        cache[path] = {
                            d["path"]: d["navigation"]
                            for d in (documents if isinstance(documents, list) else [])
                            if isinstance(d, dict)
                            and isinstance(d.get("path"), str)
                            and isinstance(d.get("navigation"), dict)
                        }
                    else:
                        cache[path] = {}
                except (OSError, ValueError, KeyError):
                    cache[path] = {}
            origins.update(cache.get(path, {}))
        origins.update(getattr(self, "_analysis_origins", {}))
        self._navigation_origin_cache = cache
        self.navigator.refresh(
            self.documents,
            self.active_document,
            collections,
            self._analysis_labels,
            origins,
            getattr(getattr(self, "preferences", None), "navigation_grouping", "folders"),
            self.closed_documents,
        )
        self.update_navigation_visibility()

    def update_navigation_visibility(self, *_):
        if not hasattr(self, "navigator"):
            return
        preview = getattr(self, "context_preview", None)
        compact = preview is not None and preview.isVisible() and self.width() < 1100
        self.navigator.setVisible(
            (
                bool(self.documents or self.closed_documents)
                or getattr(self, "disk_job", None) is not None
            )
            and self.navigation_action.isChecked()
            and not compact
        )

    def remember_active(self):
        snapshot = self.snapshot_analysis()
        if snapshot is not None and 0 <= self.active_document < len(self.documents):
            self.documents[self.active_document] = snapshot

    def sync_tabs(self):
        # Unique path suffix labels can be expensive for a large collection of
        # similarly named artifacts. A view switch only changes active state.
        signature = tuple(
            (
                item.path,
                item.source_info.get("path"),
                item.source_info.get("label"),
                item.source_info.get("artifact"),
                item.source_info.get("parser"),
            )
            for item in self.documents
        )
        if signature != getattr(self, "_tab_labels_signature", None):
            self._tab_labels = analysis_tab_labels(self.documents)
            self._tab_labels_signature = signature
        self.tabs.blockSignals(True)
        self.tabs.replace_documents(
            self._tab_labels,
            [s.path for s in self.documents],
            self.active_document,
        )
        self.tabs.setVisible(bool(self.documents))
        self.tabs.blockSignals(False)
        self.refresh_navigation()

    def track_case(self, document_index=None):
        snapshot = self.snapshot_analysis()
        if document_index is not None and 0 <= document_index < len(self.documents):
            previous = self.documents[document_index]
            if previous.path == snapshot.path and previous.source_info == snapshot.source_info:
                # A verified existing tab only changes its saved view and active
                # marker. Do not regenerate all labels, resolve every path, or
                # traverse thousands of unchanged navigation entries.
                self.documents[document_index] = snapshot
                self.active_document = document_index
                blocked = self.tabs.blockSignals(True)
                self.tabs.setCurrentIndex(document_index)
                self.tabs.blockSignals(blocked)
                self.navigator.select_active(document_index)
                return
        target = Path(snapshot.path).resolve()
        # All attach paths (file dialog, collection results, session restoration)
        # share the same open/closed identity invariant.
        self.closed_documents = [
            s for s in self.closed_documents if Path(s.path).resolve() != target
        ]
        index = next(
            (i for i, s in enumerate(self.documents) if Path(s.path).resolve() == target), -1
        )
        if index < 0:
            self.documents.append(snapshot)
            index = len(self.documents) - 1
        else:
            self.documents[index] = snapshot
        self.active_document = index
        self.sync_tabs()

    def switch_document(self, index):
        if not 0 <= index < len(self.documents):
            return
        snapshot = self.documents[index]
        if self.case and str(self.case.path) == snapshot.path and self.model:
            self.tabs.reveal(index)
            return
        if not self.can_open_file():
            self.sync_tabs()
            return
        try:
            candidate = self.prepare_snapshot(snapshot)
        except Exception as exc:
            self.sync_tabs()
            self.error(exc)
            return
        self.detach()
        self.attach(
            candidate,
            snapshot.view,
            snapshot.header_state,
            document_index=index,
            refresh_case_panels=False,
        )

    def close_document(self, index):
        if not 0 <= index < len(self.documents) or not self.can_open_file():
            return
        active_path = str(self.case.path) if self.case else None
        removing_active = self.documents[index].path == active_path
        if removing_active:
            self.detach()
        # A closed tab is not a deleted analysis: it stays in the case, listed by the
        # navigation tree, and one double-click brings it back.
        closed = self.documents[index]
        if not any(
            Path(item.path).resolve() == Path(closed.path).resolve()
            for item in self.closed_documents
        ):
            self.closed_documents.append(closed)
        del self.documents[index]
        self.active_document = next(
            (i for i, s in enumerate(self.documents) if s.path == active_path), -1
        )
        self.sync_tabs()
        if removing_active and self.documents:
            self.switch_document(min(index, len(self.documents) - 1))
        # The case remembers what was closed: reopening it must list the analysis again.
        if getattr(self, "active_investigation", None) is not None:
            self.persist_investigation()
        self.refresh_navigation()

    def reopen_closed_analysis(self, path):
        """Bring a closed analysis back as a tab, in its saved view."""
        if not self.can_open_file():
            return False
        target = Path(path).resolve()
        snapshot = next(
            (item for item in self.closed_documents if Path(item.path).resolve() == target), None
        )
        if snapshot is None:
            return False
        candidate = None
        try:
            # Leave the closed entry intact until the analysis has been validated
            # and attached. track_case performs the transition.
            candidate = self.prepare_snapshot(snapshot)
            self.detach()
            self.attach(candidate, snapshot.view, snapshot.header_state, auto_layout=False)
        except Exception as exc:
            if candidate is not None and candidate is not self.case:
                self.connection_work(candidate.close)
            self.error(exc)
            return False
        if getattr(self, "active_investigation", None) is not None:
            self.persist_investigation()
        self.refresh_navigation()
        self.statusBar().showMessage(f"Analyse réouverte : {Path(snapshot.path).name}")
        return True

    def next_document(self, direction=1):
        if self.documents:
            self.switch_document((self.active_document + direction) % len(self.documents))

    def save_session(self, path=None):
        if not self.can_open_file() or not (self.documents or self.closed_documents):
            return
        if not path and getattr(self, "active_investigation", None) is not None:
            return self.save_investigation()
        if not path:
            path, _ = QFileDialog.getSaveFileName(
                self,
                "Enregistrer la session",
                "enquete.fireblade-session",
                "Session Fireblade (*.fireblade-session)",
            )
        if not path:
            return
        if not self.export_destination_is_safe(path):
            return False
        self.remember_active()
        try:
            target = Path(path).resolve()
            write_session(target, self.documents, self.active_document, self.closed_documents)
            if getattr(self, "active_investigation", None) is not None:
                if not self.persist_investigation():
                    return False
            self.statusBar().showMessage(
                "Session enregistrée : onglets, vues et dispositions des colonnes"
            )
        except Exception as exc:
            self.error(exc)

    def validate_session(self, path, with_closed=False, *, eager=None):
        if with_closed:
            snapshots, active, closed = read_session(path, with_closed=True)
            self.validate_session_snapshots([*snapshots, *closed], eager=eager)
            return snapshots, active, closed
        snapshots, active = read_session(path)
        self.validate_session_snapshots(snapshots, eager=eager)
        return snapshots, active

    def open_verified_snapshot(self, snapshot):
        """Worker-side open; never create a replacement for an absent analysis."""
        if not Path(snapshot.path).is_file():
            raise FileNotFoundError(f"Analyse introuvable : {snapshot.path}")
        candidate = Case(snapshot.path, settings=self.settings)
        try:
            if not candidate.matches_source_info(snapshot.source_info):
                raise ValueError(f"Analyse remplacée : {snapshot.path}")
            candidate.validate_view(snapshot.view)
            return candidate
        except BaseException:
            candidate.close()
            raise

    def prepare_snapshot(self, snapshot):
        return self.connection_work(lambda: self.open_verified_snapshot(snapshot))

    @staticmethod
    def validate_snapshot_metadata(snapshots):
        """Check the metadata used by navigation without trusting its database."""
        for snapshot in snapshots:
            info = snapshot.source_info
            if (
                not isinstance(info, dict)
                or not isinstance(info.get("path"), str)
                or not isinstance(info.get("headers"), list)
                or any(not isinstance(header, str) for header in info["headers"])
            ):
                raise ValueError(f"Métadonnées d’analyse invalides : {snapshot.path}")

    def validate_session_snapshots(self, snapshots, *, eager=None):
        self.validate_snapshot_metadata(snapshots)
        if eager is None:
            eager = len(snapshots) <= self.EAGER_SESSION_LIMIT
        if not eager or not snapshots:
            return

        def verify_all():
            for snapshot in snapshots:
                if self.case and self.case.path == Path(snapshot.path):
                    if not self.case.matches_source_info(snapshot.source_info):
                        raise ValueError(f"Analyse remplacée : {snapshot.path}")
                    self.case.validate_view(snapshot.view)
                else:
                    candidate = self.open_verified_snapshot(snapshot)
                    candidate.close()

        # Even explicit full verification uses a single worker/event loop and
        # releases each inactive database before opening the next one.
        self.connection_work(verify_all, "Vérification des analyses…")

    def install_session_snapshots(self, snapshots, active, closed=None):
        if closed is None:
            # Collection refreshes install an updated open list; unrelated
            # closed tabs remain part of the current case.
            opened = {Path(item.path).resolve() for item in snapshots}
            closed = [
                item for item in self.closed_documents if Path(item.path).resolve() not in opened
            ]
        candidate = self.prepare_snapshot(snapshots[active]) if snapshots else None
        try:
            self.detach()
            if getattr(self, "timeline_panel", None):
                self.timeline_panel.reset_workspace()
            self.documents, self.active_document = list(snapshots), -1
            self.closed_documents = list(closed)
            self.sync_tabs()
            if candidate is not None:
                snapshot = snapshots[active]
                self.attach(
                    candidate,
                    snapshot.view,
                    snapshot.header_state,
                    auto_layout=False,
                    document_index=active,
                )
        except BaseException:
            if candidate is not None and self.case is not candidate:
                self.connection_work(candidate.close)
            raise

    def load_session(self, path=None):
        if not self.can_open_file():
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(
                self, "Ouvrir une session", "", "Session Fireblade (*.fireblade-session)"
            )
        if not path:
            return
        try:
            snapshots, active, closed = self.validate_session(path, with_closed=True)
            self.install_session_snapshots(snapshots, active, closed)
            return True
        except Exception as exc:
            self.error(exc)
            return False
