"""Navigate small analysis snapshots without opening inactive databases."""

from pathlib import Path, PurePosixPath

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fireblade.core.artifact_names import friendly_label, unique_labels
from fireblade.core.i18n import translate
from fireblade.core.models import analysis_label


class AnalysisNavigator(QWidget):
    activated = Signal(int)
    reopened = Signal(str)
    close_requested = Signal()
    grouping_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.signature = None
        self.family_cache = {}
        self._open_items = {}
        self._item_count = 0
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self.filter)
        self.setMinimumWidth(140)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 4, 0)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("Artefacts"), 1)
        close = QToolButton()
        close.setText("×")
        close.setToolTip("Masquer la navigation ; la retrouver dans Affichage.")
        close.clicked.connect(self.close_requested.emit)
        heading.addWidget(close)
        layout.addLayout(heading)
        self.grouping = QComboBox()
        for label, value in [
            ("Par artefact", "families"),
            ("Par dossier source", "folders"),
            ("Liste simple", "flat"),
        ]:
            self.grouping.addItem(label, value)
        self.grouping.currentIndexChanged.connect(
            lambda _: self.grouping_changed.emit(self.grouping.currentData())
        )
        layout.addWidget(self.grouping)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filtrer les noms d’artefacts…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.queue_filter)
        layout.addWidget(self.search)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setUniformRowHeights(True)
        self.tree.itemActivated.connect(self.activate)
        self.tree.itemClicked.connect(self.activate)
        layout.addWidget(self.tree)

    @staticmethod
    def _title(snapshot, labels, short):
        """A parser CSV by its artefact, evidence by its friendly name.

        `amcache.csv` is a parser's word for Amcache; `Security.evtx` is already the
        right name, and the friendly form ("Event logs · Security") says more.
        """
        full = labels.get(snapshot.path)
        if full:
            return full
        source = str(snapshot.source_info.get("path", ""))
        friendly = short.get(source)
        suffix = Path(source).suffix.casefold()
        if suffix in (".csv", ".tsv", ".jsonl"):
            return analysis_label(snapshot.source_info) or friendly or ""
        return friendly or analysis_label(snapshot.source_info) or ""

    def _leaf(self, title, index, tip, closed_paths, snapshot):
        """One analysis under its family, marked and greyed out when its tab was closed."""
        closed = snapshot.path in closed_paths
        if closed:
            title = title + " · " + translate("onglet fermé")
        leaf = QTreeWidgetItem([title])
        if closed:
            leaf.setData(0, Qt.UserRole + 2, "closed")
            leaf.setData(0, Qt.UserRole + 3, snapshot.path)
            leaf.setForeground(0, QBrush(QColor(145, 145, 145)))
            leaf.setToolTip(0, tip + "\n" + translate("Onglet fermé — double-clic pour rouvrir."))
        else:
            leaf.setData(0, Qt.UserRole, index)
            leaf.setToolTip(0, tip)
            self._open_items[index] = leaf
        return leaf

    def activate(self, item, *_):
        if item.data(0, Qt.UserRole + 2) == "closed":
            path = item.data(0, Qt.UserRole + 3)
            if path:
                self.reopened.emit(str(path))
            return
        index = item.data(0, Qt.UserRole)
        if index is not None:
            self.activated.emit(index)

    def refresh(
        self,
        documents,
        active,
        collections,
        labels=None,
        origins=None,
        grouping="families",
        closed=(),
    ):
        """The tree of the case: open analyses, and the ones whose tab was closed.

        A closed analysis stays in the case — its database is on disk and the tree is how
        an analyst finds it again. Dual-clicking one reopens its tab instead of switching
        to a tab that no longer exists.
        """
        closed = tuple(closed)
        closed_paths = {snapshot.path for snapshot in closed}
        opened = list(documents)
        documents = opened + list(closed)
        blocked = self.grouping.blockSignals(True)
        self.grouping.setCurrentIndex(self.grouping.findData(grouping))
        self.grouping.blockSignals(blocked)
        labels = labels or {}
        origins = origins or {}
        signature = (
            tuple((d.path, d.source_info["path"]) for d in documents),
            tuple((c["path"], c["name"]) for c in collections),
            tuple(labels.get(d.path, "") for d in documents),
            grouping,
            tuple((d.path, str(origins.get(d.path, {}))) for d in documents),
            tuple(d.path for d in closed),
        )
        if signature != self.signature:
            expanded = {self.key(item): item.isExpanded() for item in self.items()}
            self.family_cache = {
                d.path: self.family_cache[d.path] for d in documents if d.path in self.family_cache
            }
            self.tree.setUpdatesEnabled(False)
            try:
                self.tree.clear()
                self._open_items.clear()
                roots, families, folders = {}, {}, {}
                buckets = {}
                profile_shapes = {}
                owners = {Path(c["path"]): (i, c) for i, c in enumerate(collections)}
                self._item_count = len(documents)
                for owner in collections:
                    root_key = owner["path"]
                    roots[root_key] = QTreeWidgetItem([collection_title(owner)])
                    roots[root_key].setData(0, Qt.UserRole + 1, root_key)
                    roots[root_key].setToolTip(0, root_key)
                numbered = {}
                for item in roots.values():
                    text = item.text(0)
                    numbered[text] = numbered.get(text, 0) + 1
                    if numbered[text] > 1:
                        item.setText(0, f"{text} ({numbered[text]})")
                # What each analysis is, rather than the folder it was saved under.
                short = unique_labels(
                    [snapshot.source_info.get("path", "") for snapshot in documents]
                )
                for index, snapshot in enumerate(documents):
                    owner = min(
                        (
                            owners[parent]
                            for parent in Path(snapshot.path).parents
                            if parent in owners
                        ),
                        default=(None, None),
                        key=lambda pair: pair[0],
                    )[1]
                    root_key = owner["path"] if owner else ""
                    if root_key not in roots:
                        roots[root_key] = QTreeWidgetItem()
                        if owner:
                            roots[root_key].setText(0, collection_title(owner))
                        else:
                            from fireblade.ui.language import set_item_label

                            set_item_label(roots[root_key], "Analyses hors collecte", 0)
                        roots[root_key].setData(0, Qt.UserRole + 1, root_key)
                        roots[root_key].setToolTip(0, root_key)
                    source = Path(snapshot.source_info["path"])
                    if snapshot.path not in self.family_cache:
                        self.family_cache[snapshot.path] = artifact_family(
                            snapshot.source_info, source, profile_shapes
                        )
                    family = (
                        "Détection Hayabusa"
                        if "hayabusa" in source.stem.casefold()
                        else "Contexte EVTX"
                        if source.stem == "Contexte EVTX"
                        else self.family_cache[snapshot.path]
                    )
                    origin = origins.get(snapshot.path)
                    if origin and origin.get("artifact"):
                        family = origin["artifact"]
                    if grouping == "flat" or grouping == "folders" and origin:
                        parent = roots[root_key]
                        if grouping == "folders" and origin:
                            relative = PurePosixPath(origin.get("relative", "").replace("\\", "/"))
                            components = [origin.get("partition", "Volume"), *relative.parent.parts]
                            key = root_key
                            for component in components:
                                key += "|" + component
                                if key not in folders:
                                    folder = QTreeWidgetItem(parent, [component])
                                    folder.setData(0, Qt.UserRole + 1, key)
                                    folders[key] = folder
                                parent = folders[key]
                            # The folders above already spell the path out; the leaf
                            # keeps the file name, or the label when the origin has none.
                            title = (
                                (
                                    relative.name
                                    or PurePosixPath(analysis_label(snapshot.source_info)).name
                                )
                                + " · "
                                + family
                            )
                        else:
                            title = self._title(snapshot, labels, short)
                        buckets.setdefault(parent, []).append(
                            self._leaf(
                                title,
                                index,
                                (origin or {}).get("source", str(source)) + "\n" + snapshot.path,
                                closed_paths,
                                snapshot,
                            )
                        )
                        continue
                    family_key = (root_key, family)
                    families.setdefault(family_key, []).append((index, snapshot, source))
                for (root_key, family), members in families.items():
                    parent = roots[root_key]
                    if grouping == "families":
                        parent = QTreeWidgetItem(parent, [f"{family} ({len(members)})"])
                        parent.setData(0, Qt.UserRole + 1, root_key + "|" + family)
                    for index, snapshot, source in members:
                        title = self._title(snapshot, labels, short)
                        buckets.setdefault(parent, []).append(
                            self._leaf(
                                title,
                                index,
                                str(snapshot.source_info.get("path", "")) + "\n" + snapshot.path,
                                closed_paths,
                                snapshot,
                            )
                        )
                # Build leaves off-tree and append them per branch. Inserting each
                # individual item into a live model sends thousands of Qt updates.
                for parent, leaves in buckets.items():
                    parent.addChildren(leaves)
                self.tree.addTopLevelItems(list(roots.values()))
                for item in self.items():
                    if item.childCount():
                        default = self._item_count <= 1000 or item.parent() is None
                        item.setExpanded(expanded.get(self.key(item), default))
                self.signature = signature
                if self.search.text().strip():
                    self.filter()
            finally:
                self.tree.setUpdatesEnabled(True)
        self.select_active(active)

    def select_active(self, active):
        item = self._open_items.get(active)
        if item is not None:
            previous = self.tree.blockSignals(True)
            if not item.isHidden():
                parent = item.parent()
                while parent is not None:
                    parent.setExpanded(True)
                    parent = parent.parent()
            self.tree.setCurrentItem(item)
            self.tree.blockSignals(previous)

    def items(self):
        pending = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while pending:
            item = pending.pop()
            yield item
            pending.extend(item.child(i) for i in range(item.childCount()))

    @staticmethod
    def key(item):
        return item.data(0, Qt.UserRole + 1)

    def queue_filter(self, *_):
        if self._item_count > 1000:
            self._search_timer.start()
        else:
            self.filter()

    def filter(self, *_):
        self._search_timer.stop()
        query = self.search.text().casefold().strip()

        def visit(item, parent_matches=False):
            matches = parent_matches or query in item.text(0).casefold()
            child_visible = False
            for index in range(item.childCount()):
                child_visible = visit(item.child(index), matches) or child_visible
            visible = matches or child_visible
            if item.isHidden() == visible:
                item.setHidden(not visible)
            if query and item.childCount() and visible:
                item.setExpanded(True)
            return visible

        for i in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(i))


