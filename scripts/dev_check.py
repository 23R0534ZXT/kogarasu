"""Every gate a change must pass, behind one command.

    python -m scripts.dev_check              # version, lint, smoke, full suite
    python -m scripts.dev_check --quick      # version, lint, smoke (no suite)
    python -m scripts.dev_check --platform offscreen

The suite runs on the platform the application targets: on Windows the offscreen
Qt plugin has no font database, so pixel and layout tests fail for reasons that
have nothing to do with the change.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# La suite et le smoke écrivent leurs fichiers de test sans préciser d'encodage :
# sous Windows le défaut est la page de code locale (cp1252), et les caractères
# accentués sortent dans un autre encodage que celui que le code lit. La CI est en
# UTF-8, donc le forcer ici fait tourner la porte locale dans les mêmes conditions.
UTF8_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def run(command, env=None):
    print("$ " + " ".join(command), flush=True)
    result = subprocess.run(command, cwd=ROOT, env=env)
    if result.returncode:
        raise SystemExit(f"ECHEC : {' '.join(command)} (code {result.returncode})")


def check_version():
    """The tag, the package and the build must never disagree."""
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    match = re.search(
        r'__version__\s*=\s*"([^"]+)"',
        (ROOT / "src/fireblade/__init__.py").read_text(encoding="utf-8"),
    )
    if match is None:
        raise SystemExit("ECHEC : __version__ absent de src/fireblade/__init__.py")
    declared = match.group(1)
    if version != declared:
        raise SystemExit(f"ECHEC : pyproject {version} != paquet {declared}")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit(f"ECHEC : version non X.Y.Z : {version}")
    print(f"version {version} : pyproject et paquet d'accord")


def check_lint():
    """ruff as an executable when one is installed, otherwise through the interpreter.

    `python -m ruff` only works when ruff sits in that interpreter's own environment:
    it resolves ruff.exe next to the running python. A gate that dies on a missing
    shim lint nothing at all, so the executable is looked up first, on PATH and next
    to the interpreter.
    """
    executable = shutil.which("ruff") or shutil.which("ruff", path=str(Path(sys.executable).parent))
    command = [executable] if executable else [sys.executable, "-m", "ruff"]
    run([*command, "check", "src", "scripts", "tests"])


def check_client_syntax():
    """The Host's client is JavaScript, and ruff does not read a line of it.

    One stray token in app.js left the whole Host window inert — the page rendered,
    no script ran, the case list stayed empty — while every pytest test was green.
    node is the only parser available here; without it the gate says so instead of
    pretending the client was checked.
    """
    scripts = sorted((ROOT / "src" / "fireblade" / "web" / "static").glob("*.js"))
    node = shutil.which("node")
    if not node:
        print("ATTENTION : node absent du PATH, le client JavaScript n'est pas verifie")
        return
    for script in scripts:
        run([node, "--check", str(script)])
    print(f"client JavaScript : {len(scripts)} fichier(s) sans erreur de syntaxe")


def check_smoke():
    """A real window, not just an import: the menus, panels and docks are built."""
    code = (
        "from PySide6.QtWidgets import QApplication\n"
        "app = QApplication([])\n"
        "from fireblade.ui.app import Window\n"
        "window = Window(require_case=False)\n"
        "assert window.windowTitle() == 'Fireblade', window.windowTitle()\n"
        "assert len(window.menuBar().actions()) >= 5\n"
        "window.close()\n"
        "print('fenêtre principale construite')\n"
    )
    run([sys.executable, "-c", code], env=dict(os.environ, QT_QPA_PLATFORM="offscreen", **UTF8_ENV))


def check_tests(platform):
    import tempfile

    # Isolate each run. Pytest may clear --basetemp before use, so it must
    # never point at a shared directory or another checkout's output.
    print(f"suite complète, plateforme Qt = {platform}", flush=True)
    with tempfile.TemporaryDirectory(prefix="kogarasu-tests-") as work:
        run(
            [sys.executable, "-m", "pytest", "-q", f"--basetemp={Path(work) / 'pytest'}"],
            env=dict(os.environ, QT_QPA_PLATFORM=platform, **UTF8_ENV),
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Vérifications avant commit")
    parser.add_argument("--quick", action="store_true", help="sans la suite de tests")
    parser.add_argument("--platform", default="windows", help="QT_QPA_PLATFORM pour la suite")
    options = parser.parse_args(argv)
    check_version()
    check_lint()
    check_client_syntax()
    check_smoke()
    if not options.quick:
        check_tests(options.platform)
    print("\nTOUT EST VERT")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
