"""Run the folder build from an empty folder, isolated from host Python and Qt."""

import argparse
import hashlib
import json
import os
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

from scripts.windows.build_forensic_tools import PATH_LIMIT, archive_path_budget, path_length
from scripts.windows.qa_process import passed_checks, run_executable

REQUIRED_CHECKS = {
    "advanced_nested_expressions_and_virtual_source_fields",
    "advanced_rule_editor_three_colors_exact_median_icons_fonts_duplicates",
    "argb_layout_pixels_light_dark_and_selection",
    "automatic_multiline_row_heights_and_pinned_scrolling",
    "boolean_cells_bookmark_checkbox_and_timestamp_precision",
    "boolean_expression_multisort_and_cell_formatting",
    "bulk_selection_notes_and_annotated_export",
    "bundled_dotnet_reader_and_custom_functions",
    "bundled_forensic_catalog_and_legacy_excel_dependency",
    "bundled_legacy_clr4_reader_functions_and_automatic_restore",
    "bundled_native_timestamp_precision_and_epoch_boundaries",
    "cancel_import_and_restore_previous_workspace",
    "catscale_families_import_grid_and_case_restore",
    "complete_disk_indexed_group_expansion_and_collapse",
    "dark_theme_actual_glyphs_and_wrapped_tabs",
    "date_period_groups_expand_and_release",
    "derived_export_and_immutable_source_provenance",
    "documented_tle_settings_font_theme_date_format_and_details",
    "embedded_EZ_parsers_and_real_Hayabusa_alerts",
    "gallery_themes_and_isolated_preview",
    "group_summaries_sort_and_exact_large_values",
    "high_priority_layout_and_selection_rendering",
    "linux_logs_compression_journal_binary_grid_and_case_restore",
    "mixed_icon_threshold_units_and_pinned_rendering",
    "mixed_windows_catscale_cases_filters_export_and_restart",
    "native_window_and_user_data_destination",
    "nested_groups_exact_numeric_sort_and_filter",
    "official_plaso_fixture_date_macb_category_and_gui_schema",
    "official_tle_layout_import_and_color_expressions",
    "persistent_cases_unloaded_catalogue_and_session_restore",
    "pinned_columns_share_selection_and_survive_horizontal_scroll",
    "progressive_complete_header_probe_utf8_utf16_utf32",
    "readonly_utf8_bom_crlf_unicode_paths_import",
    "released_file_handle_bookmarks_and_saved_view_reopen",
    "reopen_closed_analysis_retains_view_and_notes",
    "search_all_open_analyses_with_sequential_connections",
    "separate_group_global_footers_and_source_export",
    "shared_rules_column_names_priority_persistence_and_windows_lock",
    "shellbags_webcache_real_parse_import_grid_case_restore",
    "onedir_embedded_guide_defaults_and_licenses",
    "tabs_release_inactive_connection_and_session_restore",
    "text_filter_syntax_and_visible_order_export",
    "timeline_explorer_session_sources_and_tags",
    "tle_xml_layout_export_and_scoped_default_pins",
    "windows_locked_export_and_retry",
    "windows_unicode_clipboard",
    "xlsx_sheet_import_export_and_literal_formulas",
}


def bundle_manifest(folder):
    """Deterministic content inventory of every regular file in an onedir bundle."""
    folder = Path(folder)
    entries = []
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError("Linked resource in bundle: " + str(path))
        if not path.is_file():
            continue
        with path.open("rb") as incoming:
            before = path.stat()
            digest = hashlib.file_digest(incoming, "sha256").hexdigest()
            after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Bundle file changed during verification: " + str(path))
        entries.append(
            dict(
                path=path.relative_to(folder).as_posix(),
                bytes=before.st_size,
                sha256=digest,
            )
        )
    if not entries:
        raise ValueError("Empty bundle")
    return entries


def verify_bundle_archive(archive, expected, *, extraction_roots=()):
    """Compare the decompressed bytes of the exact final archive with the qualified tree."""
    limit = archive_path_budget(*extraction_roots) if extraction_roots else PATH_LIMIT
    wanted = {"Fireblade/" + item["path"]: item for item in expected}
    seen = set()
    with zipfile.ZipFile(archive) as stream:
        for member in stream.infolist():
            if path_length(member.filename.rstrip("/")) > limit:
                raise ValueError(
                    "Archive member path too long for the distribution budget: " + member.filename
                )
            if member.is_dir():
                continue
            target = wanted.get(member.filename)
            if target is None or member.filename in seen or member.file_size != target["bytes"]:
                raise ValueError("Unexpected archive member: " + member.filename)
            with stream.open(member) as incoming:
                digest = hashlib.file_digest(incoming, "sha256").hexdigest()
            if digest != target["sha256"]:
                raise ValueError("Archive member differs from verified bundle: " + member.filename)
            seen.add(member.filename)
    if seen != set(wanted):
        raise ValueError("Archive is missing verified bundle files")
    with Path(archive).open("rb") as incoming:
        return hashlib.file_digest(incoming, "sha256").hexdigest()


