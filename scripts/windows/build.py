"""Build and verify one standalone Fireblade.exe on Windows x64."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path

from scripts.windows.verify import bundle_manifest, verify, verify_bundle_archive


def promote_artifacts(pairs):
    """Publish a complete prepared set with rollback, retaining originals until commit.

    Renames are on the destination volume. If a file is locked, leave both the
    new staged files and the prior distribution intact rather than recursively
    deleting a partly locked installation.
    """
    pairs = [(Path(source), Path(target)) for source, target in pairs]
    backups, promoted = [], []
    try:
        for _source, target in pairs:
            if target.exists():
                backup = target.with_name(target.name + ".previous-" + uuid.uuid4().hex)
                os.replace(target, backup)
                backups.append((target, backup))
        for source, target in pairs:
            os.replace(source, target)
            promoted.append((source, target))
    except BaseException as original_error:
        failures = []
        for source, target in reversed(promoted):
            try:
                os.replace(target, source)
            except OSError as exc:
                failures.append(str(exc))
        for target, backup in reversed(backups):
            try:
                os.replace(backup, target)
            except OSError as exc:
                failures.append(f"{backup}: {exc}")
        if failures:
            raise RuntimeError(
                "Build rollback incomplete; retained backups: " + "; ".join(failures)
            ) from original_error
        raise
    else:
        # The new folder and archive are both installed. Only now may generated
        # backups be removed; failure to remove one is explicitly reported.
        for _, backup in backups:
            try:
                if backup.is_dir():
                    shutil.rmtree(backup)
                else:
                    backup.unlink()
            except OSError as exc:
                print(f"Previous generated artifact retained at {backup}: {exc}", flush=True)


def main():
    from scripts.windows.source import compatible_interpreter

    if not compatible_interpreter():
        raise SystemExit(
            "Utilisez Python 3.12 64 bits sur Windows (3.11 et 3.13 également prévus)."
        )
    root = Path(__file__).resolve().parents[2]
    os.chdir(root)
    environment = root / ".venv-build"
    subprocess.run([sys.executable, "-m", "venv", "--clear", str(environment)], check=True)
    python = environment / "Scripts" / "python.exe"
    subprocess.run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--only-binary=:all:",
            "-r",
            "requirements/windows-build.txt",
        ],
        check=True,
    )
    generated = root / "build" / "windows" / "resources"
    staging = root / "build" / "windows" / "output"
    destination = root / "dist"
    if generated.exists():
        shutil.rmtree(generated)
    subprocess.run(
        [
            str(python),
            "-m",
            "scripts.windows.bundle",
            "--root",
            str(root),
            "--destination",
            str(generated),
        ],
        check=True,
    )
    from scripts.windows.build_plugin_host import build as build_host

    host = build_host(root, python)
    shutil.copytree(host.parent, generated / "plugin-host", dirs_exist_ok=True)
    shutil.copy2(
        root / "build/windows/plugin-fixture/Fireblade.PluginFixture.dll",
        generated / "plugin-host/Fireblade.PluginFixture.dll",
    )
    shutil.copy2(
        root / "build/windows/plugin-fixture/Fireblade.PluginFunctionsFixture.dll",
        generated / "plugin-host/Fireblade.PluginFunctionsFixture.dll",
    )
    from scripts.windows.build_forensic_tools import archive_path_budget
    from scripts.windows.build_forensic_tools import build as build_forensic_tools

    build_forensic_tools(root, generated, archive_roots=(staging, destination))
    from scripts.release import application_version
    from scripts.windows.version_info import write_version_file

    version_file = write_version_file(
        root / "build/windows/version-info.txt", application_version(root)
    )
    command = [
        str(python),
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name",
        "Fireblade",
        "--version-file",
        str(version_file),
        "--paths",
        str(root / "src"),
        "--distpath",
        str(staging),
        "--workpath",
        str(root / "build" / "windows" / "pyinstaller"),
        "--specpath",
        str(root / "build" / "windows"),
        "--collect-all",
        "duckdb",
        "--collect-all",
        "lz4",
        "--collect-all",
        "zstandard",
        "--collect-all",
        "backports.zstd",
        "--collect-all",
        "dissect.esedb",
        "--collect-all",
        "dissect.cstruct",
        "--collect-all",
        "dissect.util",
        "--hidden-import",
        "numpy",
        "--hidden-import",
        "decimal",
        "--hidden-import",
        "uuid",
        "--hidden-import",
        "fractions",
    ]
    for package in (
        "dissect.target",
        "dissect.fve",
        "Crypto",
        "dissect.database",
        "dissect.eventlog",
        "dissect.evidence",
        "dissect.hypervisor",
        "dissect.ntfs",
        "dissect.regf",
        "dissect.volume",
        "dissect.fat",
        "dissect.extfs",
        "flow.record",
    ):
        command.extend(["--collect-all", package])
    for source, target in [
        (generated, "resources"),
        (root / "config" / "fireblade.toml", "resources/config"),
        (root / "assets" / "startup", "resources/assets/startup"),
        (root / "docs" / "guides", "resources/docs/guides"),
        (root / "examples" / "ioc", "resources/examples/ioc"),
        (root / "docs" / "assets" / "fireblade-timeline.png", "resources/docs/assets"),
        (root / "docs" / "assets" / "fireblade-ioc-hunt.png", "resources/docs/assets"),
        (root / "docs" / "assets" / "fireblade-coverage.png", "resources/docs/assets"),
        (root / "docs" / "assets" / "fireblade-timeline-correlation.png", "resources/docs/assets"),
        (root / "docs" / "development", "resources/docs/development"),
        (root / "docs" / "validation" / "20261101-compatibilite.md", "resources/docs/validation"),
        (root / "docs" / "validation" / "reports", "resources/docs/validation/reports"),
        (root / "LICENSE", "resources"),
        (root / "tests" / "fixtures" / "tle-exports", "resources/qa/tle-exports"),
        (root / "tests" / "fixtures" / "tle-layouts", "resources/qa/tle-layouts"),
    ]:
        command += ["--add-data", f"{source}{os.pathsep}{target}"]
    for source in json.loads(
        (generated.parent / "runtime-binaries.json").read_text(encoding="utf-8")
    ):
        command += ["--add-binary", f"{source}{os.pathsep}."]
    command.append(str(root / "scripts" / "windows" / "entrypoint.py"))
    subprocess.run(command, check=True)
    # PyInstaller --onedir writes a folder: the exe and everything it needs beside it.
    candidate = staging / "Fireblade" / "Fireblade.exe"
    report_path = root / "artifacts" / "windows-bundle.json"
    verification_report = report_path.with_name("windows-bundle-" + uuid.uuid4().hex + ".json")
    receipt = verify(candidate, verification_report)
    manifest = receipt["bundle_verification"]["files"]
    destination.mkdir(exist_ok=True)
    bundle = destination / "Fireblade"
    archive = destination / ("Fireblade-%s-win64.zip" % application_version(root))
    manifest_path = archive.with_suffix(".manifest.json")
    with tempfile.TemporaryDirectory(prefix=".windows-build-", dir=destination) as temporary:
        temporary = Path(temporary)
        staged_bundle = temporary / bundle.name
        staged_archive = temporary / archive.name
        staged_manifest = temporary / manifest_path.name
        shutil.copytree(candidate.parent, staged_bundle)
        if bundle_manifest(staged_bundle) != manifest:
            raise ValueError("Prepared distribution differs from the verified candidate")
        with zipfile.ZipFile(staged_archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as stream:
            for path in sorted(staged_bundle.rglob("*")):
                stream.write(path, Path("Fireblade") / path.relative_to(staged_bundle))
        extraction_roots = (
            staging,
            destination,
            temporary,
            Path(receipt["bundle_verification"]["qualified_extraction_root"]),
        )
        archive_sha = verify_bundle_archive(
            staged_archive, manifest, extraction_roots=extraction_roots
        )
        receipt["bundle_verification"].update(
            archive=archive.name,
            archive_sha256=archive_sha,
            archive_readback_verified=True,
            archive_path_budget=archive_path_budget(*extraction_roots),
            archive_qualification_roots=[str(directory) for directory in extraction_roots],
        )
        staged_manifest.write_text(
            json.dumps(receipt["bundle_verification"], indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        # Both outputs are complete and the ZIP was read back before the previous
        # build is touched. A rename failure restores the previous artifact set.
        promote_artifacts(
            [
                (staged_bundle, bundle),
                (staged_archive, archive),
                (staged_manifest, manifest_path),
            ]
        )
    verification_report.write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(verification_report, report_path)
    print(f"Application Windows vérifiée : {bundle}")
    print(f"Archive à distribuer : {archive}")


if __name__ == "__main__":
    main()
