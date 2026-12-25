"""Case identification and measurements recorded by the collection reader."""

import hashlib
import json
import re
from pathlib import PureWindowsPath

from fastapi import HTTPException

from fireblade.core import archives, case_workspace
from fireblade.core.case_package import MAX_MANIFEST


def portable_roots(folder):
    """Case-local physical roots, including repeated portable handoffs."""
    root = folder
    for _ in range(64):
        if not root.is_dir() or root.resolve() != root:
            return
        yield root
        root = root / "case-extra"
    if root.is_dir():
        raise ValueError("The nested portable case directories exceed the supported depth.")


def _archives(folder, *, external_folders=()):
    """Use recorded measurements only. A source may have moved or been removed."""
    entries = {}
    roots = dict.fromkeys(
        root for area in (folder, *external_folders) for root in portable_roots(area)
    )
    for root in roots:
        for report in sorted(root.glob("collections/*/collection.json")):
            if not report.is_file() or report.is_symlink():
                continue
            if any(parent.is_symlink() for parent in report.parents if parent.is_relative_to(root)):
                continue
            if report.stat().st_size > MAX_MANIFEST:
                raise ValueError("The collection inventory exceeds its size limit.")
            inventory = json.loads(report.read_text(encoding="utf-8"))
            for item in inventory.get("files", []):
                if item.get("container"):
                    continue
                name = PureWindowsPath(item.get("archive_name") or item.get("path") or "").name
                if not name or (
                    item.get("kind") != "archive" and not name.lower().endswith(archives.SUFFIXES)
                ):
                    continue
                recorded = item.get("sha256")
                digest = (
                    recorded.lower()
                    if isinstance(recorded, str) and re.fullmatch(r"[a-fA-F0-9]{64}", recorded)
                    else ""
                )
                size = item.get("size")
                size = size if type(size) is int and size >= 0 else None
                # The key identifies an editable annotation. It is separate from the evidence digest.
                identity = item.get("archive_receipt") or f"{name}\0{digest}"
                key = hashlib.sha256(identity.encode()).hexdigest()
                entries.setdefault(key, dict(key=key, name=name, size=size, sha256=digest))
    return sorted(entries.values(), key=lambda item: (item["name"].casefold(), item["key"]))


def details(library, identifier):
    folder = library.library.folder(identifier)
    case = library.library.read(identifier)
    workspace = case_workspace.load(folder)
    info = workspace.get("case_information", {})
    receipts = _archives(folder, external_folders=library.import_storage.attached(folder).values())
    for receipt in receipts:
        receipt["description"] = info.get("descriptions", {}).get(receipt["key"], "")
    return dict(
        case_name=case["name"],
        analyst=info.get("analyst", ""),
        archives=receipts,
        unavailable_destinations=sorted(library.import_storage.unavailable(folder).values()),
        revision=workspace["revision"],
    )


def update(library, identifier, payload):
    if set(payload) != {"analyst", "descriptions", "revision"}:
        raise ValueError("Provide the analyst, archive descriptions and revision.")
    folder = library.library.folder(identifier)
    revision = payload["revision"]
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{32}", revision):
        raise ValueError("Invalid case information revision.")
    available = {
        receipt["key"]
        for receipt in _archives(
            folder, external_folders=library.import_storage.attached(folder).values()
        )
    }
    descriptions = payload["descriptions"]
    if not isinstance(descriptions, dict) or set(descriptions) - available:
        raise ValueError("An archive description refers to an unknown receipt.")
    info = dict(
        analyst=case_workspace._text(payload["analyst"], "Analyst", 200, allow_empty=True),
        descriptions={
            key: case_workspace._text(value, "Archive description", 4000, allow_empty=True)
            for key, value in descriptions.items()
        },
    )

    def preserve_unseen(data):
        previous = data.get("case_information", {}).get("descriptions", {})
        info["descriptions"] = {**previous, **info["descriptions"]}
        data["case_information"] = info

    try:
        case_workspace.mutate(folder, preserve_unseen, revision)
    except ValueError as exc:
        if str(exc).startswith("This case was changed elsewhere"):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise
    return details(library, identifier)
