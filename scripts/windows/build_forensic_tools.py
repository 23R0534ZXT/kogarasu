"""Build pinned MIT EZ parsers and stage Hayabusa with rules in the one-file bundle."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path, PurePath


def unpack(archive, destination):
    destination = Path(destination).resolve()
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("Extract into an empty staging directory; existing cache left unchanged")
    with zipfile.ZipFile(archive) as zipped:
        for item in zipped.infolist():
            target = (destination / item.filename).resolve()
            if destination not in target.parents and target != destination:
                raise ValueError("Chemin ZIP hors du dossier de destination")
        zipped.extractall(destination)


def load_evtx_fixture(spec):
    # Public, commit-pinned raw bytes avoid shared unauthenticated API quotas.
    with urllib.request.urlopen(spec["url"], timeout=60) as response:
        sample = response.read()
    if hashlib.sha256(sample).hexdigest() != spec["sha256"]:
        raise ValueError("EVTX de qualification incorrect")
    return sample


ARCHIVE_PREFIX = "Fireblade/_internal/resources/"
PATH_LIMIT = 160
WINDOWS_PATH_LIMIT = 259


def path_length(path):
    """Win32 counts UTF-16 code units, including both halves of non-BMP characters."""
    return len(str(path).encode("utf-16-le")) // 2


def archive_path_budget(*roots):
    """Bound archive-relative paths by every concrete absolute extraction root."""
    roots = [root if isinstance(root, PurePath) else Path(root) for root in roots]
    if not roots or any(not root.is_absolute() for root in roots):
        raise ValueError("Choose concrete absolute Windows qualification roots")
    budget = min(WINDOWS_PATH_LIMIT - path_length(str(root).rstrip("/\\")) - 1 for root in roots)
    if budget < 1:
        raise ValueError("Extraction root leaves no Windows path budget")
    return budget


def _unique(folder, stem, tag, suffix):
    target = folder / f"{stem}-{tag}{suffix}"
    counter = 1
    while target.exists():
        counter += 1
        target = folder / f"{stem}-{tag}{counter}{suffix}"
    return target


def shorten_paths(
    resources, archive_prefix=ARCHIVE_PREFIX, limit=PATH_LIMIT, *, contract_limit=None
):
    """Shorten only independent Hayabusa rule filenames; preserve all other paths.

    A path budget is not permission to move contractually named resources, DLLs,
    map files or license notices. Fail before modifying the tree if such a path
    is too long. A caller may explicitly supply a larger contractual budget
    derived from concrete qualification roots; independent rules keep `limit`.
    """
    resources = Path(resources)
    contract_limit = limit if contract_limit is None else contract_limit
    limit = min(limit, contract_limit)
    prefix_length = path_length(archive_prefix)
    rules = resources / "forensic-tools" / "Hayabusa" / "rules"
    overlong = [
        path
        for path in sorted(resources.rglob("*"))
        if path.is_file()
        and prefix_length + path_length(path.relative_to(resources).as_posix()) > limit
    ]
    overlong_rules = []
    for path in overlong:
        if (
            path.suffix.lower() not in (".yml", ".yaml")
            or not path.is_relative_to(rules)
            or len(path.relative_to(rules).parts) < 2
        ):
            if prefix_length + path_length(path.relative_to(resources).as_posix()) > contract_limit:
                raise ValueError(
                    "Resource path too long; preserve its contractual name: " + str(path)
                )
        else:
            overlong_rules.append(path)
    renamed = {}
    for path in overlong_rules:
        relative = path.relative_to(resources).as_posix()
        # Keep the rule's top-level family and map directly to the final name.
        family = rules / path.relative_to(rules).parts[0]
        budget = limit - prefix_length - path_length(family.relative_to(resources).as_posix()) - 1
        tag = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:10]
        keep = budget - len(tag) - len(path.suffix) - 1
        if keep < 1:
            raise ValueError("Rule family path too long: " + str(family))
        stem, units = [], 0
        for character in path.stem:
            units += 2 if ord(character) > 0xFFFF else 1
            if units > keep:
                break
            stem.append(character)
        target = _unique(family, "".join(stem), tag, path.suffix)
        if prefix_length + path_length(target.relative_to(resources).as_posix()) > limit:
            raise ValueError("Rule path too long after shortening: " + relative)
        path.rename(target)
        renamed[relative] = target.relative_to(resources).as_posix()
    # The ZIP includes directory entries too. Only redundant empty rule
    # directories are removed; other contractual directories must fit.
    for directory in sorted(rules.rglob("*"), key=lambda path: len(path.parts), reverse=True):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
    for path in resources.rglob("*"):
        if prefix_length + path_length(path.relative_to(resources).as_posix()) > contract_limit:
            raise ValueError("Resource path too long in final staging: " + str(path))
    return renamed


def pinned_checkout(spec, destination):
    """A fresh source tree per build; never reuse untracked/patched cache contents."""
    subprocess.run(
        ["git", "clone", "--no-checkout", spec["repository"], str(destination)], check=True
    )
    commit = spec["commit"]
    subprocess.run(["git", "fetch", "origin", commit], cwd=destination, check=True)
    subprocess.run(["git", "checkout", "--detach", commit], cwd=destination, check=True)
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=destination, text=True
    ).strip()
    if revision != commit:
        raise ValueError("Révision du parseur incorrecte")


def build(root, resources, *, archive_roots=()):
    root, resources = Path(root), Path(resources)
    contract_limit = PATH_LIMIT
    if archive_roots:
        contract_limit = min(
            archive_path_budget(*archive_roots),
            archive_path_budget(resources.resolve()) + path_length(ARCHIVE_PREFIX),
        )
    print(
        f"Windows resource path budgets: rules={min(PATH_LIMIT, contract_limit)}, contracts={contract_limit}",
        flush=True,
    )
    cache = root / "build" / "forensic-sources"
    cache.mkdir(parents=True, exist_ok=True)
    # A failed or interrupted old checkout stays untouched and cannot influence
    # this build. Only our private staging tree is cleaned.
    with tempfile.TemporaryDirectory(prefix="run-", dir=cache) as checkout:
        return build_from_checkout(root, resources, Path(checkout), contract_limit=contract_limit)


def build_from_checkout(root, resources, checkout, *, contract_limit=PATH_LIMIT):
    lock = json.loads((root / "config/forensic-toolchain.json").read_text())
    destination = resources / "forensic-tools"
    destination.mkdir(parents=True, exist_ok=True)
    legal = resources / "legal" / "forensic-tools"
    legal.mkdir(parents=True, exist_ok=True)
    for tool in lock["parsers"]:
        source = checkout / tool["name"]
        pinned_checkout(tool, source)
        notice = source / tool["license"]
        if "permission is hereby granted" not in notice.read_text(encoding="utf-8-sig").lower():
            raise ValueError("Licence du parseur à vérifier : " + tool["name"])
        shutil.copy2(notice, legal / (tool["name"] + "-LICENSE.txt"))
        # Offline forensic processing must never submit artifact-derived crash data.
        patched = 0
        for code in source.rglob("*.cs"):
            if any(part in ("obj", "bin", ".git") for part in code.relative_to(source).parts):
                continue
            original = code.read_text(encoding="utf-8-sig")
            updated, count = re.subn(
                r"ExceptionlessClient\.Default\.Startup\([^;]*\);",
                "ExceptionlessClient.Default.Configuration.Enabled = false;",
                original,
            )
            if count:
                code.write_text(updated, encoding="utf-8")
                patched += count
        tool["telemetry_disabled_startups"] = patched
        target = destination / tool["name"]
        subprocess.run(
            [
                "dotnet",
                "publish",
                str(source / tool["project"]),
                "-c",
                "Release",
                "-f",
                "net10.0",
                "-r",
                "win-x64",
                "--self-contained",
                "false",
                "-p:UseAppHost=false",
                "-o",
                str(target),
            ],
            check=True,
        )
        for relative in ("evtx/Maps", "SQLMap/Maps", "BatchExamples", "Plugins"):
            extra = source / relative
            if extra.is_dir():
                shutil.copytree(extra, target / extra.name, dirs_exist_ok=True)
        if not (target / (tool["name"] + ".dll")).is_file():
            raise ValueError("Parseur non publié : " + tool["name"])
        tool["binary_sha256"] = hashlib.sha256(
            (target / (tool["name"] + ".dll")).read_bytes()
        ).hexdigest()
    # Fireblade's offline Shellbags host shares the MIT Registry/ExtensionBlocks
    # readers already used by the EZ engines and the embedded .NET runtime.
    shellbags = lock["shellbags"]
    shellbags["source_commit"] = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()
    subprocess.run(
        [
            "dotnet",
            "publish",
            str(root / shellbags["project"]),
            "-c",
            "Release",
            "-r",
            "win-x64",
            "--self-contained",
            "false",
            "-p:UseAppHost=false",
            "-p:RestoreLockedMode=true",
            "-o",
            str(destination / "Shellbags"),
        ],
        check=True,
    )
    shellbags["binary_sha256"] = hashlib.sha256(
        (destination / "Shellbags" / "Shellbags.dll").read_bytes()
    ).hexdigest()
    for library in shellbags["libraries"]:
        url = (
            library["repository"].replace(
                "https://github.com/", "https://raw.githubusercontent.com/"
            )
            + "/"
            + library["commit"]
            + "/"
            + library["license"]
        )
        with urllib.request.urlopen(url, timeout=60) as response:
            notice = response.read()
        if b"permission is hereby granted" not in notice.lower():
            raise ValueError("Licence Shellbags à vérifier")
        (legal / ("Shellbags-" + library["name"] + "-LICENSE.txt")).write_bytes(notice)
    # Preserve the Apache-licensed public WebCache fixture's source notices.
    for name in ("LICENSE", "NOTICE"):
        url = (
            "https://raw.githubusercontent.com/Sootmark/ese/3570ed9280f73d0d4796ed8979a7a4e30ea022d9/tests/fixtures/plaso/"
            + name
        )
        with urllib.request.urlopen(url, timeout=60) as response:
            (legal / ("WebCache-QA-" + name + ".txt")).write_bytes(response.read())
    plugins = lock["registry_plugins"]
    source = registry_checkout = checkout / "RegistryPlugins"
    pinned_checkout(plugins, source)
    notice = source / plugins["license"]
    if "permission is hereby granted" not in notice.read_text(encoding="utf-8-sig").lower():
        raise ValueError("Licence RegistryPlugins à vérifier")
    shutil.copy2(notice, legal / "RegistryPlugins-LICENSE.txt")
    subprocess.run(
        [
            "dotnet",
            "build",
            str(source / plugins["solution"]),
            "-c",
            "Release",
            "-p:MinVerVersionOverride=2026.10.7",
        ],
        check=True,
    )
    target = destination / "RECmd" / "Plugins"
    target.mkdir(exist_ok=True)
    plugin_names = []
    for node in ET.parse(source / plugins["solution"]).getroot().iter("Project"):
        project = source / node.attrib["Path"]
        name = project.stem
        if not name.startswith("RegistryPlugin."):
            continue
        library = project.parent / "bin" / "Release" / "netstandard2.0" / (name + ".dll")
        if not library.is_file():
            raise ValueError("Plugin de registre non compilé : " + name)
        shutil.copy2(library, target / library.name)
        plugin_names.append(name)
    if not plugin_names:
        raise ValueError("Aucun plugin RECmd construit")
    plugins["included"] = plugin_names
    # Reuse the runtime installed by setup-dotnet, not a runtime on the recipient's PC.
    listing = subprocess.check_output(["dotnet", "--list-runtimes"], text=True)
    candidates = re.findall(r"^Microsoft.NETCore.App (10\.\S+) \[(.+)\]$", listing, re.M)
    if not candidates:
        raise ValueError("Runtime .NET 10 x64 nécessaire à la construction")
    version, shared = candidates[-1]
    runtime_root = Path(shared).parents[1]
    runtime = destination / "dotnet"
    (runtime / "shared" / "Microsoft.NETCore.App").mkdir(parents=True, exist_ok=True)
    shutil.copytree(Path(shared) / version, runtime / "shared" / "Microsoft.NETCore.App" / version)
    shutil.copytree(runtime_root / "host" / "fxr" / version, runtime / "host" / "fxr" / version)
    shutil.copy2(runtime_root / "dotnet.exe", runtime / "dotnet.exe")
    for name in ("LICENSE.txt", "ThirdPartyNotices.txt"):
        if not (runtime_root / name).is_file():
            raise ValueError("Notice .NET absente : " + name)
        shutil.copy2(runtime_root / name, legal / ("dotnet-" + name))
    hayabusa = lock["hayabusa"]
    archive = checkout / "hayabusa.zip"
    with (
        urllib.request.urlopen(hayabusa["url"], timeout=120) as source,
        archive.open("wb") as output,
    ):
        shutil.copyfileobj(source, output)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != hayabusa["sha256"]:
        raise ValueError("Empreinte Hayabusa incorrecte")
    unpack(archive, checkout / "hayabusa")
    binaries = list((checkout / "hayabusa").rglob("*win-x64.exe"))
    if len(binaries) != 1:
        raise ValueError("Binaire Hayabusa x64 ambigu ou absent")
    git_head = binaries[0].parent / "rules" / ".git" / "HEAD"
    if git_head.is_file():
        head = git_head.read_text().strip()
        if head.startswith("ref: refs/"):
            ref = binaries[0].parent / "rules" / ".git" / head[5:]
            if ref.is_file():
                head = ref.read_text().strip()
        if re.fullmatch("[0-9a-f]{40}", head):
            hayabusa["rules_commit"] = head
    lock["dotnet_runtime_version"] = version
    shutil.copytree(
        binaries[0].parent,
        destination / "Hayabusa",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(".git"),
    )
    shutil.copy2(binaries[0], destination / "Hayabusa" / "hayabusa.exe")
    if not (destination / "Hayabusa" / "rules").is_dir():
        raise ValueError("Règles Hayabusa absentes de l’archive ; publication refusée")
    from scripts.windows.bundle import notice_destination

    hayabusa_notices = {}
    for file in (destination / "Hayabusa").rglob("*"):
        if file.is_file() and any(
            s in file.name.casefold() for s in ("license", "copying", "notice")
        ):
            origin = file.relative_to(destination / "Hayabusa").as_posix()
            target = notice_destination(legal / "Hayabusa", origin)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
            hayabusa_notices[origin] = target.relative_to(legal).as_posix()
    (legal / "Hayabusa-notices.json").write_text(
        json.dumps(hayabusa_notices, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    # Provide the corresponding source alongside the bundled AGPL executable.
    source_url = hayabusa["source_url"]
    with (
        urllib.request.urlopen(source_url, timeout=120) as source,
        (destination / "Hayabusa-source.zip").open("wb") as output,
    ):
        shutil.copyfileobj(source, output)
    source_archive = destination / "Hayabusa-source.zip"
    if hashlib.sha256(source_archive.read_bytes()).hexdigest() != hayabusa["source_sha256"]:
        raise ValueError("Empreinte des sources Hayabusa incorrecte")
    with zipfile.ZipFile(source_archive) as zipped:
        license_name = next(
            name
            for name in zipped.namelist()
            if name.endswith("/LICENSE.txt") and name.count("/") == 1
        )
        (legal / "Hayabusa-LICENSE.txt").write_bytes(zipped.read(license_name))
    (legal / "SOURCES.txt").write_text(
        json.dumps(lock, indent=2) + "\nHayabusa source: " + source_url + "\n", encoding="utf-8"
    )
    qa = destination / "qa"
    qa.mkdir(exist_ok=True)
    fixture = lock["evtx_fixture"]["url"]
    sample = load_evtx_fixture(lock["evtx_fixture"])
    (qa / "System.evtx").write_bytes(sample)
    (legal / "QA-SOURCE.txt").write_text(
        "EVTX public de démonstration (DeepBlueCLI), non issu d’une collecte utilisateur.\n"
        + fixture
        + "\n",
        encoding="utf-8",
    )
    registry_samples = checkout / "RECmd" / "RECmd.Test" / "TestFiles" / "DFIRArtifactMuseum"
    registry_qa = qa / "registry"
    registry_qa.mkdir(exist_ok=True)
    for name in ("SYSTEM", "SYSTEM.LOG1", "SYSTEM.LOG2"):
        shutil.copy2(
            registry_samples / "Win11" / "RathbunVM" / (name + ".gz"), registry_qa / (name + ".gz")
        )
    shutil.copy2(registry_samples / "README.md", legal / "Registry-QA-SOURCE.md")
    fixture_license = lock["registry_fixture_license"]
    with urllib.request.urlopen(fixture_license["url"], timeout=60) as response:
        notice = response.read()
    if hashlib.sha256(notice).hexdigest() != fixture_license["sha256"]:
        raise ValueError("Licence DFIR Artifact Museum incorrecte")
    (legal / "DFIR-Artifact-Museum-LICENSE.txt").write_bytes(notice)
    # Inventory the packages used by the published parser outputs and the
    # RegistryPlugin projects whose DLLs are shipped, never unrelated cached versions.
    from scripts.windows.build_plugin_host import resolved_nuget_packages, stage_nuget_notices

    metadata = list(destination.rglob("*.deps.json"))
    for node in ET.parse(registry_checkout / plugins["solution"]).getroot().iter("Project"):
        project = registry_checkout / node.attrib["Path"]
        if project.stem.startswith("RegistryPlugin."):
            assets = project.parent / "obj/project.assets.json"
            if not assets.is_file():
                raise ValueError("Resolved RegistryPlugin metadata missing: " + str(project))
            metadata.append(assets)
    packages = Path(os.environ.get("NUGET_PACKAGES", Path.home() / ".nuget" / "packages"))
    resolved = resolved_nuget_packages(metadata)
    notices = stage_nuget_notices(packages, legal / "NuGet", resources, resolved)
    dependency_file = resources / "legal" / "DEPENDENCIES.json"
    dependencies = json.loads(dependency_file.read_text(encoding="utf-8"))
    dependency_file.write_text(
        json.dumps(dependencies + notices, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    if not (destination / "Shellbags" / "Shellbags.dll").is_file():
        raise ValueError("Hôte Shellbags absent")
    (destination / "manifest.json").write_text(json.dumps(lock, indent=2), encoding="utf-8")
    stage_parser_fixtures(root, destination)
    shortened = shorten_paths(resources, contract_limit=contract_limit)
    if shortened:
        (destination / "shortened-paths.json").write_text(
            json.dumps(shortened, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    # Verify every shipped entry point with only the embedded .NET runtime.
    checks = []
    for tool in lock["parsers"]:
        command = [
            str(runtime / "dotnet.exe"),
            str(destination / tool["name"] / (tool["name"] + ".dll")),
            "--help",
        ]
        result = subprocess.run(
            command, cwd=destination / tool["name"], capture_output=True, text=True, timeout=60
        )
        if result.returncode:
            raise ValueError(
                "Moteur intégré inutilisable : " + tool["name"] + " " + result.stderr[-2000:]
            )
        checks.append(dict(tool=tool["name"], help_passed=True))
    command = [
        str(runtime / "dotnet.exe"),
        str(destination / "Shellbags" / "Shellbags.dll"),
        "--help",
    ]
    subprocess.run(command, cwd=destination / "Shellbags", check=True, timeout=60)
    checks.append(dict(tool="Shellbags", help_passed=True))
    result = subprocess.run(
        [str(destination / "Hayabusa" / "hayabusa.exe"), "dfir-timeline", "--help"],
        cwd=destination / "Hayabusa",
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode or "--no-wizard" not in result.stdout:
        raise ValueError("Contrat CLI Hayabusa non vérifié")
    checks.append(dict(tool="Hayabusa", help_passed=True))
    (destination / "verification.json").write_text(json.dumps(checks, indent=2), encoding="utf-8")
    return destination


def stage_parser_fixtures(root, destination):
    """Pinned public examples, hashed after decompression; no user evidence."""
    import gzip

    for config, group in [
        ("forensic-qa-fixtures.json", "matrix"),
        ("forensic-browser-qa-fixtures.json", "browser"),
    ]:
        entries = json.loads((Path(root) / "config" / config).read_text())
        for item in entries:
            with urllib.request.urlopen(item["url"], timeout=90) as response:
                data = response.read()
            if item["compression"] == "gzip":
                data = gzip.decompress(data)
            if hashlib.sha256(data).hexdigest() != item["sha256"]:
                raise ValueError("Échantillon de qualification modifié : " + item["tool"])
            target = Path(destination) / "qa" / group / item["tool"] / item["name"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        (Path(destination) / "qa" / (group + "-sources.json")).write_text(
            json.dumps(entries, indent=2), encoding="utf-8"
        )
