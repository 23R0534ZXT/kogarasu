"""Failed native visual runs must expose their reports in the CI console."""

import json
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QToolButton

from fireblade.ui.workspace_tabs import WorkspaceTabs
from fireblade.validation.appearance import rendered_contrast
from scripts.windows import visual_matrix


def test_failed_visual_matrix_prints_every_scenario_report(tmp_path, monkeypatch, capsys):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    executable = bundle / "Fireblade.exe"
    executable.write_bytes(b"External executable fixture")
    output = tmp_path / "reports"

    def run(command, *, cwd, env, timeout):
        profile = Path(env["LOCALAPPDATA"]) / "Fireblade/preferences.json"
        mode = json.loads(profile.read_text(encoding="utf-8"))["theme"]
        report = {
            "status": "failed",
            "platform": "win32",
            "frozen": True,
            "qt_platform": "windows",
            "scale_factor": float(env["QT_SCALE_FACTOR"]),
            "observed_theme": mode,
            "palette_dark": mode == "dark",
            "current_check": "import_via_visible_confirmation",
            "error": "Fixture import failed: évidence.csv",
            "checks": [
                {
                    "name": "welcome_menu_and_buttons_rendered_text",
                    "status": "passed",
                },
                {
                    "name": "import_via_visible_confirmation",
                    "status": "failed",
                    "error": "Fixture import failed: évidence.csv",
                },
            ],
            "screenshots": [],
            "ui_errors": [],
        }
        Path(command[-1]).write_text(json.dumps(report), encoding="utf-8")
        return 1

    # Only the native executable is unavailable on this host. Keep the matrix
    # runner's copying, profiles, report collection, persistence, and gate real.
    monkeypatch.setattr(visual_matrix, "run_executable", run)
    monkeypatch.setattr(
        sys, "argv", ["visual_matrix", "--exe", str(executable), "--out", str(output)]
    )

    with pytest.raises(RuntimeError, match="Visual QA did not attest light x 1"):
        visual_matrix.main()

    console = capsys.readouterr().out
    start = console.find("[\n")
    assert start >= 0, "The CI console must contain the complete visual matrix report"
    observed = json.loads(console[start:])
    assert len(observed) == 8
    assert {(item["application_preference"], item["requested_scale"]) for item in observed} == {
        ("light", 1),
        ("light", 1.25),
        ("light", 1.5),
        ("light", 2),
        ("dark", 1),
        ("dark", 1.25),
        ("dark", 1.5),
        ("dark", 2),
    }
    for item in observed:
        assert item["current_check"] == "import_via_visible_confirmation"
        assert item["error"] == "Fixture import failed: évidence.csv"
        assert item["checks"][1]["error"] == "Fixture import failed: évidence.csv"
        assert item["scale_factor"] == item["requested_scale"]
        assert item["observed_theme"] == item["application_preference"]
        assert item["exit_code"] == 1
        assert item["captures_verified"] is False


def test_visual_probe_reads_the_rendered_tab_inside_workspace_rows(qt_application):
    tabs = WorkspaceTabs()
    tabs.resize(600, 60)
    tabs.addTab("évidence.csv")
    tabs.setCurrentIndex(0)
    tabs.show()
    QTest.qWait(30)
    try:
        result = rendered_contrast(tabs, tabs.tabRect(0).adjusted(6, 3, -26, -3))

        assert result["ink_pixels"] >= 5 and result["contrast"] >= 4.5
        bar, local = tabs.tab_widget(0)
        assert bar.tabText(local) == "évidence.csv"
        assert tabs.labels == ["évidence.csv"]
    finally:
        tabs.close()
        tabs.deleteLater()


def test_visual_probe_accepts_disabled_dark_caption_with_sufficient_contrast(qt_application):
    button = QToolButton()
    button.setText("Exporter")
    button.setAutoRaise(True)
    button.setFocusPolicy(Qt.NoFocus)
    button.setEnabled(False)
    # The native capture uses these disabled-caption/background colors: their
    # contrast exceeds 6:1, although the text luminance is below 0.5.
    button.setStyleSheet("color: #b0b0b0; background: #303030; border: 0;")
    button.resize(180, 34)
    button.show()
    QTest.qWait(30)
    try:
        result = rendered_contrast(button)

        assert result["ink_pixels"] >= 5 and result["contrast"] >= 4.5
    finally:
        button.close()
        button.deleteLater()
