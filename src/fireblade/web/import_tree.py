"""Directory coverage from import receipts, without reopening the sources."""

import re
from pathlib import PurePosixPath, PureWindowsPath

from fireblade.core.encodings import filesystem_display
from fireblade.web.english import english_text


def _path(value):
    if re.match(r"^[A-Za-z]:[\\/]|^\\\\", value):
        return PureWindowsPath(value)
    return PurePosixPath(value)


def _member_parts(value):
    # Archive names are display data. An invalid path belongs to the archive's
    # root count and never introduces a parent directory outside it.
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or re.match(r"^[A-Za-z]:", value):
        return ()
    return path.parts


def directory_tree(report, files, archive_members):
    """Return a flat tree of folders and archive branches with recursive counts."""
    files = list(files)
    directories = {_path(value) for value in report.get("directories", [])}
    directories.update(
        _path(item["path"])
        for item in files
        if item.get("kind") == "directory" and not item.get("container")
    )
    base = _path(str(report.get("source") or "."))
    if base not in directories and any(_path(item["path"]) == base for item in files):
        base = base.parent
    nodes, index, containers = [], {}, {}

    def location(path):
        if type(path) is type(base) and path.is_relative_to(base):
            return (str(base), *path.relative_to(base).parts)
        return (path.anchor or ".", *path.parts[bool(path.anchor) :])

    def node(parts):
        target = parts
        missing = []
        while parts and parts not in index:
            missing.append(parts)
            parts = parts[:-1]
        for key in reversed(missing):
            index[key] = len(nodes)
            root = len(key) == 1
            nodes.append(
                dict(
                    parent=index.get(key[:-1]),
                    name=filesystem_display((_path(key[0]).name or key[0]) if root else key[-1]),
                    location=filesystem_display(key[0]) if root else "",
                    kind="directory",
                    read=0,
                    review=0,
                    related=0,
                    gaps=0,
                )
            )
        return nodes[index[target]]

    def note(branch, reason):
        branch["gaps"] += 1
        if reason:
            branch["reason"] = filesystem_display(english_text(str(reason)))[:1200]

    def count(branch, status):
        if status in {"complete", "empty", "parsed", "fallback", "raw"}:
            branch["read"] += 1
        elif status in {"companion", "duplicate"}:
            branch["related"] += 1
        else:
            branch["review"] += 1

    root = node((str(base),))
    if report.get("inventory_complete") is False or report.get("status") in {"cancelled", "error"}:
        note(
            root,
            "The import ended before coverage was confirmed. Some paths may be missing from the inventory.",
        )
    for path in sorted(directories, key=str):
        node(location(path))

    for item in files:
        path = _path(item["path"])
        container = containers.get(item.get("container"))
        if container:
            member = item.get("archive_member") or str(item.get("label", "")).rsplit("!/", 1)[-1]
            parts = (*container, *_member_parts(member))
            parent = parts[:-1] if len(parts) > len(container) else container
        else:
            parts, parent = location(path), location(path.parent)
        status = "ignored" if item.get("ignored") else item.get("status")
        reason = item.get("reason") or item.get("error")
        if item.get("kind") == "directory" or path in directories:
            if status != "complete":
                note(node(parts), reason)
            continue

        members = list(archive_members(item))
        if item.get("kind") == "archive" or item.get("archive_receipt") or members:
            branch = node(parts)
            branch["kind"] = "archive"
            containers[item["path"]] = parts
            if status != "complete":
                note(branch, reason)
            for value in item.get("archive_directories", []):
                node((*parts, *_member_parts(value)))
            for problem in item.get("archive_member_problems", []):
                where = _member_parts(problem["path"])[:-1]
                affected = node((*parts, *where))
                count(affected, "error")
                affected.setdefault(
                    "reason", filesystem_display(english_text(problem["reason"]))[:1200]
                )
            for member in members:
                name = str(member.get("path") or "")
                # Specialized readers use !/ to mark nested containers.
                where = _member_parts(name.replace("!/", "/"))
                if member.get("kind") == "directory" or member.get("status") == "directory":
                    node((*parts, *where))
                else:
                    count(node((*parts, *where[:-1])), member.get("status"))
        else:
            count(node(parent), status)

    for branch in reversed(nodes):
        if branch["parent"] is not None:
            parent = nodes[branch["parent"]]
            for field in ("read", "related", "review", "gaps"):
                parent[field] += branch[field]
    return nodes
