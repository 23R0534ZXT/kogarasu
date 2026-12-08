"""Render a reproducible synthetic chronology through the actual desktop UI."""

import argparse
import csv
import os
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from fireblade.core.engine import Case
from fireblade.ui.app import Window
from fireblade.ui.theme import apply_theme


def main():
    if not __debug__:
        raise RuntimeError("Qualification requires Python assertions to be enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=False)
    os.environ["LOCALAPPDATA"] = str(args.directory / "profile")
    app = QApplication([])
    apply_theme(app)
    window = Window(investigation_root=args.directory / "cases")
    window.resize(1440, 1000)
    window.show()
    errors = []
    window.error = lambda message: errors.append(str(message))

    def settle():
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            app.processEvents()
            if (
                not window.jobs
                and not window.pool.activeThreadCount()
                and not window.tabs.pending
                and (window.model is None or not window.model.jobs)
            ):
                return
            time.sleep(0.005)
        raise TimeoutError("Timeline UI did not settle")

    def capture(name):
        settle()
        if errors:
            raise AssertionError(errors)
        path = args.directory / name
        screenshot = window.grab()
        if screenshot.isNull() or not screenshot.save(str(path)) or not path.stat().st_size:
            raise RuntimeError(f"Could not capture {name}")

    try:
        window.create_investigation(
            "Incident Atlas — chronologie de démonstration", environment="mixed"
        )
        names = [
            "EVTX — authentifications",
            "Sysmon — processus",
            "Linux — connexions",
            "MFT — fichiers",
            "Navigateur — WebCache",
            "Alertes — Hayabusa",
        ]
        base = datetime(2026, 10, 26, tzinfo=UTC)
        expected_ip = []
        for source, name in enumerate(names):
            path = args.directory / (name + ".csv")
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["Timestamp", "User", "SourceIP", "Path", "SHA256", "Description"])
                for n in range(700):
                    minute = (n * 71 + source * 43) % (5 * 24 * 60)
                    if n % 3 == 0:
                        minute = 2 * 24 * 60 + 10 * 60 + (n % 120)
                    date = base + timedelta(minutes=minute, seconds=n % 59)
                    if n % 3 == 0:
                        expected_ip.append(
                            (str(path.resolve()), n + 1, int(date.timestamp()) * 10**9)
                        )
                    writer.writerow(
                        [
                            date.isoformat(),
                            ["alice", "svc-backup", "admin"][n % 3],
                            ["10.23.4.17", "192.0.2.41", "10.0.0.12"][n % 3],
                            f"C:/Users/alice/AppData/Temp/artifact-{n % 20}.exe",
                            f"{n % 9:064x}",
                            [
                                "Authentification réseau",
                                "Exécution de processus",
                                "Écriture de fichier",
                                "Connexion sortante",
                            ][n % 4],
                        ]
                    )
            case = Case(args.directory / f"{source}.timeline")
            case.import_csv(path)
            for row in (1, 22, 100):
                case.bookmark(row, "Point d’investigation à vérifier — démonstration synthétique")
            case.close()
            window.load_case(args.directory / f"{source}.timeline")
            settle()
        window.show_timeline()
        window.timeline_panel.rebuild()
        settle()
        panel = window.timeline_panel
        if errors:
            raise AssertionError(errors)
        assert panel.is_current() and len(panel.store.sources) == len(names)
        assert all(
            s["rows"] == 700 and s["dated"] == 700 and not s["error"] for s in panel.store.sources
        )
        assert panel.store.page()["count"] == 4200
        for theme in ("light", "dark"):
            apply_theme(app, theme)
            app.processEvents()
            capture(f"timeline-{theme}.png")
        window.timeline_panel.query.setText("10.23.4.17")
        window.timeline_panel.kind.setCurrentIndex(window.timeline_panel.kind.findData("ip"))
        window.timeline_panel.exact.setChecked(True)
        window.timeline_panel.apply_query()
        settle()
        assert not errors and panel.is_current()
        assert panel.applied_filters["text"] == "10.23.4.17"
        assert panel.applied_filters["kind"] == "ip" and panel.applied_filters["exact"]
        assert panel.store.page(**panel.applied_filters)["count"] == len(expected_ip)
        window.timeline_panel.zoom(0.18)
        settle()
        assert not errors and panel.is_current() and panel.bounds
        begin, end = panel.bounds
        expected = Counter((path, row) for path, row, stamp in expected_ip if begin <= stamp <= end)
        assert expected and panel.store.page(**panel.applied_filters)["count"] == sum(
            expected.values()
        )
        capture("timeline-correlation.png")
        window.timeline_panel.export_csv(args.directory / "correlation.csv")
        settle()
        assert not errors
        with (args.directory / "correlation.csv").open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream)
            assert next(reader)[:4] == ["Date_UTC", "Analyse", "Source", "Ligne_source"]
            actual = Counter((r[2], int(r[3])) for r in reader)
        assert actual == expected, (
            "The written CSV differs from the independently generated matching records"
        )
        print(
            f"Synthetic timeline: 4200 events, 6 sources, light/dark/correlation captures and {sum(actual.values())} verified filtered CSV rows."
        )
    finally:
        settle()
        window.close()
        settle()


if __name__ == "__main__":
    main()
