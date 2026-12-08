"""Package only after native validation; independently reread every ZIP member."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from scripts.raw_pack.package import (
    ARCHIVE,
    GIB,
    ROOT,
    TAG,
    VALIDATION_METADATA,
    archive_pack,
    digest,
    qualification_source_fingerprint,
    safe_relative,
)
from scripts.test_pack.package import APP_COMMIT, APP_SHA256


def manifest_members(manifest):
    expected = {}
    canonical = {(ROOT + "/MANIFEST.json").casefold()}
    for item in manifest["files"]:
        safe_relative(item["path"])
        name = ROOT + "/" + item["path"]
        if name.casefold() in canonical:
            raise ValueError("Duplicate manifest path: " + name)
        canonical.add(name.casefold())
        expected[name] = item
    return expected


def verify_archive(path):
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        if len(set(name.casefold() for name in names)) != len(names):
            raise ValueError("Duplicate ZIP members")
        for name in names:
            safe_relative(name)
        manifest = json.loads(archive.read(ROOT + "/MANIFEST.json").decode("utf-8"))
        expected = manifest_members(manifest)
        if set(names) != set(expected) | {ROOT + "/MANIFEST.json"}:
            raise ValueError("Undeclared ZIP members")
        raw_bytes = windows_bytes = linux_bytes = 0
        for name, item in expected.items():
            with archive.open(name) as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != item["sha256"] or archive.getinfo(name).file_size != item["bytes"]:
                raise ValueError("ZIP content mismatch: " + name)
            if item["origin"]["kind"] in ("public-native", "synthetic-raw-linux"):
                raw_bytes += item["bytes"]
            if item["path"].startswith("01-Windows/"):
                windows_bytes += item["bytes"]
            if item["origin"]["kind"] == "synthetic-raw-linux":
                linux_bytes += item["bytes"]
        if raw_bytes != manifest["raw_bytes"] or raw_bytes < 3 * GIB:
            raise ValueError("Raw input size was not independently verified")
        if windows_bytes != manifest.get("windows_bytes") or linux_bytes != manifest.get(
            "linux_raw_bytes"
        ):
            raise ValueError("Raw input size subtotal mismatch")
    return manifest


def promote_outputs(directory, outputs):
    """Promote verified files; retain the previous set if a rename fails."""
    for _, target in outputs:
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise ValueError(f"Not a regular pack output: {target.name}")
    backup = Path(tempfile.mkdtemp(prefix=".raw-backup-", dir=directory))
    saved, installed = [], []
    try:
        for index, (source, target) in enumerate(outputs):
            if target.exists():
                previous = backup / str(index)
                target.replace(previous)
                saved.append((previous, target))
            source.replace(target)
            installed.append(target)
    except BaseException as original:
        recovery_errors = []
        for target in reversed(installed):
            try:
                target.unlink()
            except OSError as error:
                recovery_errors.append(str(error))
        for previous, target in reversed(saved):
            try:
                previous.replace(target)
            except OSError as error:
                recovery_errors.append(str(error))
        if recovery_errors:
            raise RuntimeError(
                f"Pack recovery required; remaining previous outputs retained in {backup}: "
                + "; ".join(recovery_errors)
            ) from original
        shutil.rmtree(backup)
        raise
    shutil.rmtree(backup)


def verify_validation_receipt(root, manifest, report):
    if (
        report.get("application_commit") != APP_COMMIT
        or report.get("application_sha256") != APP_SHA256
        or report.get("validation_source_sha256") != qualification_source_fingerprint(manifest)
        or report.get("raw_bytes") != manifest["raw_bytes"]
        or report.get("source_unchanged") is not True
    ):
        raise ValueError("Native validation receipt does not match the current input manifest")
    originals = {
        item["path"]: item
        for item in manifest["files"]
        if item["origin"]["kind"] in ("public-native", "synthetic-raw-linux")
    }
    files = report.get("files") or []
    by_path = {}
    successes = {}
    bytes_with_rows = 0
    for item in files:
        path = item["path"]
        if path in by_path or path not in originals or item["bytes"] != originals[path]["bytes"]:
            raise ValueError("Invalid native validation receipt file inventory")
        by_path[path] = item
        if path.startswith("01-Windows/") and any(run["rows"] > 0 for run in item["runs"]):
            bytes_with_rows += item["bytes"]
        for run in item["runs"]:
            if run["rows"] > 0 and run["status"] in ("complete", "complete_with_warnings"):
                successes.setdefault(run["tool"], set()).add(path)
    required = set(report.get("required_readers") or [])
    readers = set(report.get("readers") or [])
    declared = report.get("successful_readers") or {}
    if (
        not required
        or not required <= readers
        or readers != set(declared)
        or any(path not in successes.get(reader, set()) for reader, path in declared.items())
        or report.get("parsed_input_files") != len(files)
        or not files
        or bytes_with_rows < GIB
        or report.get("native_bytes_with_rows") != bytes_with_rows
    ):
        raise ValueError("Native validation receipt does not qualify all required readers")
    # Check the actual reported rows against the pinned scenario, not just
    # the aggregate status of the report.
    expected_linux = json.loads((root / "SCENARIO-LINUX.json").read_text(encoding="utf-8"))["logs"]
    expected_total = 0
    for expected in expected_linux:
        path, rows = expected["path"], expected["lines"]
        runs = by_path.get(path, {}).get("runs", [])
        if (
            sum(
                run["rows"]
                for run in runs
                if run["tool"] == "CatScale"
                and run["status"] in ("complete", "complete_with_warnings")
            )
            != rows
        ):
            raise ValueError("Native validation receipt differs from pinned Linux input count")
        expected_total += rows
    if report["linux_rows"] != expected_total or any(
        error["path"].startswith("02-Linux-CatScale/") for error in report["errors"]
    ):
        raise ValueError("Native validation receipt has incomplete Linux qualification")


def finalize(directory, publish=False):
    directory = Path(directory).resolve()
    root = directory / ROOT
    report = json.loads((root / "validation-windows.json").read_text(encoding="utf-8"))
    if report["status"] not in ("passed", "completed_with_diagnostics"):
        raise ValueError("Native validation did not finish")
    manifest_path = root / "MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # Reject corruption of the input manifest before refreshing metadata.
    manifest_members(manifest)
    verify_validation_receipt(root, manifest, report)
    expectations = [
        "# Résultats mesurés de ce pack brut",
        "",
        f"Application qualifiée : `{APP_COMMIT}`.",
        "",
        f"Fichiers parsés : {report['parsed_input_files']}. Lignes des journaux Linux : {report['linux_rows']}.",
        f"Lecteurs avec au moins une référence ouverte avec succès : {', '.join(report['readers'])}.",
        "",
        f"Diagnostics publics : {len(report['errors'])} refus/erreurs et {len(report['warnings'])} avertissements ou sorties vides. Ces fichiers ne sont pas comptés comme un parsing réussi.",
        "",
        "Le rapport JSON donne les résultats, comptes, temps et diagnostics par fichier. Les collections publiques conservent leurs variantes et leurs limites. Les assertions du scénario Linux portent sur les comptes exacts de ses journaux bruts et la conservation des sources.",
        "",
        "## Refus de lecteurs observés",
        "",
    ]
    expectations += [
        f"- `{item['path']}` : {item.get('tool', '')} — {item['error']}"
        for item in report["errors"]
    ]
    if not report["errors"]:
        expectations.append("Aucun refus de lecteur observé sur cette exécution.")
    expectations_name = "RESULTATS-ATTENDUS.md"
    expectations_bytes = ("\n".join(expectations) + "\n").encode("utf-8")
    # Preserve original source fingerprints. Derived validation metadata is
    # rebuilt from the current report whenever qualification is repeated.
    by_path = {
        item["path"]: item
        for item in manifest["files"]
        if item["origin"]["kind"] != "validation-metadata"
    }
    for path in sorted(root.rglob("*")):
        if path.is_file() and path != manifest_path:
            name = path.relative_to(root).as_posix()
            if name not in by_path and name not in VALIDATION_METADATA:
                raise ValueError("Unexpected undeclared pack file: " + name)
            if name in VALIDATION_METADATA and name != expectations_name:
                by_path[name] = dict(
                    path=name,
                    bytes=path.stat().st_size,
                    sha256=digest(path),
                    origin=dict(kind="validation-metadata"),
                )
    by_path[expectations_name] = dict(
        path=expectations_name,
        bytes=len(expectations_bytes),
        sha256=hashlib.sha256(expectations_bytes).hexdigest(),
        origin=dict(kind="validation-metadata"),
    )
    manifest["files"] = sorted(by_path.values(), key=lambda item: item["path"])
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    # Build and check the exact new archive before replacing the previous one.
    with tempfile.TemporaryDirectory(prefix=".raw-finalize-", dir=directory) as temporary:
        staging = Path(temporary)
        staged_archive = staging / ARCHIVE
        asset = archive_pack(
            directory,
            target=staged_archive,
            overrides={"MANIFEST.json": manifest_bytes, expectations_name: expectations_bytes},
        )
        verify_archive(staged_archive)
        (staging / "MANIFEST.json").write_bytes(manifest_bytes)
        (staging / expectations_name).write_bytes(expectations_bytes)
        publication = dict(
            status="qualified-with-listed-diagnostics",
            archive=asset,
            raw_bytes=manifest["raw_bytes"],
            windows_bytes=manifest["windows_bytes"],
            linux_raw_bytes=manifest["linux_raw_bytes"],
            files=len(manifest["files"]),
            application_commit=APP_COMMIT,
            parsed_input_files=report["parsed_input_files"],
            linux_rows=report["linux_rows"],
            public_reader_errors=len(report["errors"]),
            public_reader_warnings=len(report["warnings"]),
        )
        (staging / "publication.json").write_text(
            json.dumps(publication, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (staging / "SHA256SUMS.txt").write_text(
            asset["sha256"] + "  " + ARCHIVE + "\n", encoding="ascii"
        )
        notes = (
            f"# Grand pack d’artefacts bruts v1\n\n"
            f"**{manifest['raw_bytes']:,} octets de fichiers bruts après extraction** : "
            f"{manifest['windows_bytes']:,} octets Windows natifs et {manifest['linux_raw_bytes']:,} octets Linux bruts. "
            f"ZIP : {asset['bytes']:,} octets. La compression explique la différence.\n\n"
            "À importer et parser dans Fireblade : MFT, USN, ruches et journaux de registre, EVTX, Prefetch, LNK, Jump Lists, SRUM, Amcache, Windows Timeline, WebCache, Shellbags et journaux Linux auth/syslog/audit. **Aucun CSV d’analyse ni base `.timeline` n’est distribué.**\n\n"
            "Les collections Windows sont des sources publiques indépendantes de laboratoire, sans réécriture des artefacts. Le scénario Linux est synthétique et identifié séparément. Ce n’est pas une acquisition unique ni un incident commun aux collections.\n\n"
            f"Contrôle Windows : {report['parsed_input_files']} fichiers soumis au parsing, {len(report['readers'])} lecteurs avec au moins une référence réussie, {report['linux_rows']} lignes de journaux Linux comptées exactement et empreintes de toutes les sources vérifiées. "
            f"Les corpus publics ont produit **{len(report['errors'])} refus/erreurs** et **{len(report['warnings'])} diagnostics d’avertissement ou de sortie vide** : ils sont conservés dans `validation-windows.json` et `RESULTATS-ATTENDUS.md`, sans les présenter comme des réussites.\n\n"
            "Télécharger le ZIP, lire `LIRE-MOI.md`, puis commencer par un sous-dossier de collecte. Prévoir de l’espace supplémentaire pour les sorties des parseurs et les analyses. Les sources, licences, manifestes et résultats attendus sont inclus.\n\n"
            f"Application de référence : `{APP_COMMIT}`.\n\n"
            f"Workflow : https://github.com/23R0534ZXT/kogarasu/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}\n"
        )
        (staging / "release-notes.md").write_text(notes, encoding="utf-8")
        promote_outputs(
            directory,
            [
                (staging / expectations_name, root / expectations_name),
                (staging / "MANIFEST.json", manifest_path),
                (staged_archive, directory / ARCHIVE),
                (staging / "publication.json", directory / "publication.json"),
                (staging / "SHA256SUMS.txt", directory / "SHA256SUMS.txt"),
                (staging / "release-notes.md", directory / "release-notes.md"),
            ],
        )
    if publish:
        repo = os.environ["GITHUB_REPOSITORY"]
        existing = subprocess.run(
            ["gh", "release", "view", TAG, "--repo", repo], capture_output=True
        )
        if existing.returncode == 0:
            raise ValueError("Raw pack release already exists; use a new pack version")
        subprocess.run(
            [
                "gh",
                "release",
                "create",
                TAG,
                str(directory / ARCHIVE),
                str(directory / "publication.json"),
                str(directory / "SHA256SUMS.txt"),
                str(root / "MANIFEST.json"),
                str(root / "validation-windows.json"),
                str(root / "RESULTATS-ATTENDUS.md"),
                "--draft",
                "--prerelease",
                "--latest=false",
                "--target",
                os.environ["GITHUB_SHA"],
                "--title",
                "Fireblade — grand pack BRUT v1 (3,2 Gio extraits)",
                "--notes-file",
                str(directory / "release-notes.md"),
                "--repo",
                repo,
            ],
            check=True,
        )
        subprocess.run(["gh", "release", "edit", TAG, "--draft=false", "--repo", repo], check=True)
    return publication


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    print(json.dumps(finalize(args.directory, args.publish), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
