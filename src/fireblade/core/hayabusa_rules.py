"""Editing Hayabusa detection rules without ever touching the delivered pack.

The pack ships 5019 rules under ``resources/forensic-tools/Hayabusa/rules``. An analyst who
wants a rule to fire on their environment must change it *for this machine*, and the next
run must use the change — without editing a file that the next update overwrites.

The model is a copy-on-write one:

- a user folder holds the rules the analyst edited, as overrides by file name;
- a state file holds the rules the analyst switched off;
- before each run, Fireblade builds an effective rules folder out of hard links to the pack,
  replaces the overridden files and leaves the disabled ones out, then hands that folder to
  Hayabusa with ``-r``. The pack itself is never written.

A rule is validated for the keys Hayabusa needs before it is accepted; the full YAML
grammar is Hayabusa's job, and a rule it refuses is reported by the run like any other
failure.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
from pathlib import Path

_write_lock = threading.RLock()
MAX_RULE_BYTES = 256 * 1024
RULE_SUFFIXES = (".yml", ".yaml")
REQUIRED_KEYS = ("title", "author", "date", "id", "status", "level")
KNOWN_KEYS = (
    "title",
    "id",
    "status",
    "description",
    "author",
    "date",
    "modified",
    "level",
    "tags",
    "logsource",
    "detection",
    "falsepositives",
    "references",
    "ruletype",
    "details",
    "related",
)


def user_root(base=None):
    """Where the analyst's overrides live; never inside the installed pack."""
    if base is not None:
        return Path(base)
    root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.local/share")
    return Path(root) / "Fireblade" / "Rules" / "Hayabusa"


def overrides_dir(base=None):
    return user_root(base) / "overrides"


def state_path(base=None):
    return user_root(base) / "state.json"


def _state(base=None):
    path = state_path(base)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return dict(disabled=[str(name) for name in data.get("disabled") or []])
    except (OSError, ValueError):
        return dict(disabled=[])


def _write_state(state, base=None):
    from fireblade.core.collection import atomic_json

    path = state_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, state)


def header_of(text):
    """The few scalar keys a rule announces at the top of the file, read without a parser."""
    result = {}
    for line in str(text or "").splitlines()[:40]:
        if not line or line[:1] in (" ", "\t", "#"):
            continue
        key, _, value = line.partition(":")
        key = key.strip().casefold()
        if key in KNOWN_KEYS and key not in result:
            result[key] = value.strip().strip('"').strip("'")
    return result


def validate(text):
    """Refuse a rule Hayabusa cannot load, before it reaches a run."""
    text = str(text or "")
    if not text.strip():
        raise ValueError("Une règle vide ne peut pas être enregistrée")
    if len(text.encode("utf-8")) > MAX_RULE_BYTES:
        raise ValueError("A detection rule can contain at most 256 KiB.")
    if "\t" in text.split("\n", 1)[0]:
        raise ValueError("Indentation par tabulation en tête de fichier")
    import yaml

    try:
        body = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid detection rule YAML.") from exc
    if not isinstance(body, dict):
        raise ValueError("The detection rule must be a YAML mapping.")
    correlation = isinstance(body.get("correlation"), dict)
    required = REQUIRED_KEYS if correlation else (*REQUIRED_KEYS, "logsource", "detection")
    missing = [key for key in required if key not in body]
    if missing:
        raise ValueError("Missing required detection rule fields: " + ", ".join(missing))
    if not isinstance(body["title"], str) or not body["title"].strip():
        raise ValueError("Give the detection rule a title.")
    if body["level"] not in ("informational", "low", "medium", "high", "critical"):
        raise ValueError(
            "Invalid detection rule level. Use informational, low, medium, high or critical."
        )
    if body["status"] not in ("stable", "test", "experimental", "deprecated", "unsupported"):
        raise ValueError(
            "Invalid detection rule status. Use stable, test, experimental, deprecated or unsupported."
        )
    if not re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", str(body["date"])):
        raise ValueError("Enter the rule date in YYYY-MM-DD or YYYY/MM/DD format.")
    if not correlation:
        if not isinstance(body["logsource"], dict) or not isinstance(body["detection"], dict):
            raise ValueError("The logsource and detection fields must be mappings.")
        if not body["detection"].get("condition"):
            raise ValueError("Specify a detection condition.")
    return header_of(text)


def rule_files(pack_rules):
    pack_rules = Path(pack_rules)
    if not pack_rules.is_dir():
        return []
    return sorted(path for path in pack_rules.rglob("*") if path.suffix.casefold() in RULE_SUFFIXES)


