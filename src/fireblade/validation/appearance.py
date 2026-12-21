"""Inspect actual rendered glyph pixels, not just QColor roles."""

from collections import Counter

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QComboBox,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QMenuBar,
    QPushButton,
    QTabBar,
    QToolButton,
)

from fireblade.core.models import FilterGroup
from fireblade.ui.advanced_dialogs import FilterDialog, RulesDialog, SortDialog
from fireblade.ui.workspace_tabs import WorkspaceTabs
from fireblade.validation.gui_driver import GuiRun


def luminance(rgb):
    values = [v / 255 for v in rgb]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in values]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def text_target(widget, rect):
    """Text expected in the exact captured region, with a way to blank it if safe."""
    if isinstance(widget, (QAbstractButton, QLabel, QLineEdit)):
        text = widget.text()
        if isinstance(widget, QLineEdit) and not text:
            text = widget.placeholderText()
            return text, widget, widget.setPlaceholderText
        return text, widget, widget.setText
    if isinstance(widget, QComboBox):
        return (
            widget.currentText(),
            widget,
            lambda text: widget.setItemText(widget.currentIndex(), text),
        )
    if isinstance(widget, QMenuBar):
        action = widget.actionAt(rect.center())
        if action:
            return action.text(), action, action.setText
    if isinstance(widget, QTabBar):
        index = widget.tabAt(rect.center())
        if index >= 0:
            return widget.tabText(index), widget, lambda text: widget.setTabText(index, text)
    parent = widget.parentWidget()
    if isinstance(parent, QAbstractItemView) and parent.viewport() is widget:
        index = parent.indexAt(rect.center())
        if index.isValid():
            return str(index.data(Qt.DisplayRole) or ""), None, None
    return "", None, None


def rendered_contrast(widget, rect=None):
    r = rect or widget.rect().adjusted(5, 3, -5, -3)
    if isinstance(widget, WorkspaceTabs):
        target = widget.childAt(r.center())
        while target is not None and not isinstance(target, QTabBar):
            target = target.parentWidget()
        if isinstance(target, QTabBar):
            r = QRect(target.mapFrom(widget, r.topLeft()), r.size())
            widget = target
    expected, owner, setter = text_target(widget, r)
    if not expected.strip():
        raise AssertionError("No expected text in capture region")
    image = widget.grab().toImage().convertToFormat(QImage.Format_RGB32)
    reference = None
    if setter is not None:
        blocked = owner.blockSignals(True)
        try:
            # Render the same control without its caption to exclude icons,
            # borders and decorations from the foreground candidates.
            setter(" ")
            reference = widget.grab().toImage().convertToFormat(QImage.Format_RGB32)
        finally:
            setter(expected)
            owner.blockSignals(blocked)
    ratio = widget.devicePixelRatioF()
    left, top = max(0, int(r.left() * ratio)), max(0, int(r.top() * ratio))
    right, bottom = (
        min(image.width(), int((r.right() + 1) * ratio)),
        min(image.height(), int((r.bottom() + 1) * ratio)),
    )
    colors = Counter()
    changed = Counter()
    if reference is not None and reference.size() != image.size():
        raise AssertionError("Text capture geometry changed on reference rendering")
    for y in range(top, bottom):
        for x in range(left, right):
            c = image.pixelColor(x, y)
            rgb = (c.red(), c.green(), c.blue())
            colors[rgb] += 1
            if reference is None or image.pixel(x, y) != reference.pixel(x, y):
                changed[rgb] += 1
    if not colors:
        raise AssertionError("Empty text capture")
    background = colors.most_common(1)[0][0]
    bg = luminance(background)
    # Check actual glyphs in either explicit application theme. This catches
    # white-on-white and black-on-black regressions, not only palette settings.
    contrasts = []
    ink = 0
    for rgb, count in changed.items():
        level = luminance(rgb)
        pixel_contrast = (max(bg, level) + 0.05) / (min(bg, level) + 0.05)
        contrasts.append(pixel_contrast)
        if pixel_contrast >= 4.5:
            ink += count
    contrast = max(contrasts, default=1)
    if ink < 5 or contrast < 4.5:
        raise AssertionError(
            f"Illegible rendered text: ink={ink}, contrast={contrast:.2f}, background={background}"
        )
    return dict(
        ink_pixels=ink,
        contrast=round(contrast, 2),
        background=background,
        method="caption-difference" if reference is not None else "model-text-region-contrast",
    )