@contextmanager
def relocation_directory():
    """Use a private short runner-temp root while retaining Unicode relocation."""
    with tempfile.TemporaryDirectory(prefix="fb-", dir=os.environ.get("RUNNER_TEMP")) as temporary:
        copied = Path(temporary).resolve() / "Application été"
        copied.mkdir()
        yield copied


def verify(executable, report_path, timeout=360):
    if os.name != "nt":
        raise RuntimeError("Ce contrôle doit être exécuté sur Windows.")
    executable, report_path = Path(executable).resolve(), Path(report_path).resolve()
    if not executable.is_file() or report_path.exists():
        raise ValueError("Choisissez un exécutable existant et un nouveau fichier de rapport.")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    from scripts.release import application_version
    from scripts.windows.version_info import pe_is_x64, read_version_resource, version_tuple

    if not pe_is_x64(executable):
        raise ValueError("Expected an AMD64 (x64) Windows PE image")
    version = application_version(Path(__file__).resolve().parents[2])
    resource = read_version_resource(executable)
    expected = list(version_tuple(version))
    if (
        resource["file_version"] != expected
        or resource["product_version"] != expected
        or resource["FileVersion"] != version
        or resource["ProductVersion"] != version
    ):
        raise ValueError("Windows PE version and application version must match")
    manifest = bundle_manifest(executable.parent)
    original_hash = next(item["sha256"] for item in manifest if item["path"] == executable.name)
    inventory_hash = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    environment = os.environ.copy()
    environment["QT_QPA_PLATFORM"] = "windows"
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONNOUSERSITE"] = "1"
    for key in (
        "PYTHONHOME",
        "PYTHONPATH",
        "QT_PLUGIN_PATH",
        "QT_QPA_PLATFORM_PLUGIN_PATH",
        "QML2_IMPORT_PATH",
        "PYTHONOPTIMIZE",
    ):
        environment.pop(key, None)
    system_root = Path(environment.get("SystemRoot", r"C:\Windows"))
    environment["PATH"] = os.pathsep.join(map(str, [system_root / "System32", system_root]))
    with relocation_directory() as copied:
        temporary = copied.parent
        # The product is the folder now: copy it whole and start the exe inside it, so
        # a missing DLL or a plugin left behind fails here and not on a tester's machine.
        target_folder = copied / executable.parent.name
        path_budget = archive_path_budget(copied)
        longest_member = max(
            path_length(executable.parent.name + "/" + entry["path"]) for entry in manifest
        )
        if longest_member > path_budget:
            raise ValueError("Relocated bundle path too long for Windows qualification root")
        shutil.copytree(executable.parent, target_folder)
        target = target_folder / executable.name
        if bundle_manifest(target_folder) != manifest:
            raise ValueError("Relocated bundle is not byte-identical to candidate")
        extraction = temporary / "Cache Windows"
        extraction.mkdir()
        environment["TEMP"] = environment["TMP"] = str(extraction)
        environment["LOCALAPPDATA"] = str(temporary / "Profil utilisateur")
        code = run_executable(
            [str(target), "--self-test-report", str(report_path)],
            cwd=temporary,
            env=environment,
            timeout=timeout,
        )
        if report_path.is_file():
            raw = report_path.read_text(encoding="utf-8")
            try:
                report = json.loads(raw)
            except json.JSONDecodeError:
                report = dict(status="failed", error="Rapport incomplet", report_tail=raw[-3000:])
        else:
            report = dict(status="failed", error="Le processus n’a pas produit de rapport.")
        adjacent = sorted(p.name for p in target_folder.iterdir())
        extraction_cleaned = not list(extraction.glob("_MEI*"))
        relocated_unchanged = (
            bundle_manifest(target_folder) == manifest
            and bundle_manifest(executable.parent) == manifest
        )
        valid = (
            code == 0
            and report.get("status") == "passed"
            and report.get("frozen") is True
            and report.get("platform") == "win32"
            and report.get("pointer_bits") == 64
            and str(report.get("machine", "")).casefold() in ("amd64", "x86_64")
            and report.get("qt_platform") == "windows"
            and report.get("packaging") == "onedir"
            and passed_checks(report, REQUIRED_CHECKS)
            and relocated_unchanged
            and "_internal" in adjacent
            and executable.name in adjacent
            and extraction_cleaned
            and not report.get("ui_errors")
        )
        report["bundle_verification"] = dict(
            status="passed" if valid else "failed",
            exit_code=code,
            executable_sha256=original_hash,
            bundle_contents_sha256=inventory_hash,
            files=manifest,
            relocated_files_verified=relocated_unchanged,
            application_version=version,
            windows_version_resource=resource,
            distribution="folder",
            adjacent_files=adjacent,
            extraction_cleaned=extraction_cleaned,
            relocated_unicode_path=True,
            qualified_extraction_root=str(copied),
            qualified_archive_path_budget=path_budget,
            longest_archive_member=longest_member,
            longest_qualified_windows_path=259 - path_budget + longest_member,
            host_python_paths_removed=True,
        )
        if not valid:
            report["status"] = "failed"
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False), flush=True)
    if not valid:
        raise RuntimeError(f"La vérification Windows a échoué. Rapport : {report_path}")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    verify(args.exe, args.report)


if __name__ == "__main__":
    main()
