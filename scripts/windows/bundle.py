"""Collect embedded metadata and installed license notices from the build venv."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tomllib
from importlib.metadata import distribution
from pathlib import Path

from scripts.windows.source import runtime_pins

# Start with the complete pinned runtime, plus the build tool. The dependency
# closure below is taken from installed distribution metadata, not a hand list.
ROOT = Path(__file__).resolve().parents[2]
DISTRIBUTIONS = (*runtime_pins(ROOT / "requirements/runtime.txt"), "pyinstaller")


def resolved_distributions(names):
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    pending = list(names)
    resolved = {}
    while pending:
        name = pending.pop()
        key = canonicalize_name(name)
        if key in resolved:
            continue
        installed = distribution(name)
        resolved[key] = installed
        for value in installed.requires or []:
            requirement = Requirement(value)
            if requirement.marker is None or requirement.marker.evaluate({"extra": ""}):
                pending.append(requirement.name)
    return [resolved[key] for key in sorted(resolved)]


def notice_destination(folder, relative):
    """Allocate short explicit paths before the manifest is created."""
    relative = str(relative).replace("\\", "/")
    tag = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:12]
    name = Path(relative).name
    suffix = Path(name).suffix[:8]
    return folder / (Path(name).stem[:32] + "-" + tag + suffix)


RUNTIME_DLLS = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll")


def source_revision(root):
    try:
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        return revision, bool(status)
    except (OSError, subprocess.SubprocessError):
        return os.environ.get("GITHUB_SHA"), None


def runtime_binaries():
    directories = [
        Path(sys.base_prefix),
        Path(sys.prefix),
        Path(distribution("PySide6-Essentials").locate_file("PySide6")),
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32",
    ]
    binaries = []
    for name in RUNTIME_DLLS:
        source = next(
            (directory / name for directory in directories if (directory / name).is_file()), None
        )
        if source is None:
            raise RuntimeError(f"Bibliothèque Windows nécessaire à intégrer introuvable : {name}")
        binaries.append(str(source))
    return binaries


def stage_resources(root, destination):
    from packaging.utils import canonicalize_name

    root, destination = Path(root).resolve(), Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    legal = destination / "legal"
    shutil.copytree(root / "licenses", legal, dirs_exist_ok=True)
    pinned = runtime_pins(root / "requirements/runtime.txt")
    declared_names = {canonicalize_name(name): name for name in pinned}
    packages = []
    for installed in resolved_distributions((*pinned, "pyinstaller")):
        # Wheel metadata may spell PySide6-Essentials as PySide6_Essentials.
        # Keep the declared identity, including dots in names such as dissect.util.
        name = declared_names.get(
            canonicalize_name(installed.metadata["Name"]), installed.metadata["Name"]
        )
        notices = []
        for file in installed.files or []:
            license_file = any(
                part.casefold() in ("licenses", "licences") for part in file.parts
            ) or file.name.casefold().startswith(
                ("license", "licence", "copying", "copyright", "notice")
            )
            source = installed.locate_file(file)
            if license_file and source.is_file():
                target = notice_destination(legal / name, file)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                notices.append(str(target.relative_to(legal)).replace("\\", "/"))
        packages.append(
            dict(
                name=name,
                version=installed.version,
                license=installed.metadata.get("License-Expression")
                or installed.metadata.get("License"),
                notices=notices,
                scope="resolved Python build environment",
            )
        )
    for name in ("LICENSE.txt", "LICENSE"):
        source = Path(sys.base_prefix) / name
        if source.is_file():
            shutil.copy2(source, legal / "PYTHON-LICENSE.txt")
            break
    else:
        raise RuntimeError(
            "La licence de l’interpréteur Python est introuvable dans son installation."
        )
    (legal / "DEPENDENCIES.json").write_text(
        json.dumps(packages, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    revision, modified = source_revision(root)
    info = dict(
        application="Fireblade",
        version=version,
        platform="Windows x64",
        packaging="onedir",
        python=sys.version.split()[0],
        machine=platform.machine(),
        source_commit=revision,
        source_modified=modified,
        maturity="prototype",
        dependencies=[dict(name=p["name"], version=p["version"]) for p in packages],
        runtime_requirements=pinned,
    )
    (destination / "build").mkdir(exist_ok=True)
    (destination / "build" / "build-info.json").write_text(
        json.dumps(info, indent=2), encoding="utf-8"
    )
    (destination.parent / "runtime-binaries.json").write_text(
        json.dumps(runtime_binaries(), indent=2), encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    stage_resources(args.root, args.destination)


if __name__ == "__main__":
    main()