def collection_title(owner):
    """A collection is named after its evidence, not after its saved path.

    Names recorded before this rule ("Folder: C:\\...") are shortened when shown, so
    an existing case reads like a new one; the full path stays in the tooltip.
    """
    name = str((owner or {}).get("name", ""))
    for prefix in ("Dossier : ", "Folder: "):
        if name.startswith(prefix):
            return friendly_label(name[len(prefix) :])
    return name


def artifact_family(info, source, profiles=None):
    from fireblade.core.profiles import detect_profile

    headers = tuple(info.get("headers", []))
    if not headers:
        profile = None
    elif profiles is None:
        profile = detect_profile(headers)
    else:
        # Profile matching loads the catalogue and custom profile signatures.
        # Thousands of EVTX/result grids usually share just a few schemas.
        if headers not in profiles:
            profiles[headers] = detect_profile(headers)
        profile = profiles[headers]
    if profile is not None:
        return profile.name
    import re

    stem = re.sub(r"^\d{8,14}[_ -]*", "", source.stem)
    for family, needles in [
        ("Journaux Windows", ("evtx", "eventlog")),
        ("Registre", ("registry", "regcmd", "system", "software", "ntuser")),
        ("Système de fichiers", ("mft", "usn", "file", "recycle")),
        ("Exécution", ("prefetch", "amcache", "shimcache", "appcompat", "pecmd")),
        ("Navigateurs", ("webcache", "chrome", "firefox", "history")),
        ("Journaux Linux", ("linux", "syslog", "auth.log", "journal")),
    ]:
        if any(word in stem.casefold() for word in needles):
            return family
    return stem or "Autres artefacts"
