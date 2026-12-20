"""Shared pinned selection anchors preserve exact copied evidence ranges."""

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
    from PySide6.QtWidgets import QApplication, QTreeView

    from fireblade.core.engine import Case
    from fireblade.ui.app import Window
    from fireblade.ui.theme import apply_theme

    app = QApplication([])
    apply_theme(app)
    work = Path(sys.argv[1])
    window = Window(require_case=False)
    source = work / "ordinary.csv"
    source.write_text(
        "Value,Name,Code,Other\n"
        "1,Alpha,A,x\n2,Beta,B,y\n3,Gamma,C,z\n"
        "4,Delta,D,u\n5,Epsilon,E,v\n6,Zeta,F,w\n",
        encoding="utf-8",
    )
    case = Case(work / "ordinary.timeline", settings=window.settings)
    case.import_csv(source)
    window.attach(case)
    window.resize(980, 650)
    window.preferences.copy_headers = True
    window.show()
    window.activateWindow()
    names = ["Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta"]

    def settle():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            app.processEvents()
            if (
                not window.jobs and not window.pool.activeThreadCount()
                and (window.model is None or not window.model.jobs)
                and not window.tabs.pending
            ):
                return
            time.sleep(0.005)
        raise AssertionError("Pinned range work did not settle")

    def pins():
        window.view.pinned_columns = [0]
        window.view.right_pinned_columns = [2]
        window.restore_pins()
        settle()

    def view(name):
        return {
            "center": (window.tree, 2),
            "left": (window.tree.frozen, 1),
            "right": (window.tree.right_frozen, 3),
        }[name]

    def click(name, row, modifier=Qt.NoModifier, column=None):
        grid, logical = view(name)
        if column is not None:
            logical = column
        index = window.model.index(row, logical)
        rect = grid.visualRect(index)
        assert not rect.isEmpty() and grid.viewport().rect().contains(rect.center())
        QTest.mouseClick(grid.viewport(), Qt.LeftButton, modifier, rect.center())
        app.processEvents()
        assert app.focusWidget() is window.tree
        assert window.tree.currentIndex().row() == row
        assert window.tree.currentIndex().column() == logical

    def check(rows):
        actual = sorted(index.row() for index in window.tree.selectionModel().selectedRows())
        assert actual == rows, (actual, rows)
        window.copy_rows()
        copied = list(csv.DictReader(io.StringIO(app.clipboard().text()), delimiter="\t"))
        assert [row["Name"] for row in copied] == [names[row] for row in rows]
        assert all(
            grid.selectionModel() is window.tree.selectionModel()
            and grid.selectionMode() == QTreeView.ExtendedSelection
            for grid in window.tree.frozen_views
        )

    try:
        pins()
        for origin, target, anchor, last in (
            ("center", "center", 1, 3), ("center", "left", 1, 3),
            ("center", "center", 2, 4), ("right", "center", 2, 4),
            ("center", "center", 1, 4), ("left", "right", 1, 4),
        ):
            window.search.setFocus()
            click(origin, anchor)
            check([anchor])
            click(target, last, Qt.ShiftModifier)
            check(list(range(anchor, last + 1)))

        # Compare mixed keyboard/mouse ranges with the same native center path.
        for origin, target in (("center", "center"), ("center", "left"), ("right", "center")):
            for modifiers in (Qt.NoModifier, Qt.ControlModifier):
                click(origin, 1)
                QTest.keyClick(window.tree, Qt.Key_Down, modifiers)
                app.processEvents()
                assert window.tree.currentIndex().row() == 2
                click(target, 4, Qt.ShiftModifier)
                check([2, 3, 4])
        for origin, target in (("center", "center"), ("left", "right")):
            click(origin, 1)
            click(origin, 4, Qt.ControlModifier)
            check([1, 4])
            click(target, 2, Qt.ControlModifier | Qt.ShiftModifier)
            check([1, 2, 3, 4])

        # Moving the anchor's column must not leave a hidden native anchor.
        pins()
        click("center", 1)
        window.pin_column(0)
        window.pin_column(1, "left")
        settle()
        click("left", 4, Qt.ShiftModifier, column=2)
        check([1, 2, 3, 4])

        # A model reset invalidates old indexes, then a fresh anchor works.
        window.set_view(window.view)
        settle()
        pins()
        click("left", 2)
        click("right", 4, Qt.ShiftModifier)
        check([2, 3, 4])
        print("shared-pinned-anchor-and-copy-ok", flush=True)
    finally:
        window.close()
        case.close()
        app.processEvents()
    """
)


def test_pinned_panes_share_range_anchor_across_mouse_keyboard_and_model_reset(tmp_path):
    env = dict(os.environ, LOCALAPPDATA=str(tmp_path / "profile"))
    try:
        result = subprocess.run(
            [sys.executable, "-c", PROBE, str(tmp_path)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired as error:
        pytest.fail(f"Pinned range probe stalled for 30 seconds: {error.stdout!r}", pytrace=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "shared-pinned-anchor-and-copy-ok" in result.stdout
