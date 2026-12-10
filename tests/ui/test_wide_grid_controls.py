"""Thousands of logical fields must not allocate thousands of Qt editors."""

from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QTableView

from fireblade.core.models import Filter
from fireblade.ui.grouping import GroupHeader
from fireblade.ui.pinned_grid import PinnedTree


def test_wide_header_virtualizes_scroll_and_preserves_filter_state(qt_application):
    table = QTableView()
    model = QStandardItemModel(0, 3201)
    header = GroupHeader(table)
    table.setModel(model)
    table.setHorizontalHeader(header)
    header.setDefaultSectionSize(120)
    table.resize(1000, 500)
    table.show()
    qt_application.processEvents()
    try:
        header.sync_filters([Filter(3199, "eq", "selected")], 3199, True)
        assert 0 < len(header.controls) < 20
        assert 3200 not in header.controls

        section = min(header.controls)
        header.queue_filter(section - 1, "pending", "starts")
        # Stop the debounce solely to inspect the text while the field is offscreen.
        header.timer.stop()
        header.setOffset(header.length() - header.viewport().width())
        header.position_controls()
        assert len(header.controls) < 20 and section not in header.controls
        assert header.controls[3200][0].text() == "selected"
        assert header.operators[3200].text() == "="
        assert header.controls[3200][2].isChecked()

        actions = []
        header.hideRequested.connect(actions.append)
        header.controls[3200][3].click()
        assert actions == [3199]
        header.setOffset(0)
        header.position_controls()
        assert header.controls[section][0].text() == "pending"
        assert header.operators[section].text() == "^"
        assert len(header.controls) < 20
    finally:
        table.close()


def test_wide_frozen_panels_only_display_the_requested_columns(qt_application):
    tree = PinnedTree()
    tree.setHeader(GroupHeader(tree))
    # PinnedTree's delegate expects GridModel nodes. This test only exercises
    # column geometry, so an empty standard model supplies the logical schema.
    model = QStandardItemModel(0, 3201)
    tree.setModel(model)
    tree.reset_columns()
    tree.resize(1200, 500)
    tree.show()
    try:
        for panel in (tree, *tree.frozen_views):
            panel.header().sync_filters([])
        tree.set_pins([0, 3199], [3200])
        qt_application.processEvents()
        assert tree.isColumnHidden(3199) and tree.isColumnHidden(3200)
        assert not tree.frozen.isColumnHidden(3199)
        assert tree.frozen.isColumnHidden(3200)
        assert not tree.right_frozen.isColumnHidden(3200)
        assert tree.right_frozen.isColumnHidden(3199)
        assert len(tree.header().controls) < 20
        assert len(tree.frozen.header().controls) < 4
        assert len(tree.right_frozen.header().controls) < 4

        tree.set_pins([0, 3200], [])
        qt_application.processEvents()
        assert not tree.isColumnHidden(3199) and tree.isColumnHidden(3200)
        assert tree.frozen.isColumnHidden(3199)
        assert not tree.frozen.isColumnHidden(3200)
        assert not tree.right_frozen.isVisible()
    finally:
        tree.close()
