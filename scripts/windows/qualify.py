"""Reuse the existing >=3-GiB CSV, then exercise the actual Windows EXE."""

import argparse
import json
import os
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from scripts.windows.existing_dataset import prepare
from scripts.windows.qa_process import passed_checks, run_executable


@contextmanager
def readonly_input(source):
    mode = stat.S_IMODE(source.stat().st_mode)
    try:
        source.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        yield
    finally:
        source.chmod(mode)


STRESS_CHECKS = {
    "40_cycles_three_level_expand_collapse_and_memory",
    "Boolean_OR_editor_mouse_keyboard_against_Python_oracle",
    "CSV_XLSX_annotations_and_group_export_full_filtered_results",
    "ISO_timestamp_sort_both_directions",
    "advanced_summaries_temporal_groups_and_pinned_3_GiB_grid",
    "cancel_multi_GiB_export_preserve_target_and_reuse_connection",
    "cancel_partial_3_GiB_import_rollback_and_restore_prior_workspace",
    "complete_three_level_expansion_all_3_GiB_records_and_deep_page",
    "cross_file_search_in_full_3_GiB_and_second_analysis",
    "derived_utc_conversion_quality_filter_sort_on_all_existing_3_GiB_records",
    "exact_large_integer_sort_both_directions_via_editor",
    "exact_whole_3_GiB_percentile_graphics_and_deep_page_cache",
    "final_source_integrity_case_reuse_and_memory",
    "full_import_of_3_GiB_from_readonly_CSV",
    "global_and_local_cell_rules_on_large_filtered_data",
    "global_search_keyboard_and_reset",
    "group_by_two_columns_under_active_filter",
    "independent_row_count_hash_unicode_multiline_and_ID_oracle",
    "invalid_regex_and_connection_recovery",
    "manual_group_expansion_bounded_cache_on_existing_3_GiB",
    "mouse_selection_bulk_notes_and_bookmarks_checkbox",
    "multi_column_sort_deep_pagination_cache_and_back",
    "replace_remove_selected_notes_and_empty_result_recovery",
    "save_view_switch_tabs_release_database_and_reopen_session",
    "successful_full_multi_GiB_CSV_export_and_independent_readback",
    "text_expression_and_visible_column_export_on_3_GiB",
    "filter_exact_user",
    "filter_user_and_artifact",
    "filter_RE2_regex",
    "filter_NULL_user",
    "filter_ISO_date_range",
}


def validate_stress(result, code, data):
    groups = {
        f"group_by_{number}_{scenario['columns']}" for number, scenario in enumerate(data["groups"])
    }
    dataset = result.get("dataset", {})
    if (
        code
        or result.get("status") != "passed"
        or result.get("frozen") is not True
        or result.get("platform") != "win32"
        or result.get("qt_platform") != "windows"
        or str(result.get("machine", "")).casefold() not in ("amd64", "x86_64")
        or any(
            dataset.get(key) != data[key]
            for key in ("bytes", "rows", "sha256", "seed", "description")
        )
        or not passed_checks(result, STRESS_CHECKS | groups)
    ):
        raise RuntimeError("3-GiB GUI qualification failed or was incomplete")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["prepare", "generate", "run"])
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--gib", type=float, default=3)
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.directory = args.directory.resolve()
    if args.gib != 3:
        parser.error("The published dataset has one fixed size (~3 GiB); use --gib 3")
    args.out.mkdir(parents=True, exist_ok=True)
    if args.operation in ("prepare", "generate"):
        if shutil.disk_usage(args.directory.parent).free < 12 * 1024**3:
            raise RuntimeError("At least 12 GiB free disk space is required")
        prepare(args.directory, args.out)
        return
    if args.exe is None or not args.exe.is_file():
        parser.error("run requires --exe pointing to the built Fireblade.exe")
    spec = args.directory / "spec.json"
    if not spec.is_file():
        raise ValueError("Prepare and verify the published dataset first")
    previous = json.loads(spec.read_text(encoding="utf-8"))
    if not Path(previous["source"]).is_file():
        raise ValueError("Prepared dataset missing; run prepare first")
    report = args.out / "stress.json"
    if report.exists():
        raise ValueError("Choose a new qualification report path")
    # Revalidate bytes, digest and independent metadata before changing any mode.
    data = prepare(args.directory, args.out)
    if data["bytes"] < 3 * 1024**3:
        raise RuntimeError("Input must exceed 3 GiB")
    source = Path(data["source"])
    with readonly_input(source):
        with tempfile.TemporaryDirectory(prefix="Fireblade qualification ") as temp:
            root = Path(temp)
            binary = root / "Application été"
            binary.mkdir()
            bundle = binary / "Fireblade"
            shutil.copytree(args.exe.parent, bundle)
            exe = bundle / "Fireblade.exe"
            env = os.environ.copy()
            for key in (
                "PYTHONPATH",
                "PYTHONHOME",
                "QT_PLUGIN_PATH",
                "QT_QPA_PLATFORM_PLUGIN_PATH",
                "PYTHONOPTIMIZE",
            ):
                env.pop(key, None)
            system = Path(env.get("SystemRoot", r"C:\Windows"))
            env.update(
                QT_QPA_PLATFORM="windows",
                PYTHONUTF8="1",
                PYTHONNOUSERSITE="1",
                # This qualification drives the French labels the checks are written for.
                FIREBLADE_LANGUAGE="fr",
                LOCALAPPDATA=str(root / "Profil utilisateur"),
                PATH=os.pathsep.join(map(str, [system / "System32", system])),
            )
            code = run_executable(
                [str(exe), "--stress-spec", str(spec), "--stress-report", str(report)],
                cwd=root,
                env=env,
                timeout=2700,
            )
            result = (
                json.loads(report.read_text(encoding="utf-8"))
                if report.exists()
                else dict(status="failed", error="No report")
            )
            print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
            validate_stress(result, code, data)


if __name__ == "__main__":
    main()
