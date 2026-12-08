"""Inventory statically identifiable labels of the desktop edition's commands.

Reads literal and uniquely bound labels of Qt actions, including the main menu's
``action(menu, label, handler, ...)`` helper. Dynamic runtime controls and repeated
labels in different contexts still need an interactive inventory; this is not proof
that the Host implements every command.

    python scripts/parity_inventory.py --src src/fireblade/ui --out docs/development/PARITY.md
"""

from __future__ import annotations

import argparse
import ast
import re
from collections import Counter
from pathlib import Path

ACTION_CALLS = {
    "action",
    "QAction",
    "addAction",
    "addMenu",
    "addTab",
    "addItem",
    "insertAction",
    "insertMenu",
}


def call_name(node):
    return getattr(node.func, "attr", "") or getattr(node.func, "id", "")


def text_value(node, bindings=None):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip()
    if isinstance(node, ast.Name):
        return (bindings or {}).get(node.id)
    if (
        isinstance(node, ast.Call)
        and call_name(node) in ("translate", "QKeySequence")
        and node.args
    ):
        return text_value(node.args[0], bindings)
    return None


def literal_bindings(tree):
    """Use only unambiguous, statically bound strings; do not invent dynamic labels."""
    values = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    values.setdefault(target.id, set()).add(text_value(node.value))
    return {
        name: next(iter(items))
        for name, items in values.items()
        if len(items) == 1 and None not in items
    }


def string_labels(node: ast.Call, bindings=None) -> list[str]:
    """Inspect the label arguments, never strings buried in callback expressions."""
    name = call_name(node)
    if name in ("action", "insertAction", "insertMenu"):
        candidates = node.args[1:2]
    elif name == "addTab":
        candidates = node.args[1:3]
    elif name in (
        "addAction",
        "QAction",
        "QPushButton",
        "QToolButton",
        "QCheckBox",
        "QRadioButton",
        "QCommandLinkButton",
        "addItem",
    ):
        # Qt overloads can put an icon before the label. The first resolved
        # positional label is enough; subsequent strings may be callback keys.
        candidates = node.args[:2]
    else:
        candidates = node.args[:1]
    candidates = [
        *candidates,
        *(kw.value for kw in node.keywords if kw.arg in ("text", "title", "label")),
    ]
    for expr in candidates:
        text = text_value(expr, bindings)
        if text and 2 <= len(text) <= 160 and not text.startswith(("fireblade", "%")):
            return [text]
    return []


def assigned_widgets(tree, constructors):
    result = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
            kind = constructors.get(call_name(node.value))
            if kind:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    result[ast.unparse(target)] = kind
    return result


def collect(paths: list[Path]) -> dict[str, list[str]]:
    found: dict[str, set[str]] = {}
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError) as error:
            raise ValueError(f"Cannot inventory {path}: {error}") from error
        bindings = literal_bindings(tree)
        widgets = assigned_widgets(tree, {"QAction": "action"})
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = call_name(node)
            if name not in ACTION_CALLS:
                if not (
                    name == "setText"
                    and isinstance(node.func, ast.Attribute)
                    and widgets.get(ast.unparse(node.func.value)) == "action"
                ):
                    continue
            for label in string_labels(node, bindings):
                if not re.search(r"[A-Za-zÀ-ÿ]", label):
                    continue
                if label in {"text", "number", "timestamp", "value", "year", "month", "day"}:
                    continue
                found.setdefault(label, set()).add(path.name)
    return {label: sorted(files) for label, files in sorted(found.items())}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, default=Path("src/fireblade/ui"))
    parser.add_argument("--out", type=Path, default=Path("docs/development/PARITY.md"))
    parser.add_argument(
        "--host",
        type=Path,
        default=None,
        help="markdown file listing the labels the Host edition already covers, one per line",
    )
    args = parser.parse_args(argv)

    entries = collect(sorted(args.src.rglob("*.py")))
    covered = set()
    if args.host and args.host.is_file():
        covered = {
            line.strip()
            for line in args.host.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        }

    files = Counter(name for names in entries.values() for name in names)
    lines = [
        "# Desktop → Host parity",
        "",
        "Generated by `scripts/parity_inventory.py` from statically identifiable Qt labels.",
        "Repeated labels may refer to more than one action, and runtime labels are not",
        "necessarily discoverable. This inventory is not a full behavioral parity test.",
        "",
        f"- commands found: **{len(entries)}**",
        f"- covered by Host: **{len([entry for entry in entries if entry in covered])}**",
        "- declared in: "
        + ", ".join(f"`{name}` ({count})" for name, count in files.most_common(12)),
        "",
        "| | command | declared in |",
        "| --- | --- | --- |",
    ]
    for label, names in entries.items():
        tick = "x" if label in covered else " "
        lines.append(f"| [{tick}] | {label} | {', '.join(names)} |")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(entries)} commands -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
