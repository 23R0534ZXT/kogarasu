"""Isolated application light/dark profiles x four observed relative DPI scales."""

import argparse
import json
import math
import os
import shutil
import tempfile
from pathlib import Path

from scripts.windows.qa_process import passed_checks, run_executable


def environment(base, scale, profile):
    env = os.environ.copy()
    for key in (
        "PYTHONPATH",
        "PYTHONHOME",
        "QT_PLUGIN_PATH",
        "QT_QPA_PLATFORM_PLUGIN_PATH",
        "QT_AUTO_SCREEN_SCALE_FACTOR",
        "QT_SCREEN_SCALE_FACTORS",
        "PYTHONOPTIMIZE",
    ):
        env.pop(key, None)
    system = Path(env.get("SystemRoot", r"C:\Windows"))
    env.update(
        QT_QPA_PLATFORM="windows",
        QT_SCALE_FACTOR=str(scale),
        PYTHONUTF8="1",
        PYTHONNOUSERSITE="1",
        # The qualification checks describe the French interface; a fresh profile
        # would otherwise open in English, the new default.
        FIREBLADE_LANGUAGE="fr",
        LOCALAPPDATA=str(profile),
        PATH=os.pathsep.join(map(str, [system / "System32", system])),
    )
    return env


SCALES = (1, 1.25, 1.5, 2)
MODES = ("light", "dark")
APPEARANCE_CHECKS = {
    "welcome_menu_and_buttons_rendered_text",
    "import_via_visible_confirmation",
    "loaded_grid_search_text",
    "filter_and_rules_editor_text",
    "inactive_window_text",
    "application_dark_theme_and_pinned_grid",
    "gallery_themes_and_isolated_preview",
}


def validate_matrix(results):
    expected = {(mode, scale) for mode in MODES for scale in SCALES}
    scenarios = {(r.get("application_preference"), r.get("requested_scale")) for r in results}
    if len(results) != len(expected) or scenarios != expected:
        raise RuntimeError("Visual QA did not report every unique requested scenario")
    for mode in MODES:
        subset = [r for r in results if r["application_preference"] == mode]
        baseline = next(r.get("scale_factor", 0) for r in subset if r["requested_scale"] == 1)
        if type(baseline) not in (int, float) or not math.isfinite(baseline) or baseline <= 0:
            raise RuntimeError("Visual QA has no observed DPI baseline")
        for r in subset:
            observed = r.get("scale_factor")
            if (
                r.get("status") != "passed"
                or r.get("exit_code") != 0
                or r.get("platform") != "win32"
                or r.get("frozen") is not True
                or r.get("qt_platform") != "windows"
                or r.get("observed_theme") != mode
                or r.get("palette_dark") is not (mode == "dark")
                or not passed_checks(r, APPEARANCE_CHECKS)
                or not r.get("captures_verified")
                or type(observed) not in (int, float)
                or not math.isfinite(observed)
                or not math.isclose(
                    observed / baseline, r["requested_scale"], rel_tol=0.03, abs_tol=0.01
                )
            ):
                raise RuntimeError(f"Visual QA did not attest {mode} x {r['requested_scale']}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.exe = args.exe.resolve()
    if not args.exe.is_file():
        raise ValueError("Choose an existing Fireblade.exe")
    args.out.mkdir(parents=True, exist_ok=True)
    if (args.out / "matrix.json").exists() or any(
        (args.out / f"{mode}-{scale}").exists() for mode in MODES for scale in SCALES
    ):
        raise ValueError("Choose a new visual QA output directory")
    results = []
    with tempfile.TemporaryDirectory(prefix="Fireblade visual ") as temp:
        root = Path(temp)
        bundle = root / "Application été" / "Fireblade"
        shutil.copytree(args.exe.parent, bundle)
        exe = bundle / "Fireblade.exe"
        for mode in MODES:
            for scale in SCALES:
                folder = args.out / f"{mode}-{scale}"
                folder.mkdir()
                profile = root / f"profile-{mode}-{scale}"
                preferences = profile / "Fireblade" / "preferences.json"
                preferences.parent.mkdir(parents=True)
                preferences.write_text(
                    json.dumps({"theme": mode, "language": "fr"}), encoding="utf-8"
                )
                report = folder / "report.json"
                print(f"::notice title=Visual QA::{mode}, relative scale {scale}", flush=True)
                code = run_executable(
                    [str(exe), "--appearance-report", str(report)],
                    cwd=root,
                    env=environment(root, scale, profile),
                    timeout=60,
                )
                result = (
                    json.loads(report.read_text(encoding="utf-8"))
                    if report.is_file()
                    else dict(status="failed", error="No report")
                )
                screenshots = result.get("screenshots") or []
                captures = bool(screenshots) and all(
                    isinstance(name, str)
                    and Path(name).name == name
                    and (folder / name).is_file()
                    and (folder / name).stat().st_size > 0
                    for name in screenshots
                )
                result.update(
                    application_preference=mode,
                    requested_scale=scale,
                    exit_code=code,
                    captures_verified=captures,
                    qualification_scope="Isolated application theme; no Windows registry changes",
                )
                results.append(result)
                (args.out / "matrix.json").write_text(
                    json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
                )
    print(json.dumps(results, ensure_ascii=False, indent=2), flush=True)
    validate_matrix(results)


if __name__ == "__main__":
    main()
