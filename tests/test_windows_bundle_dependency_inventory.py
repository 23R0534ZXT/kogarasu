"""Installed wheel aliases must retain the runtime lock's inventory identities."""

import json
from importlib.metadata import Distribution

from scripts.windows import bundle


def test_staged_notices_use_declared_runtime_names_for_installed_wheel_aliases(
    tmp_path, monkeypatch
):
    root = tmp_path / "checkout"
    requirements = root / "requirements"
    requirements.mkdir(parents=True)
    (requirements / "runtime.txt").write_text(
        "PySide6-Essentials==6.12.0\ndissect.util==3.24\n", encoding="utf-8"
    )
    (root / "pyproject.toml").write_text('[project]\nversion = "0.18.2"\n', encoding="utf-8")
    (root / "licenses").mkdir()
    interpreter = tmp_path / "interpreter"
    interpreter.mkdir()
    (interpreter / "LICENSE.txt").write_bytes(b"Python fixture notice\n")
    installed = tmp_path / "site-packages"
    installed.mkdir()
    distributions = {}
    fixture_notices = {}
    for requirement, metadata_name, version, requires in (
        ("PySide6-Essentials", "PySide6_Essentials", "6.12.0", "shiboken6==6.12.0"),
        ("dissect.util", "dissect.util", "3.24", None),
        ("shiboken6", "shiboken6", "6.12.0", None),
        ("pyinstaller", "pyinstaller", "6.22.3", None),
    ):
        folder = installed / (metadata_name + "-" + version + ".dist-info")
        license_file = folder / "licenses" / "LICENSE.txt"
        license_file.parent.mkdir(parents=True)
        notice = (metadata_name + " fixture notice\n").encode("utf-8")
        license_file.write_bytes(notice)
        metadata = f"Metadata-Version: 2.4\nName: {metadata_name}\nVersion: {version}\n"
        if requires:
            metadata += "Requires-Dist: " + requires + "\n"
        (folder / "METADATA").write_text(metadata, encoding="utf-8")
        (folder / "RECORD").write_text(
            f"{folder.name}/METADATA,,\n{folder.name}/licenses/LICENSE.txt,,\n",
            encoding="utf-8",
        )
        distributions[requirement] = Distribution.at(folder)
        fixture_notices[requirement] = notice
    # Keep dependency resolution and file collection real; replace only the
    # installed environment lookup and the Windows-only DLL probe.
    monkeypatch.setattr(bundle, "distribution", distributions.__getitem__)
    monkeypatch.setattr(bundle.sys, "base_prefix", str(interpreter))
    monkeypatch.setattr(bundle, "runtime_binaries", lambda: [])
    resources = tmp_path / "resources"

    bundle.stage_resources(root, resources)

    dependencies = json.loads((resources / "legal/DEPENDENCIES.json").read_text(encoding="utf-8"))
    assert {(item["name"], item["version"]) for item in dependencies} == {
        ("PySide6-Essentials", "6.12.0"),
        ("dissect.util", "3.24"),
        ("shiboken6", "6.12.0"),
        ("pyinstaller", "6.22.3"),
    }
    for item in dependencies:
        assert len(item["notices"]) == 1
        notice = resources / "legal" / item["notices"][0]
        assert notice.read_bytes() == fixture_notices[item["name"]]
    info = json.loads((resources / "build/build-info.json").read_text(encoding="utf-8"))
    assert info["runtime_requirements"] == {
        "PySide6-Essentials": "6.12.0",
        "dissect.util": "3.24",
    }
    assert {(item["name"], item["version"]) for item in info["dependencies"]} == {
        ("PySide6-Essentials", "6.12.0"),
        ("dissect.util", "3.24"),
        ("shiboken6", "6.12.0"),
        ("pyinstaller", "6.22.3"),
    }
