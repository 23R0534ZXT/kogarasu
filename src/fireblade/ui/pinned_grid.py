"""Pinned views share one paged model and selection; no duplicated data rows."""

from contextlib import ExitStack, nullcontext

from PySide6.QtCore import QModelIndex, Qt, QTimer
from PySide6.QtWidgets import QFrame, QHeaderView, QTreeView

from fireblade.ui.grid import GridDelegate


class PinnedTree(QTreeView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.pinned, self.right_pinned = [], []
        self._syncing = False
        self._positioning = False
        self._widths = {}
        self._panel_columns = {}
        from fireblade.ui.row_heights import RowHeights

        self.row_heights = RowHeights(self)
        self.setHorizontalScrollMode(QTreeView.ScrollPerPixel)
        self.frozen = self.make_panel()
        self.right_frozen = self.make_panel()
        self.right_frozen.setRootIsDecorated(False)
        self.right_frozen.setItemsExpandable(False)
        self.right_frozen.setIndentation(0)
        self.right_frozen.setTreePosition(0)
        self.header().sectionResized.connect(self.columns_changed)

    def setHeader(self, header):
        super().setHeader(header)
        header.sectionResized.connect(self.columns_changed)

    def columns_changed(self, *_):
        if self._syncing:
            return
        self.position_pins()
        self.row_heights.schedule()

    def setColumnHidden(self, column, hidden):
        super().setColumnHidden(column, hidden)
        if hasattr(self, "row_heights") and not self._syncing:
            self.row_heights.schedule()

    @property
    def frozen_views(self):
        return self.frozen, self.right_frozen

    @property
    def all_pinned(self):
        return self.pinned + self.right_pinned

    def frozen_for(self, column):
        return (
            self.right_frozen
            if column in self.right_pinned
            else self.frozen
            if column in self.pinned
            else self
        )

    def make_panel(self):
        panel = QTreeView(self)
        panel._pinned_tree = self
        from fireblade.ui.grouping import GroupHeader

        panel.setHeader(GroupHeader(panel))
        panel.hide()
        panel.setFrameShape(QFrame.NoFrame)
        panel.setStyleSheet("QTreeView { border: 0; }")
        panel.setItemDelegate(GridDelegate(panel))
        panel.setUniformRowHeights(True)
        panel.setAlternatingRowColors(True)
        panel.setSelectionBehavior(QTreeView.SelectRows)
        panel.setSelectionMode(QTreeView.ExtendedSelection)
        panel.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        panel.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        panel.header().setSectionResizeMode(QHeaderView.Interactive)
        panel.header().setStretchLastSection(False)
        panel.setFocusProxy(self)
        panel.setIndentation(16)
        self.verticalScrollBar().valueChanged.connect(panel.verticalScrollBar().setValue)
        panel.verticalScrollBar().valueChanged.connect(self.verticalScrollBar().setValue)
        self.expanded.connect(lambda index, p=panel: p.setExpanded(index, True))
        self.collapsed.connect(lambda index, p=panel: p.setExpanded(index, False))
        panel.expanded.connect(lambda index: self.setExpanded(index, True))
        panel.collapsed.connect(lambda index: self.setExpanded(index, False))
        panel.header().sectionResized.connect(self.pin_resized)
        return panel

    def setModel(self, model):
        self._panel_columns.clear()
        if hasattr(self, "frozen"):
            for panel in self.frozen_views:
                panel.setModel(model)
        super().setModel(model)
        if model is not None:
            for panel in self.frozen_views:
                panel.setSelectionModel(self.selectionModel())
            model.modelReset.connect(lambda: QTimer.singleShot(0, self.position_pins))
            model.modelReset.connect(self.row_heights.schedule)
        self.set_pins([])

    def set_pins(self, columns, right_columns=()):
        self._syncing = True
        try:
            with ExitStack() as stack:
                # Moving/hiding many sections may emit a geometry signal for each
                # section. Place the virtual header controls only after the batch.
                for grid in (self, *self.frozen_views):
                    stack.enter_context(getattr(grid.header(), "batch_controls", nullcontext)())
                old = set(self.all_pinned)
                self.pinned = list(dict.fromkeys(columns))
                self.right_pinned = [
                    c for c in dict.fromkeys(right_columns) if c not in self.pinned
                ]
                for column in old - set(self.all_pinned):
                    super().setColumnHidden(column, False)
                    if column in self._widths:
                        self.setColumnWidth(column, self._widths[column])
                for panel, pinned in (
                    (self.frozen, self.pinned),
                    (self.right_frozen, self.right_pinned),
                ):
                    if self.model() is not None and pinned:
                        wanted = set(pinned)
                        previous = self._panel_columns.get(panel)
                        changes = (
                            range(self.model().columnCount())
                            if previous is None
                            else previous.symmetric_difference(wanted)
                        )
                        for column in changes:
                            hidden = column not in wanted
                            if panel.isColumnHidden(column) != hidden:
                                panel.setColumnHidden(column, hidden)
                        self._panel_columns[panel] = wanted
                        for position, column in enumerate(pinned):
                            width = self._widths.get(column) or self.columnWidth(column) or 150
                            self._widths[column] = width
                            if panel.columnWidth(column) != width:
                                panel.setColumnWidth(column, width)
                            visual = panel.header().visualIndex(column)
                            if visual != position:
                                panel.header().moveSection(visual, position)
                            if not self.isColumnHidden(column):
                                super().setColumnHidden(column, True)
                    # Do not iterate all columns of a frozen panel that is hidden.
                    panel.setVisible(bool(pinned) and self.model() is not None)
        finally:
            self._syncing = False
        self.position_pins()
        self.row_heights.schedule()
        for panel in self.frozen_views:
            panel.doItemsLayout()
            panel.viewport().update()

    def reset_columns(self):
        """Restore the initial logical order and widths without per-section UI work."""
        header = self.header()
        self._syncing = True
        try:
            with getattr(header, "batch_controls", nullcontext)():
                header.setDefaultSectionSize(150)
                for column in range(header.count()):
                    if self.isColumnHidden(column):
                        super().setColumnHidden(column, False)
                    visual = header.visualIndex(column)
                    if visual != column:
                        header.moveSection(visual, column)
                    width = 90 if column == 0 else 150
                    if self.columnWidth(column) != width:
                        self.setColumnWidth(column, width)
        finally:
            self._syncing = False
        self.position_pins()
        self.row_heights.schedule()

    def pin_resized(self, column, _old, width):
        if not self._syncing and column in self.all_pinned and width > 0:
            self._widths[column] = width
            self.position_pins()
            self.row_heights.schedule()

    def position_pins(self):
        if self._syncing or self._positioning:
            return
        self._positioning = True
        try:
            left = sum(self.frozen.columnWidth(c) for c in self.pinned) if self.model() else 0
            right = (
                sum(self.right_frozen.columnWidth(c) for c in self.right_pinned)
                if self.model()
                else 0
            )
            # Keep the center usable when fields are wide or the window is narrow.
            budget = max(0, self.width() - 100 - self.verticalScrollBar().sizeHint().width())
            total = left + right
            if total > budget:
                left = round(budget * left / total)
                right = budget - left
            self.setViewportMargins(left, self.header().height(), right, 0)
            frame = self.frameWidth()
            height = self.viewport().height() + self.header().height()
            self.header().setGeometry(
                self.viewport().x(), frame, self.viewport().width(), self.header().height()
            )
            self.frozen.setGeometry(frame, frame, left, height)
            self.right_frozen.setGeometry(
                self.viewport().geometry().right() + 1, frame, right, height
            )
            self.horizontalScrollBar().setPageStep(self.viewport().width())
            self.horizontalScrollBar().setRange(
                0, max(0, self.header().length() - self.viewport().width())
            )
            for panel in self.frozen_views:
                panel.header().setFixedHeight(self.header().height())
                panel.raise_()
        finally:
            self._positioning = False

    def span_group_rows(self):
        """A group row must read across the grid, not inside the row-id column."""
        model = self.model()
        if model is None or not hasattr(model, "node"):
            return
        stack = [QModelIndex()]
        while stack:
            parent = stack.pop()
            for row in range(model.rowCount(parent)):
                index = model.index(row, 0, parent)
                node = model.node(index)
                spanned = bool(getattr(node, "group", False))
                if bool(self.isFirstColumnSpanned(row, parent)) != spanned:
                    self.setFirstColumnSpanned(row, parent, spanned)
                if model.hasChildren(index):
                    stack.append(index)

    def updateGeometries(self):
        if getattr(self, "_positioning", False):
            return
        super().updateGeometries()
        if not getattr(self, "_spanning", False):
            self._spanning = True
            try:
                self.span_group_rows()
            except Exception:
                # A painting pass must never break because a row changed under it.
                pass
            finally:
                self._spanning = False
        if hasattr(self, "right_frozen"):
            self.position_pins()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.position_pins()
