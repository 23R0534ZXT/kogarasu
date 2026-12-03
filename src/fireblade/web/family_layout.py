"""Resolve a merged grid to the original analyses recorded by its collection."""

from pathlib import Path

from fireblade.core.collection_annotations import source_ranges


def raw_documents(report):
    return {entry["path"]: entry for entry in report.get("raw_documents") or []}


def tree_sources(report):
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
            item = files.setdefault(
                path,
                {"path": path, "label": entry.get("label") or path, "rows": 0, "first_rows": []},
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
