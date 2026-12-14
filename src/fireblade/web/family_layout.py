"""Resolve a merged grid to the original analyses recorded by its collection."""

from pathlib import Path

from fireblade.core.collection_annotations import source_ranges
from fireblade.core.encodings import filesystem_display
from fireblade.web.import_tree import _member_parts, _path


def tree_folders(report):
    """Recorded source folders for grids and evidence, independent of extraction paths."""
    base = _path(str(report.get("source") or "."))

    def relative(path):
        path = _path(path)
        if type(path) is type(base) and path.is_relative_to(base):
            return path.relative_to(base).parts
        return path.parts

    all_folders = set()
    file_parts, outputs = {}, {}
    disk = {
        item.get("extracted"): (item.get("partition"), item.get("relative"))
        for item in (report.get("disk") or {}).get("artifacts", [])
    }
    for path in report.get("directories", []):
        if isinstance(path, str) and path:
            all_folders.add(relative(path))
    for entry in report.get("files", []):
        path = entry.get("path")
        if not isinstance(path, str) or not path or entry.get("generated"):
            continue
        if path in disk:
            partition, name = disk[path]
            parts = (partition or "Volume", *_member_parts(name or ""))
        elif entry.get("container") and entry.get("label"):
            parent = file_parts.get(entry["container"])
            label = str(entry["label"])
            if parent:
                member = entry.get("archive_member") or label.rsplit("!/", 1)[-1]
                parts = (*parent, *_member_parts(member))
            else:
                parts = _member_parts(label.replace("!/", "/")) or relative(path)
        else:
            parts = relative(path)
        file_parts[path] = parts
        if entry.get("kind") == "directory":
            all_folders.add(parts)
        for directory in entry.get("archive_directories", []):
            all_folders.add((*parts, *_member_parts(directory)))
        for run in entry.get("runs", []):
            for output in run.get("outputs", []):
                if output.get("analysis"):
                    outputs[output["analysis"]] = tuple(map(filesystem_display, parts[:-1]))
    return (
        [list(map(filesystem_display, parts)) for parts in sorted(all_folders) if parts],
        outputs,
        {path: tuple(map(filesystem_display, parts)) for path, parts in file_parts.items()},
    )


def raw_documents(report):
    return {entry["path"]: entry for entry in report.get("raw_documents") or []}


def tree_sources(report, paths=None):
    """Original file identities for each merged grid without opening its DuckDB file."""
    raw = raw_documents(report)
    if not raw:
        return {}
    inputs = {
        output["analysis"]: entry
        for entry in report.get("files", [])
        for run in entry.get("runs", [])
        for output in run.get("outputs", [])
        if output.get("analysis")
    }
    result = {}
    for document in report.get("documents", []):
        if document["path"] in raw:
            continue
        try:
            references = source_ranges(report, document, raw)
        except (OSError, KeyError, ValueError):
            continue
        files = {}
        for ref in references:
            entry = inputs.get(ref["path"])
            if not entry or not entry.get("path"):
                continue
            path = entry["path"]
            parts = (paths or {}).get(path, ())
            item = files.setdefault(
                path,
                {
                    "path": path,
                    "label": entry.get("label") or path,
                    "rows": 0,
                    "first_rows": [],
                    "folders": parts[:-1],
                    "name": parts[-1] if parts else _path(path).name,
                },
            )
            item["rows"] += ref["rows"]
            if ref["rows"]:
                item["first_rows"].append(ref["first_row"])
        if files:
            result[document["path"]] = list(files.values())
    return result


def controls(report, collection):
    if report.get("organization") != "artifacts":
        return {}
    raw = raw_documents(report)
    split = {doc["path"]: doc for doc in report.get("split_grids", [])}
    result = {}
    merged = [doc for doc in report.get("documents", []) if doc["path"] not in raw]
    for document in [*merged, *split.values()]:
        if not raw:
            continue
        try:
            references = source_ranges(report, document, raw)
        except (ValueError, KeyError, OSError):
            continue
        if len(references) < 2:
            continue
        path = document["path"]
        action = {
            "collection": collection,
            "grid": path,
            "split": path in split,
            "files": len(references),
            "label": Path(document["source"]["path"]).stem,
        }
        paths = [ref["path"] for ref in references] if path in split else [path]
        for member in paths:
            result[member] = action
    return result


def sources(report, document):
    raw = raw_documents(report)
    if not raw or document["path"] in raw:
        raise ValueError("This grid has no merged source manifest.")
    inputs = {
        output["analysis"]: (entry, run)
        for entry in report.get("files", [])
        for run in entry.get("runs", [])
        for output in run.get("outputs", [])
        if output.get("analysis")
    }
    result = []
    for ref in source_ranges(report, document, raw):
        entry, run = inputs.get(ref["path"], ({}, {}))
        info = raw[ref["path"]]["source"]
        result.append(
            {
                "path": entry.get("label") or entry.get("path") or "",
                "reader": run.get("tool") or info.get("parser", ""),
                "output": info.get("working_path") or info.get("path", ""),
                "sha256": entry.get("sha256") or "",
                "first_row": ref["first_row"],
                "rows": ref["rows"],
            }
        )
    return result
