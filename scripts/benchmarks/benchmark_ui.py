"""Optional resource smoke test for opening an existing case, not for importing."""

import argparse
import json
import os
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import psutil
from PySide6.QtWidgets import QApplication

from fireblade.core.engine import Case
from fireblade.core.settings import load_settings
from fireblade.ui.app import Window
from fireblade.ui.theme import apply_theme


def main():
    if not __debug__:
        raise RuntimeError("Qualification requires Python assertions to be enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cycles", type=int, default=8)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    if not args.case.is_file() or not 1 <= args.cycles <= 100:
        parser.error("An existing case and 1–100 cycles are required")
    if args.output.exists() or args.output.is_symlink():
        parser.error("Choose a new output; no existing data is overwritten")
    settings = load_settings(args.config)
    with tempfile.TemporaryDirectory(prefix="fireblade-ui-benchmark-") as directory:
        previous = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = str(Path(directory) / "profile")
        try:
            measure(args, settings, Path(directory))
        finally:
            if previous is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = previous


def measure(args, settings, directory):
    process = psutil.Process()
    peak = [process.memory_info().rss]
    stop = threading.Event()

    def monitor():
        while not stop.wait(0.01):
            peak[0] = max(peak[0], process.memory_info().rss)

    monitor_thread = threading.Thread(target=monitor, daemon=True)
    monitor_thread.start()
    window = None
    case = None
    try:
        case = Case(args.case, settings=settings, read_only=True)
        info = case.info
        if not info or not info.get("rows") or not case.headers:
            raise ValueError("The case has no groupable imported data")
        if args.output.resolve() in (Path(info["path"]).resolve(), args.case.resolve()):
            raise ValueError("The report cannot replace an analysis or its source")
        app = QApplication.instance() or QApplication([])
        apply_theme(app)
        window = Window(settings, require_case=False, investigation_root=directory / "cases")
        errors = []
        window.error = errors.append  # An error must fail the smoke test, not open a modal.
        window.attach(case, auto_layout=False)
        window.show()

        def settle():
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                app.processEvents()
                if (
                    not window.jobs
                    and not window.model.jobs
                    and not window.pool.activeThreadCount()
                ):
                    if errors:
                        raise RuntimeError(str(errors))
                    return
                time.sleep(0.005)
            raise TimeoutError("UI did not settle")

        settle()
        window.view.groups = [min(1, len(case.headers) - 1)]
        window.apply()
        settle()
        after_collapse = []
        expanded_rows = []
        for _ in range(args.cycles):
            group = window.model.index(0, 0)
            assert group.isValid() and window.model.node(group).group
            window.tree.expand(group)
            settle()
            count = window.model.rowCount(group)
            assert count > 0, "Expansion did not load any child"
            expanded_rows.append(count)
            window.tree.collapse(group)
            settle()
            assert window.model.rowCount(group) == 0
            after_collapse.append(process.memory_info().rss)
        result = dict(
            scenario="Open existing case; group; expand/collapse first group",
            platform=os.name,
            qt_platform=app.platformName(),
            rows=info["rows"],
            source_bytes=info["size"],
            cycles=args.cycles,
            memory_limit_mb=settings.memory_mb,
            peak_process_rss_mib=round(peak[0] / 1024**2, 1),
            loaded_children_each_cycle=expanded_rows,
            rss_after_each_collapse_mib=[round(n / 1024**2, 1) for n in after_collapse],
            caveat="Existing caller-supplied case, no import; Qt platform reported separately.",
        )
    finally:
        stop.set()
        monitor_thread.join()
        if window is not None:
            window.pool.waitForDone()
            if case is not None and window.case is None:
                case.close()
            if not window.close():
                raise RuntimeError("The benchmark window did not close cleanly")
        elif case is not None:
            case.close()
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
