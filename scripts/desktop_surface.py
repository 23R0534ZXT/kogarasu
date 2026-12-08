"""Static inventory of the desktop's identifiable user-interface labels.

The parity inventory (`scripts/parity_inventory.py`) reads `addAction`/`addMenu`
calls with literal labels. That misses `QAction('…')` constructors, buttons,
dialog titles and shortcuts, so the count it gives is a floor, not the surface.
This one includes controls and literal setters as well as menus, tabs and
actions. Dynamic labels and repeated contexts still require runtime review.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from collections import Counter
from pathlib import Path

if __package__:
    from .parity_inventory import assigned_widgets, call_name, literal_bindings, string_labels
else:
    from parity_inventory import assigned_widgets, call_name, literal_bindings, string_labels

ACTION_CALLS = {"action", "addAction", "addMenu", "addTab", "addItem", "insertAction", "insertMenu"}
BUTTON_CALLS = {"QPushButton", "QToolButton", "QCheckBox", "QRadioButton", "QCommandLinkButton"}
TITLE_CALLS = {"setWindowTitle"}
# A label that only decorates is not a feature: these are captions and chrome.
SKIP = {
    "text",
    "number",
    "timestamp",
    "value",
    "year",
    "month",
    "day",
}


def literals(node: ast.Call) -> list[str]:
    return string_labels(node)


def collect(paths: list[Path]) -> dict:
    surface = {"action": {}, "button": {}, "dialog": {}, "shortcut": {}, "tab": {}}
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as error:
            raise ValueError(f"Cannot inventory {path}: {error}") from error
        bindings = literal_bindings(tree)
        widgets = assigned_widgets(
            tree, {"QAction": "action", **dict.fromkeys(BUTTON_CALLS, "button")}
        )
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = call_name(node)
            if name in ACTION_CALLS:
                kind = "tab" if name == "addTab" else "action"
            elif name in BUTTON_CALLS:
                kind = "button"
            elif name in TITLE_CALLS:
                kind = "dialog"
            elif name in ("setShortcut", "QShortcut", "setShortcutContext"):
                kind = "shortcut"
            elif name == "QAction":
                kind = "action"
            elif name == "setText" and isinstance(node.func, ast.Attribute):
                kind = widgets.get(ast.unparse(node.func.value))
                if not kind:
                    continue
            else:
                continue
            for label in string_labels(node, bindings):
                if not re.search(r"[A-Za-zÀ-ÿ]", label):
                    continue
                if label.lower() in {item.lower() for item in SKIP}:
                    continue
                surface[kind].setdefault(label, set()).add(path.name)
    return {
        kind: {label: sorted(files) for label, files in sorted(entries.items())}
        for kind, entries in surface.items()
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, default=Path("src/fireblade/ui"))
    parser.add_argument("--out", type=Path, default=Path("/tmp/desktop_surface.json"))
    args = parser.parse_args(argv)
    surface = collect(sorted(args.src.rglob("*.py")))
    args.out.write_text(json.dumps(surface, ensure_ascii=False, indent=1), encoding="utf-8")
    counts = {kind: len(entries) for kind, entries in surface.items()}
    total = len({label for entries in surface.values() for label in entries})
    print("per kind:", counts)
    print("distinct labels:", total, "-> ", args.out)
    per_file = Counter(
        name for entries in surface.values() for files in entries.values() for name in files
    )
    print(
        "declared in:", ", ".join(f"{name} ({count})" for name, count in per_file.most_common(15))
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
