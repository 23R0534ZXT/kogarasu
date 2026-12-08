"""Build the optional self-contained .NET reader host for the onefile bundle."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path


def resolved_nuget_packages(metadata_paths):
    """The package versions selected by the actual .NET restore/publish graph."""
    packages = set()
    for path in metadata_paths:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for key, library in data.get("libraries", {}).items():
            if library.get("type") == "package":
                name, version = key.rsplit("/", 1)
                packages.add((name.casefold(), version.casefold()))
        for framework in data.get("project", {}).get("frameworks", {}).values():
            for dependency in framework.get("downloadDependencies", []):
                version = re.fullmatch(r"\[([^,\]]+),\s*([^\]]+)\]", dependency["version"])
                if version is None or version[1] != version[2]:
                    raise ValueError("Unpinned resolved package download: " + dependency["name"])
                packages.add((dependency["name"].casefold(), version[1].casefold()))
    return packages


def stage_nuget_notices(cache, legal, generated, resolved):
    from scripts.windows.bundle import notice_destination

    cache, legal = Path(cache), Path(legal)
    packages = []
    for name, version in sorted(resolved):
        directory = cache / name / version
        if not directory.is_dir():
            raise ValueError("Resolved NuGet package missing from cache: " + name + "/" + version)
        notices = []
        for file in sorted(directory.rglob("*")):
            if not file.is_file() or not (
                file.suffix.lower() == ".nuspec"
                or file.name.casefold().startswith(("license", "licence", "notice", "copying"))
            ):
                continue
            target = notice_destination(
                legal / name / version, file.relative_to(directory).as_posix()
            )
            # Long package IDs should not force contractual notice paths to move.
            if len(target.relative_to(generated).as_posix()) > 125:
                target = notice_destination(legal, file.relative_to(cache).as_posix())
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
            notices.append(target.relative_to(generated / "legal").as_posix())
        packages.append(
            dict(
                name=name,
                version=version,
                notices=notices,
                license="See package declarations and notices",
                scope="resolved NuGet restore/publish graph",
            )
        )
    return packages


def build(root, python=None):
    root = Path(root).resolve()
    dotnet = os.environ.get("FIREBLADE_DOTNET") or shutil.which("dotnet")
    if not dotnet:
        raise RuntimeError("Installer le SDK .NET 10 pour construire l’hôte de plugins intégré")
    output = root / "build/windows/plugin-host"
    fixture = root / "build/windows/plugin-fixture"
    for directory in (output, fixture):
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True)
    project = root / "src/fireblade/plugin_host/Fireblade.PluginHost.csproj"
    subprocess.run(
        [
            dotnet,
            "publish",
            str(project),
            "-c",
            "Release",
            "-r",
            "win-x64",
            "--self-contained",
            "true",
            "-p:DebugType=none",
            "-p:IncludeAllContentForSelfExtract=true",
            "-o",
            str(output),
        ],
        check=True,
    )
    subprocess.run(
        [
            dotnet,
            "build",
            str(project.parent / "qa/Fixture.csproj"),
            "-c",
            "Release",
            "-p:DebugType=none",
            "-o",
            str(fixture),
        ],
        check=True,
    )
    subprocess.run(
        [
            dotnet,
            "build",
            str(project.parent / "qa_other/Fixture.csproj"),
            "-c",
            "Release",
            "-p:DebugType=none",
            "-o",
            str(fixture),
        ],
        check=True,
    )
    legacy = output / "legacy"
    legacy_fixture = root / "build/windows/plugin-legacy-fixture"
    subprocess.run(
        [
            dotnet,
            "build",
            str(project.parent / "legacy/Fireblade.LegacyHost.csproj"),
            "-c",
            "Release",
            "-p:DebugType=none",
            "-o",
            str(legacy),
        ],
        check=True,
    )
    subprocess.run(
        [
            dotnet,
            "build",
            str(project.parent / "qa_legacy/Fixture.csproj"),
            "-c",
            "Release",
            "-p:DebugType=none",
            "-o",
            str(legacy_fixture),
        ],
        check=True,
    )
    shutil.copy2(
        legacy_fixture / "Fireblade.LegacyFixture.dll", legacy / "Fireblade.LegacyFixture.dll"
    )
    host = output / "Fireblade.PluginHost.exe"
    subprocess.run([str(host), "--self-test"], check=True, timeout=120)
    import sys

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(root / "src")
    subprocess.run(
        [
            str(python or sys.executable),
            "-m",
            "scripts.windows.verify_plugin_host",
            "--host",
            str(host),
            "--fixture",
            str(fixture / "Fireblade.PluginFixture.dll"),
        ],
        env=environment,
        check=True,
        timeout=120,
    )
    subprocess.run(
        [
            str(python or sys.executable),
            "-m",
            "scripts.windows.verify_upstream_plugin",
            "--host",
            str(host),
            "--out",
            str(root / "artifacts/windows-upstream-plugin.json"),
        ],
        env=environment,
        check=True,
        timeout=360,
    )
    subprocess.run(
        [
            str(python or sys.executable),
            "-m",
            "scripts.windows.verify_legacy_plugin",
            "--host",
            str(host),
            "--legacy",
            str(legacy / "Fireblade.LegacyHost.exe"),
            "--fixture",
            str(legacy / "Fireblade.LegacyFixture.dll"),
        ],
        env=environment,
        check=True,
        timeout=120,
    )
    generated = root / "build/windows/resources"
    legal = generated / "legal/dotnet"
    legal.mkdir(parents=True, exist_ok=True)
    cache_output = subprocess.check_output(
        [dotnet, "nuget", "locals", "global-packages", "--list"], text=True
    )
    cache = Path(
        next(
            line.split(": ", 1)[1]
            for line in cache_output.splitlines()
            if line.startswith("global-packages:")
        )
    )
    projects = [
        project,
        project.parent / "qa/Fixture.csproj",
        project.parent / "qa_other/Fixture.csproj",
        project.parent / "legacy/Fireblade.LegacyHost.csproj",
        project.parent / "qa_legacy/Fixture.csproj",
    ]
    assets = [p.parent / "obj/project.assets.json" for p in projects]
    missing = [path for path in assets if not path.is_file()]
    if missing:
        raise RuntimeError("Resolved .NET project metadata missing: " + repr(missing))
    resolved = resolved_nuget_packages([*assets, *output.rglob("*.deps.json")])
    packages = stage_nuget_notices(cache, legal, generated, resolved)
    if not any(
        "netcore" in p["name"] and "runtime" in p["name"] and p["notices"] for p in packages
    ) or not any(
        "windowsdesktop" in p["name"] and "runtime" in p["name"] and p["notices"] for p in packages
    ):
        raise RuntimeError("Licences des runtimes .NET résolus introuvables")
    metadata = generated / "legal/DEPENDENCIES.json"
    items = json.loads(metadata.read_text(encoding="utf-8"))
    metadata.write_text(json.dumps(items + packages, indent=2), encoding="utf-8")
    info_path = generated / "build/build-info.json"
    info = json.loads(info_path.read_text(encoding="utf-8"))
    info["plugin_host"] = dict(
        framework="net10.0-windows",
        self_contained=True,
        sdk=subprocess.check_output([dotnet, "--version"], text=True).strip(),
    )
    info_path.write_text(json.dumps(info, indent=2), encoding="utf-8")
    return host


if __name__ == "__main__":
    build(Path(__file__).resolve().parents[2])
