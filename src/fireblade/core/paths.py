"""Compare file identity, including Windows UNC/drive aliases and hard links."""

import json
import os
from pathlib import Path


def resolved_directory_inside(parent: Path, root: Path) -> bool:
    if parent.is_relative_to(root):
        return True
    if (
        os.name == "nt"
        and parent.drive != root.drive
        and (parent.drive.startswith("\\\\?\\") or root.drive.startswith("\\\\?\\"))
    ):
        # A concurrent mkdir can make realpath retain the Win32 extended prefix
        # on a missing descendant only. Require a real ancestor with the same
        # filesystem identity as the evidence root in this other namespace.
        for ancestor in (parent, *parent.parents):
            try:
                if ancestor.samefile(root):
                    return True
            except FileNotFoundError:
                continue
    return False


def evidence_name(path):
    """The file name of a recorded evidence path, whatever machine wrote it.

    A case written by the Windows edition records ``C:\\work\\evidence\\Security.evtx``;
    read in a Linux container, ``Path`` would take the whole string for one name.
    Both separators split, so the same case reads the same on either edition.
    """
    parts = [part for part in str(path or "").replace("\\", "/").split("/") if part]
    return parts[-1] if parts else ""


def same_file(first, second):
    first, second = Path(first).resolve(), Path(second).resolve()
    if first == second:
        return True
    try:
        return os.path.samefile(first, second)
    except (OSError, ValueError):
        return False


def protected_destination(target, paths):
    return any(same_file(target, path) for path in paths)


def collection_sources(reports=(), directories=()):
    """Original evidence, including inputs behind parser-generated CSV sources."""
    reports = list(reports)
    for directory in dict.fromkeys(str(p) for p in directories):
        path = Path(directory) / "collection.json"
        # Missing collection reports remain coverage diagnostics; they must not
        # prevent rescuing the remaining analyses into a new portable case.
        if not path.exists():
            continue
        if path.stat().st_size > 32 * 1024**2:
            raise ValueError("Inventaire trop volumineux pour vérifier la destination de l’export")
        reports.append(json.loads(path.read_text(encoding="utf-8")))
    paths = set()
    for report in reports:
        if not isinstance(report, dict):
            raise ValueError("Inventaire de collecte invalide")
        disk = report.get("disk", {})
        files = report.get("files", [])
        if not isinstance(disk, dict) or not isinstance(files, list):
            raise ValueError("Inventaire de collecte invalide")
        # Modern receipts carry the actual selection separately from the
        # common parent used to display relative names. A single selected
        # file does not reserve every sibling directory as evidence.
        selected = report.get("sources") or [report.get("source")]
        if not isinstance(selected, (list, tuple)):
            raise ValueError("Inventaire de collecte invalide")
        for value in (disk.get("source"), *selected):
            if isinstance(value, str) and value:
                paths.add(value)
        for entry in files:
            if not isinstance(entry, dict) or not isinstance(entry.get("companions", {}), dict):
                raise ValueError("Inventaire de collecte invalide")
            if isinstance(entry.get("path"), str):
                paths.add(entry["path"])
            paths.update(entry.get("companions", {}))
            for run in entry.get("runs") or ():
                for output in run.get("outputs") or ():
                    for key in ("analysis", "csv"):
                        if isinstance(output.get(key), str) and output[key]:
                            paths.add(output[key])
        for document in (report.get("documents") or []) + (report.get("raw_documents") or []):
            if isinstance(document, str):
                paths.add(document)
                continue
            if not isinstance(document, dict):
                raise ValueError("Inventaire de collecte invalide")
            info = document.get("source") or {}
            for value in (document.get("path"), info.get("path"), info.get("working_path")):
                if isinstance(value, str) and value:
                    paths.add(value)
            paths.update(info.get("companions") or {})
    return paths


def ensure_export_destination(
    target,
    *,
    documents=(),
    rule_path=None,
    case_folder=None,
    reports=(),
    collection_directories=(),
    protected=(),
):
    """One policy for every user-selected export, including file-identity aliases."""
    target = Path(target).resolve()
    protected = set(protected)
    collection_directories = tuple(collection_directories)
    directories = [Path(path).resolve() for path in collection_directories]
    reports = list(reports)
    directories.extend(
        Path(report["output"]).resolve()
        for report in reports
        if isinstance(report, dict) and report.get("output")
    )
    for document in documents:
        protected.update((document.path, document.source_info["path"]))
        protected.update(document.source_info.get("companions") or {})
        working = document.source_info.get("working_path")
        if isinstance(working, str) and working:
            protected.add(working)
    if rule_path is not None:
        protected.add(rule_path)
    sources = collection_sources(reports, collection_directories)
    protected.update(sources)
    for source in sources:
        path = Path(source).resolve()
        if path.is_dir() and target.is_relative_to(path):
            raise ValueError("Choisissez un fichier distinct des sources de collecte")
    if case_folder is not None:
        folder = Path(case_folder).resolve()
        # Portable cases may carry several generations of case-extra. Protect
        # each real directory and its operational state, not only the root.
        while True:
            protected.update(
                folder / name
                for name in (
                    "case.json",
                    "workspace.json",
                    "package-provenance.json",
                    "timeline-state.json",
                    "coverage-state.json",
                    "coverage-last.json",
                    "case.lock",
                    "case.active.lock",
                )
            )
            directories.extend(
                folder / name
                for name in (
                    "History",
                    "IOC-hunts",
                    "assistant",
                    "destruction",
                    "evidence",
                    "collections",
                    "memory",
                    "Disks",
                    "analyses",
                    "sources",
                    "working",
                    ".export-templates",
                    ".upload-staging",
                )
            )
            protected.update(folder.glob("session-*.fireblade-session"))
            if (
                target.parent == folder
                and target.name.startswith("session-")
                and target.suffix == ".fireblade-session"
            ):
                raise ValueError("Choisissez un fichier distinct des sessions internes du case")
            extra = folder / "case-extra"
            if not extra.is_dir() or extra.is_symlink():
                break
            folder = extra
    for directory in dict.fromkeys(directories):
        directory = Path(directory).resolve()
        if target.is_relative_to(directory):
            raise ValueError(
                "Choisissez un fichier distinct des sources et fichiers de travail du case"
            )
        # A target outside the directory could still be a hard link to one of
        # its files. Walk only in that exceptional situation, not for each export.
        if target.is_file() and target.stat().st_nlink > 1 and directory.is_dir():
            protected.update(p for p in directory.rglob("*") if p.is_file())
    if protected_destination(target, protected):
        raise ValueError(
            "Choisissez un fichier distinct des sources, analyses, règles et sauvegardes du case"
        )