def ensure_control_visible(app, scroll, widget):
    """Deliver layout requests before scrolling to newly revealed controls."""
    app.processEvents()
    app.processEvents()
    scroll.ensureWidgetVisible(widget)
    app.processEvents()
    return (
        scroll.viewport().rect().contains(widget.mapTo(scroll.viewport(), widget.rect().center()))
    )


def run_appearance(app, report_path):
    run = GuiRun(app, report_path, "appearance")
    error = None
    try:
        assert app.platformName() == "windows" and run.report["frozen"]
        run.report["scale_factor"] = run.window.devicePixelRatioF()
        run.report["observed_theme"] = run.window.preferences.theme
        color = run.window.palette().color(QPalette.Window)
        run.report["palette_dark"] = luminance((color.red(), color.green(), color.blue())) < 0.3

        def welcome():
            run.window.workbench.setCurrentIndex(0)
            run.app.processEvents()
            bar = run.window.menuBar()
            first = bar.actionGeometry(bar.actions()[0]).adjusted(4, 2, -4, -2)
            result = {"menu": rendered_contrast(bar, first)}
            button = next(
                b
                for b in run.window.findChildren(QPushButton)
                if b.isVisible() and "Importer un fichier" in b.text()
            )
            result["open_button"] = rendered_contrast(button, button.rect().adjusted(30, 3, -5, -3))
            tools = [
                b
                for b in run.window.findChildren(QToolButton)
                if b.isVisible() and "Importer un fichier" in b.text()
            ]
            result["toolbar"] = rendered_contrast(tools[0], tools[0].rect().adjusted(28, 3, -4, -3))
            disabled = next(
                b
                for b in run.window.findChildren(QToolButton)
                if b.isVisible() and "Exporter" in b.text()
            )
            assert not disabled.isEnabled()
            result["disabled_toolbar"] = rendered_contrast(
                disabled, disabled.rect().adjusted(28, 3, -4, -3)
            )
            run.capture("01-welcome")
            return result

        run.check("welcome_menu_and_buttons_rendered_text", welcome)
        source = run.out / "évidence.csv"
        source.write_text("Artifact,User,ID\nMFT,alice,0001\nEVTX,bob,9007199254740993\n")
        run.check(
            "import_via_visible_confirmation",
            lambda: run.import_csv(source, run.out / "evidence.timeline"),
        )

        def loaded():
            run.text(run.window.search, "powershell")
            value = rendered_contrast(run.window.search)
            run.text(run.window.search, "")
            value["checkbox"] = rendered_contrast(
                run.window.only_notes, run.window.only_notes.rect().adjusted(23, 3, -3, -3)
            )
            value["tab"] = rendered_contrast(
                run.window.tabs, run.window.tabs.tabRect(0).adjusted(6, 3, -26, -3)
            )
            run.capture("02-grid")
            return value

        run.check("loaded_grid_search_text", loaded)

        def editors():
            results = {}
            for name, dialog in [
                ("filters", FilterDialog(run.window.case.headers, FilterGroup(), run.window)),
                ("rules", RulesDialog(run.window.case.headers, [], run.window)),
                ("sort", SortDialog(run.window.case.headers, [], run.window)),
            ]:
                dialog.show()
                QTest.qWait(80)
                if isinstance(dialog, SortDialog):
                    QTest.mouseClick(
                        next(b for b in dialog.findChildren(QPushButton) if b.text() == "Ajouter"),
                        Qt.LeftButton,
                    )
                    combo = dialog.table.cellWidget(0, 0)
                    results["sort_combo"] = rendered_contrast(
                        combo, combo.rect().adjusted(4, 3, -20, -3)
                    )
                if isinstance(dialog, RulesDialog):
                    QTest.mouseClick(
                        next(b for b in dialog.findChildren(QPushButton) if b.text() == "Ajouter"),
                        Qt.LeftButton,
                    )
                    dialog.target.setCurrentIndex(1)
                    # Adding the editor posts layout requests; settle those before scrolling.
                    QTest.qWait(50)
                    # Exercise every newly scrollable section at every Windows DPI.
                    dialog.rule_steps.setCurrentIndex(2)
                    dialog.advanced_button.setChecked(True)
                    appearance = dialog.format_tabs.widget(0)
                    assert ensure_control_visible(app, appearance, dialog.all_source_rows), (
                        "Source-scope checkbox inaccessible after settled layout"
                    )
                    run.capture("03-rules-statistics", dialog)
                    dialog.format_tabs.setCurrentIndex(1)
                    dialog.visual.setCurrentIndex(dialog.visual.findData("icon"))
                    dialog.icon_levels.setCurrentIndex(dialog.icon_levels.findData(5))
                    QTest.qWait(20)
                    for widget in (dialog.bound_mode, dialog.icon_colors[4], dialog.icon_floor):
                        scroll = dialog.format_tabs.widget(1)
                        assert ensure_control_visible(app, scroll, widget), (
                            "Rule control inaccessible after scrolling"
                        )
                    run.capture("03-rules-graphics", dialog)
                    appearance.verticalScrollBar().setValue(0)
                    dialog.format_tabs.setCurrentIndex(0)
                run.capture("03-" + name, dialog)
                buttons = dialog.findChild(QDialogButtonBox)
                results[name] = rendered_contrast(buttons.button(QDialogButtonBox.Ok))
                if isinstance(dialog, RulesDialog):
                    QTest.mouseClick(buttons.button(QDialogButtonBox.Ok), Qt.LeftButton)
                    assert (
                        dialog.result() == 1
                        and len(dialog.rules) == 1
                        and len(dialog.rules[0].icon_colors) == 5
                    )
                dialog.close()
                dialog.deleteLater()
            return results

        run.check("filter_and_rules_editor_text", editors)

        def inactive():
            popup = QPushButton("Autre fenêtre")
            popup.show()
            popup.activateWindow()
            QTest.qWait(100)
            value = rendered_contrast(
                run.window.menuBar(),
                run.window.menuBar()
                .actionGeometry(run.window.menuBar().actions()[0])
                .adjusted(4, 2, -4, -2),
            )
            run.capture("04-inactive")
            popup.close()
            popup.deleteLater()
            return value

        run.check("inactive_window_text", inactive)

        def app_dark():
            run.window.preferences.theme = "dark"
            run.window.apply_preferences()
            run.app.processEvents()
            bar = run.window.menuBar()
            result = rendered_contrast(
                bar, bar.actionGeometry(bar.actions()[0]).adjusted(4, 2, -4, -2)
            )
            run.window.pin_column(1)
            run.app.processEvents()
            assert run.window.tree.frozen.columnWidth(2) > 0
            frozen = run.window.tree.frozen
            rect = frozen.visualRect(run.window.model.index(0, 2))
            assert rect.isValid() and rect.height() > 0, "Pinned data row has no visible rectangle"
            result["pinned_cell"] = rendered_contrast(
                frozen.viewport(), rect.adjusted(5, 3, -5, -3)
            )
            run.capture("05-dark-pinned")
            run.window.pin_column(1)
            run.window.preferences.theme = "light"
            run.window.apply_preferences()
            return result

        run.check("application_dark_theme_and_pinned_grid", app_dark)
        from fireblade.validation.theme_gallery import check_theme_gallery

        run.check(
            "gallery_themes_and_isolated_preview", lambda: check_theme_gallery(run.window, run.out)
        )
    except Exception as exc:
        error = exc
    return run.finish(error)
