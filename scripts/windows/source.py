"""Windows source launcher: standard library only until the environment is ready."""

import json
import os
import platform
import struct
import subprocess
import sys
from pathlib import Path


def runtime_pins(requirements):
    pins = {}
    for line in Path(requirements).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        name, sep, version = line.partition("==")
        if not sep or not name.strip() or not version.strip():
            raise ValueError("Expected a pinned runtime requirement: " + line)
        pins[name.strip()] = version.strip()
    if not pins:
        raise ValueError("Empty runtime requirements")
    return pins


def compatible_interpreter():
    return (
        os.name == "nt"
        and struct.calcsize("P") == 8
        and platform.machine().casefold() in ("amd64", "x86_64")
        and (3, 11) <= sys.version_info[:2] < (3, 14)
    )


def probe_runtime(python, requirements):
    probe = """
import importlib.metadata as metadata, json, os, platform, struct, sys
if (os.name != 'nt' or struct.calcsize('P') != 8
        or platform.machine().lower() not in ('amd64', 'x86_64')
        or not (3, 11) <= sys.version_info[:2] < (3, 14)):
    sys.exit(2)
for name, version in json.loads(sys.argv[1]).items():
    try:
        installed = metadata.version(name)
    except metadata.PackageNotFoundError:
        sys.exit(1)
    if installed != version:
        sys.exit(1)
"""
    result = subprocess.run(
        [str(python), "-c", probe, json.dumps(runtime_pins(requirements))],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode == 2:
        raise RuntimeError(
            "The existing .venv is not a compatible Windows x64 Python; replace it explicitly."
        )
    if result.returncode:
        return False
    return (
        subprocess.run(
            [str(python), "-m", "pip", "check"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        == 0
    )


def main():
    if not compatible_interpreter():
        raise SystemExit("Python 3.12 64 bits sur Windows est recommandé.")
    root = Path(__file__).resolve().parents[2]
    os.chdir(root)
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        from scripts.windows.build import main as build

        build()
        return
    arguments = sys.argv[2:] if len(sys.argv) > 1 and sys.argv[1] == "run" else sys.argv[1:]
    python = root / ".venv" / "Scripts" / "python.exe"
    if not python.exists():
        subprocess.run([sys.executable, "-m", "venv", str(root / ".venv")], check=True)
    requirements = root / "requirements" / "runtime.txt"
    if not probe_runtime(python, requirements):
        subprocess.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--only-binary=:all:",
                "-r",
                "requirements/runtime.txt",
            ],
            check=True,
        )
        if not probe_runtime(python, requirements):
            raise RuntimeError("Runtime environment does not match the complete requirements lock")
    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONPATH"] = str(root / "src")
    raise SystemExit(subprocess.call([str(python), "-m", "fireblade", *arguments], env=environment))


if __name__ == "__main__":
    main()
