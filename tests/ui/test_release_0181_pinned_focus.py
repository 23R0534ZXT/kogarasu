"""A broken Qt focus relationship must fail with a bounded subprocess timeout."""

import os
import subprocess
import sys
import textwrap

import pytest

PROBE = textwrap.dedent(
    r"""
    import csv
    import io
    import sys
    import time
    from pathlib import Path

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from fireblade.core.engine import Case
    from fireblade.ui.app import Window
    from fireblade.ui.theme import apply_theme

    app = QApplication([])
    apply_theme(app)
    work = Path(sys.argv[1])
    print("constructing-window", flush=True)
    window = Window(require_case=False)
    print("window-constructed", flush=True)

    def settle(ready=lambda: True):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            app.processEvents()
            if (
                not window.jobs
                and not window.pool.activeThreadCount()
                and (window.model is None or not window.model.jobs)
                and not window.tabs.pending
                and ready()
            ):
                return
            time.sleep(0.005)
        tree = window.tree
        states = [
            (view.verticalScrollBar().maximum(), (view.viewport().width(), view.viewport().height()),
             view.model().rowCount() if view.model() is not None else None)
            for view in (tree, tree.frozen, tree.right_frozen)
        ]
        raise AssertionError(f"Pinned-grid work/layout did not settle: {states}")

    source = work / "ordinary.csv"
    source.write_text(
        "Number,Name,Code,Other\n"
        + "".join(f"{row},user{row},code{row},other{row}\n" for row in range(120)),
        encoding="utf-8",
    )
    case = Case(work / "ordinary.timeline", settings=window.settings)
    try:
        case.import_csv(source)
        window.attach(case)
        window.resize(980, 600)
        window.pin_column(0)
        window.pin_column(2, "right")
        window.show()
        window.activateWindow()
        settle()
        tree = window.tree
        panels = (tree.frozen, tree.right_frozen)
        assert all(panel.isVisible() for panel in panels)
        assert all(panel.model() is window.model for panel in panels)
        assert all(panel.selectionModel() is tree.selectionModel() for panel in panels)
        # Native window geometry arrives after the queued model work finishes.
        settle(lambda: min(view.verticalScrollBar().maximum() for view in (tree, *panels)) > 20)
        assert min(view.verticalScrollBar().maximum() for view in (tree, *panels)) > 20

        for origin, value in ((tree, 12), (tree.right_frozen, 20), (tree.frozen, 7)):
            origin.verticalScrollBar().setValue(value)
            settle()
            assert all(view.verticalScrollBar().value() == value for view in (tree, *panels))
        print("scroll-synchronized-in-both-directions", flush=True)

        window.preferences.copy_headers = True
        gestures = (
            ("down", Qt.Key_Down, Qt.NoModifier),
            ("ctrl-down", Qt.Key_Down, Qt.ControlModifier),
            ("shift-down", Qt.Key_Down, Qt.ShiftModifier),
            ("ctrl-shift-down", Qt.Key_Down, Qt.ControlModifier | Qt.ShiftModifier),
            ("space", Qt.Key_Space, Qt.NoModifier),
            ("ctrl-space", Qt.Key_Space, Qt.ControlModifier),
            ("shift-space", Qt.Key_Space, Qt.ShiftModifier),
            ("ctrl-shift-space", Qt.Key_Space, Qt.ControlModifier | Qt.ShiftModifier),
        )
        central_selection = {}
        for panel, column in ((tree, 2), (tree.frozen, 1), (tree.right_frozen, 3)):
            for name, key, modifiers in gestures:
                tree.verticalScrollBar().setValue(0)
                settle()
                search = window.search
                search.setFocus()
                app.processEvents()
                assert QApplication.focusWidget() is search
                index = window.model.index(0, column)
                rect = panel.visualRect(index)
                assert not rect.isEmpty() and panel.viewport().rect().contains(rect.center())
                QTest.mouseClick(panel.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
                app.processEvents()
                assert QApplication.focusWidget() is tree
                assert tree.currentIndex().row() == 0
                assert all(view.currentIndex().row() == 0 for view in panels)
                assert {
                    (index.row(), index.column())
                    for index in tree.selectionModel().selectedIndexes()
                } == {(0, column) for column in range(window.model.columnCount())}
                if key == Qt.Key_Space:
                    QTest.keyClick(tree, Qt.Key_Down, Qt.ControlModifier)
                    app.processEvents()
                    assert tree.currentIndex().row() == 1
                QTest.keyClick(tree, key, modifiers)
                app.processEvents()
                assert tree.currentIndex().row() == 1
                assert tree.currentIndex().column() == column
                assert all(view.currentIndex() == tree.currentIndex() for view in panels)
                selected = sorted(index.row() for index in tree.selectionModel().selectedRows())
                window.copy_rows()
                copied = list(csv.reader(io.StringIO(app.clipboard().text()), delimiter="\t"))
                if name == "down":
                    assert selected == [1], (column, name, selected)
                    assert copied == [
                        ["Number", "Name", "Other", "Code"],
                        ["1", "user1", "other1", "code1"],
                    ]
                if name == "ctrl-down":
                    assert selected == [0]
                if name == "shift-down":
                    assert selected == [0, 1]
                if panel is tree:
                    central_selection[name] = (selected, copied)
                else:
                    assert (selected, copied) == central_selection[name], (column, name)
        print("pinned-focus-selection-and-keyboard-ok", flush=True)
    finally:
        window.close()
        case.close()
        app.processEvents()
    """
)


def test_pinned_panes_construct_and_preserve_scroll_selection_and_keyboard_focus(tmp_path):
    env = dict(os.environ, LOCALAPPDATA=str(tmp_path / "profile"))
    command = [sys.executable, "-c", PROBE, str(tmp_path)]
    try:
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as error:
        pytest.fail(
            f"Pinned grid stalled for 30 seconds; last stdout: {error.stdout!r}",
            pytrace=False,
        )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pinned-focus-selection-and-keyboard-ok" in result.stdout
