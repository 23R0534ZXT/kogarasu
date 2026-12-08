"""Exercise the desktop timeline's labelled UTC contract with real local records."""

import csv

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from test_investigation_tools import settle

from fireblade.core.engine import Case
from fireblade.ui.app import Window


def test_desktop_brush_includes_first_and_last_nanosecond_and_exports_raw_clock(
    qt_application, tmp_path
):
    source = tmp_path / "clock.csv"
    source.write_text(
        "Timestamp,Label\n"
        "1969-12-31T23:59:59.999999999Z,before\n"
        "2024-11-03T01:30:00.123456789-04:00,first\n"
        "2024-11-03T01:30:00.123456789-05:00,second\n"
        "no date,undated\n"
    )
    analysis = tmp_path / "clock.timeline"
    case = Case(analysis)
    case.import_csv(source)
    case.close()
    window = Window(require_case=False, investigation_root=tmp_path / "cases")
    window.show()
    try:
        window.create_investigation("UTC brush")
        window.load_case(analysis)
        settle(qt_application, window)
        window.show_timeline()
        panel = window.timeline_panel
        QTest.mouseClick(panel.build_button, Qt.LeftButton)
        settle(qt_application, window)
        assert panel.model.headerData(0, Qt.Horizontal) == "Date UTC"
        assert [panel.model.index(i, 0).data() for i in range(4)] == [
            "1969-12-31 23:59:59.999999999 UTC",
            "2024-11-03 05:30:00.123456789 UTC",
            "2024-11-03 06:30:00.123456789 UTC",
            "Sans date",
        ]
        panel.table.setCurrentIndex(panel.model.index(2, 0))
        assert "2024-11-03T01:30:00.123456789-05:00" in panel.details.toPlainText()
        panel.undated.setChecked(False)
        settle(qt_application, window)
        canvas = panel.canvas
        left = QPoint(canvas.LEFT, canvas.TOP + 5)
        right = QPoint(canvas.width() - 24, left.y())
        QTest.mousePress(canvas, Qt.LeftButton, pos=left)
        QTest.mouseMove(canvas, right)
        QTest.mouseRelease(canvas, Qt.LeftButton, pos=right)
        settle(qt_application, window)
        assert panel.bounds == (-1, 1_730_615_400_123_456_789)
        assert panel.model.rowCount() == 3
        panel.start.setText("2024-11-03T01:30:00.123456789-05:00")
        panel.end.setText("2024-11-03T06:30:00.123456789Z")
        panel.apply_dates()
        settle(qt_application, window)
        assert panel.model.rowCount() == 1
        target = tmp_path / "selected.csv"
        panel.export_csv(target)
        settle(qt_application, window)
        with target.open(encoding="utf-8-sig", newline="") as stream:
            (exported,) = csv.DictReader(stream)
        assert exported["Date_source"] == "2024-11-03T01:30:00.123456789-05:00"
        assert exported["Date_UTC"] == "2024-11-03 06:30:00.123456789 UTC"
        assert exported["Ligne_source"] == "3"
    finally:
        window.close()
        settle(qt_application, window)