def inventory(pack_rules, base=None):
    """Every rule the next run would load, with where it comes from and whether it is on."""
    pack_rules = Path(pack_rules)
    overrides = (
        {
            path.name.casefold(): path
            for path in overrides_dir(base).glob("*")
            if path.suffix.casefold() in RULE_SUFFIXES
        }
        if overrides_dir(base).is_dir()
        else {}
    )
    disabled = {name.casefold() for name in _state(base)["disabled"]}
    rows = []
    seen = set()
    for path in rule_files(pack_rules):
        name = path.name
        key = name.casefold()
        seen.add(key)
        # The engine's own field-mapping files sit under rules/config: they carry no level and
        # no detection, and turning one off would blank the details of every alert.
        if "config" in path.relative_to(pack_rules).parts[:-1]:
            continue
        source = "user" if key in overrides else "pack"
        target = overrides.get(key, path)
        try:
            header = header_of(target.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            header = {}
        rows.append(
            dict(
                name=name,
                path=str(target),
                source=source,
                custom=False,
                title=header.get("title") or path.stem,
                level=(header.get("level") or "").casefold(),
                status=(header.get("status") or "").casefold(),
                enabled=key not in disabled,
            )
        )
    for key, path in overrides.items():
        if key in seen:
            continue
        try:
            header = header_of(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            header = {}
        rows.append(
            dict(
                name=path.name,
                path=str(path),
                source="user",
                custom=True,
                title=header.get("title") or path.stem,
                level=(header.get("level") or "").casefold(),
                status=(header.get("status") or "").casefold(),
                enabled=key not in disabled,
            )
        )
    return rows


def read_rule(pack_rules, name, base=None):
    """The text the analyst edits: the override when there is one, the pack's rule otherwise."""
    name = Path(str(name)).name
    override = overrides_dir(base) / name
    if override.is_file():
        return override.read_text(encoding="utf-8", errors="replace")
    for path in rule_files(pack_rules):
        if path.name.casefold() == name.casefold():
            return path.read_text(encoding="utf-8", errors="replace")
    raise ValueError("Règle introuvable : " + name)


def _store(name, text, base, *, exclusive=False):
    validate(text)
    folder = overrides_dir(base)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="", dir=folder, suffix=".partial", delete=False
    ) as out:
        temporary = Path(out.name)
        try:
            out.write(text)
        except BaseException:
            out.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        if exclusive:
            try:
                os.link(temporary, target)
            except FileExistsError as exc:
                raise ValueError("A rule already uses this file name.") from exc
        else:
            os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def create_rule(pack_rules, name, text, base=None):
    """Create an independent rule without replacing an installed rule or an edit."""
    if not isinstance(name, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9._-]{0,80}\.ya?ml", name, re.I
    ):
        raise ValueError(
            "Use a .yml or .yaml file name with letters, digits, dots, dashes or underscores."
        )
    key = name.casefold()
    with _write_lock:
        if any(path.name.casefold() == key for path in rule_files(pack_rules)) or any(
            path.name.casefold() == key for path in overrides_dir(base).glob("*")
        ):
            raise ValueError("A rule already uses this file name.")
        target = _store(key, text, base, exclusive=True)
        try:
            if key in {item.casefold() for item in _state(base)["disabled"]}:
                set_enabled(key, True, base)
        except OSError:
            target.unlink(missing_ok=True)
            raise
        return target


def save_rule(pack_rules, name, text, base=None):
    """Save an edit beside the tool pack."""
    name = Path(str(name)).name
    if Path(name).suffix.casefold() not in RULE_SUFFIXES:
        raise ValueError("Une règle doit être un fichier .yml")
    return _store(name, text, base)


def reset_rule(name, base=None):
    """Drop the override: the next run uses the pack's rule again."""
    target = overrides_dir(base) / Path(str(name)).name
    removed = target.exists()
    target.unlink(missing_ok=True)
    return removed


def set_enabled(name, enabled, base=None):
    with _write_lock:
        state = _state(base)
        key = Path(str(name)).name.casefold()
        disabled = {item.casefold() for item in state["disabled"]}
        if enabled:
            disabled.discard(key)
        else:
            disabled.add(key)
        state["disabled"] = sorted(disabled)
        _write_state(state, base)
    return enabled


def effective_rules(pack_rules, target, base=None):
    """A folder Hayabusa can be pointed at: the pack, minus the disabled, plus the overrides.

    Hard links keep the cost near zero on the same volume; anything that cannot be linked is
    copied. Nothing here writes inside the delivered pack.
    """
    pack_rules, target = Path(pack_rules), Path(target)
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    overrides = (
        {
            path.name.casefold(): path
            for path in overrides_dir(base).glob("*")
            if path.suffix.casefold() in RULE_SUFFIXES
        }
        if overrides_dir(base).is_dir()
        else {}
    )
    disabled = {name.casefold() for name in _state(base)["disabled"]}
    linked = copied = skipped = 0
    applied = set()
    for path in sorted(pack_rules.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(pack_rules)
        config = "config" in relative.parts[:-1]
        if not config and path.suffix.casefold() not in RULE_SUFFIXES:
            continue
        key = path.name.casefold()
        if not config and key in disabled:
            skipped += 1
            continue
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not config and key in overrides:
            shutil.copy2(overrides[key], destination)
            applied.add(key)
            continue
        try:
            os.link(path, destination)
            linked += 1
        except OSError:
            shutil.copy2(path, destination)
            copied += 1
    for key, path in overrides.items():
        if key not in disabled and key not in applied:
            shutil.copy2(path, target / path.name)
    return dict(
        path=str(target),
        linked=linked,
        copied=copied,
        skipped=skipped,
        overrides=len([key for key in overrides if key not in disabled]),
    )


def has_changes(base=None):
    """True when an override or a switched-off rule exists: the run must use a merged folder."""
    overrides = overrides_dir(base)
    if overrides.is_dir() and any(
        path.suffix.casefold() in RULE_SUFFIXES for path in overrides.iterdir()
    ):
        return True
    return bool(_state(base)["disabled"])
