"""Destroying a whole case: the evidence, the analyses, the register, and the folder.

Destroying one evidence file and destroying a case are different decisions. A case is
closed when the incident is over: what must go is everything the case holds — the copies of
evidence, the analyses built from them, the tracking, the sessions, the history of the
register — and then the folder itself, so nothing is left to reopen by mistake.

The certificate cannot live inside the case it describes, since that folder is what
disappears: the caller gives a destination outside, and the document is written there before
the folder is removed. A failure on one file does not stop the others; the record says which
files were overwritten, verified and removed, and which were not, and the case folder is only
removed when nothing is left inside it.

A case also leaves things outside its folder: the portable packages it exported, its archive,
the annex of a certificate. `outside_entries` names them, and `destroy_case(..., extras=...)`
applies the selected method to them as well.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from fireblade.core import destruction as basis
from fireblade.core.destruction_certificate import build as build_certificate
from fireblade.core.destruction_certificate import write as write_certificate

CASE_MARKERS = ("case.json", "workspace.json", "collection.json", "manifest.json")
MAX_CASE_FILES = 200_000


def looks_like_case(folder):
    """A folder is a case when it carries the register, not merely a name."""
    folder = Path(folder)
    if not folder.is_dir():
        return False
    if any((folder / name).is_file() for name in CASE_MARKERS):
        return True
    if (folder / "analyses").is_dir():
        return True
    return any(folder.glob("*.fireblade-session"))


def collect(folder, *, limit=MAX_CASE_FILES):
    """Every regular file under the case folder, in a stable order, with its size."""
    root = Path(folder)
    if root.is_symlink():
        raise ValueError("Le dossier du case est un lien ; il n’est jamais suivi")
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("Le dossier du case n’existe pas")
    if not looks_like_case(root):
        raise ValueError("Ce dossier ne ressemble pas à un case Fireblade ; destruction refusée")
    files, folders, links = [], [], []
    for current, directories, names in os.walk(root, followlinks=False):
        current_path = Path(current)
        folders.append(current_path)
        for name in list(directories):
            candidate = current_path / name
            if candidate.is_symlink():
                links.append(str(candidate.relative_to(root).as_posix()))
                directories.remove(name)
        for name in names:
            path = current_path / name
            if path.is_symlink():
                links.append(str(path.relative_to(root).as_posix()))
                continue
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            files.append(
                dict(path=str(path), relative=path.relative_to(root).as_posix(), size=size)
            )
            if len(files) > limit:
                raise ValueError(
                    f"Le case dépasse {limit:,} fichiers ; destruction refusée".replace(",", " ")
                )
    return files, folders, links


def case_output_path(root, case_id, kind):
    """The exact, case-owned location for a Host-managed output."""
    if not isinstance(case_id, str) or not re.fullmatch(r"[0-9a-f]{32}", case_id):
        raise ValueError("Invalid case identifier.")
    directory, name = {
        "package": ("exports", f"{case_id}.fireblade"),
        "archive": ("archives", f"{case_id}.fireblade-archive.zip"),
        "annex": ("certificates", f"annex-{case_id}"),
    }[kind]
    path = Path(root) / directory / name
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("The case output location cannot be a symbolic link.")
    return path


def _legacy_package_belongs(path, case_id):
    """Old eight-character package and archive names require an internal owner match."""
    import zipfile
    import zlib

    from fireblade.core.linux_streams import validate_zip
    from fireblade.core.sessions import MAX_SESSION_BYTES

    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open("rb") as stream:
            validate_zip(stream, MAX_CASE_FILES, MAX_SESSION_BYTES)
            with zipfile.ZipFile(stream) as archive:
                info = archive.getinfo("manifest.json")
                if (
                    info.file_size > MAX_SESSION_BYTES
                    or info.flag_bits & 1
                    or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or archive.namelist().count(info.filename) != 1
                ):
                    return False
                with archive.open(info) as member:
                    manifest = json.loads(member.read(MAX_SESSION_BYTES + 1))
        return (
            isinstance(manifest, dict)
            and manifest.get("format") == "fireblade-case-package"
            and manifest.get("version") == 1
            and isinstance(manifest.get("case"), dict)
            and manifest["case"].get("id") == case_id
        )
    except (OSError, ValueError, KeyError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error):
        return False


def case_outputs(root, case_id, kind):
    """Current output first, followed by any separately owned historical package."""
    current = case_output_path(root, case_id, kind)
    if kind == "annex":
        # Old photo directories have no ownership record. Leave them undisturbed.
        if current.is_dir():
            yield current
        return
    if current.is_file():
        yield current
    legacy = current.with_name(current.name.replace(case_id, case_id[:8], 1))
    if _legacy_package_belongs(legacy, case_id):
        yield legacy


def outside_entries(root, case_id):
    """Managed output belonging to this case, including verifiable older copies."""
    if not isinstance(case_id, str) or not re.fullmatch(r"[0-9a-f]{32}", case_id):
        return []
    return [
        path
        for kind in ("package", "archive", "annex")
        for path in case_outputs(root, case_id, kind)
    ]


def _outside_files(paths):
    """Every regular file behind the given paths, following no link."""
    files = []
    for value in paths:
        path = Path(value)
        if path.is_symlink():
            continue
        if path.is_dir():
            for current, _directories, names in os.walk(path, followlinks=False):
                for name in sorted(names):
                    item = Path(current) / name
                    if not item.is_symlink():
                        files.append(str(item))
        elif path.is_file():
            files.append(str(path))
    return files


def _attachment_images(attachments, case_folder):
    """The photos themselves, read before the annex that holds them is destroyed.

    A certificate annex lives outside the case folder, so it goes with the residue; the
    document is built afterwards and would find nothing to embed. Keys are the recorded
    SHA-256 values, which is how the certificate names them.
    """
    images = {}
    for item in attachments or []:
        digest = item.get("sha256") or ""
        candidates = []
        if item.get("path"):
            candidates.append(Path(item["path"]))
        if case_folder and item.get("relative"):
            candidates.append(Path(case_folder) / item["relative"])
        for source in candidates:
            try:
                data = source.read_bytes()
            except OSError:
                continue
            if digest and hashlib.sha256(data).hexdigest() != digest:
                continue
            images[digest or hashlib.sha256(data).hexdigest()] = data
            break
    return images


def destroy_case(
    folder,
    method,
    *,
    operator="",
    witness="",
    reason="",
    progress=None,
    cancel=lambda: False,
    certificate_path,
    case_name="",
    case_id="",
    attachments=(),
    extras=(),
    on_certificate=None,
    on_progress=None,
):
    """Erase the files of a case, remove the folders, and write the certificate outside.

    Returns the certificate record. The victim folder is removed only when it is empty, so an
    incomplete destruction keeps what is left and says so instead of pretending.
    """
    progress = progress or (lambda _message: None)
    certificate_path = Path(certificate_path)
    root = Path(folder).resolve()
    if certificate_path.resolve() == root or root in certificate_path.resolve().parents:
        raise ValueError("Le procès-verbal doit être écrit hors du case, puisque le case disparaît")
    if on_progress:
        on_progress("Inventorying case files and outside copies", percent=3.0)
    files, folders, links = collect(root)
    if not files:
        raise ValueError("Le case ne contient aucun fichier à détruire")
    total = sum(item["size"] for item in files)
    progress(f"Destruction du case : {len(files)} fichier(s), {total / 1e6:.1f} Mo")
    entries = basis.plan(
        [item["path"] for item in files], root, limit=MAX_CASE_FILES, method=method
    )
    images = _attachment_images(attachments, root)
    paths = _outside_files(extras)
    extra_entries = []
    if paths:
        plan_root = Path(os.path.commonpath([str(Path(path).resolve()) for path in paths]))
        if not plan_root.is_dir():
            plan_root = plan_root.parent
        extra_entries = basis.plan(paths, plan_root, limit=MAX_CASE_FILES, method=method)

    quick = method == basis.QUICK
    passes = 1 if quick else len(basis.METHODS[method]["passes"]) + 1
    case_work = len(entries) if quick else passes * sum(entry["size"] for entry in entries)
    outside_work = (
        len(extra_entries) if quick else passes * sum(entry["size"] for entry in extra_entries)
    )
    work_total = case_work + outside_work
    offset = 0
    location = "case files"

    def report(done, total, path=None):
        # The engine counts bytes; the analyst wants to know which file is going.
        name = Path(path).name if path else ""
        progress(f"Destruction : {done}/{total} · {name}".rstrip(" ·"))
        if on_progress:
            completed = min(work_total, offset + done)
            operation = "Deleting" if quick else "Overwriting and verifying"
            on_progress(
                f"{operation} {location} · {name}",
                percent=round(8 + 85 * completed / max(1, work_total), 1),
                done=completed,
                total=work_total,
                unit="files" if quick else "pass bytes",
            )

    record = basis.destroy(
        entries,
        method,
        operator=operator,
        witness=witness,
        reason=reason,
        progress=report,
        cancel=cancel,
    )
    record["scope"] = "case"
    record["case_name"] = case_name
    record["case_id"] = case_id
    if attachments:
        # Photos of the media and of the witness, already fingerprinted by
        # store_attachments: the certificate embeds them as data URIs.
        record["attachments"] = list(attachments)
    if links:
        record["skipped_links"] = links[:200]
    failed = [item for item in record["files"] if not item.get("deleted")]
    removed_folders = 0
    if not failed:
        # Deepest first: a folder disappears only once what it held is gone.
        for path in sorted(folders, key=lambda item: len(item.parts), reverse=True):
            try:
                path.rmdir()
                removed_folders += 1
            except OSError:
                if path == root:
                    raise
    record["removed_folders"] = removed_folders
    record["folder_removed"] = not root.exists()
    # What the case left outside its folder goes too: a portable package or an
    # archive of the case is the case, and a certificate annex holds its photos.
    outside = []
    if paths:
        offset = case_work
        location = "outside copies"
        progress(f"Résidus du case : {len(paths)} fichier(s) hors du dossier")
        extra_record = basis.destroy(
            extra_entries,
            method,
            operator=operator,
            witness=witness,
            reason=reason,
            progress=report,
            cancel=cancel,
        )
        for item in extra_record["files"]:
            item["outside"] = True
        outside = extra_record["files"]
        if extra_record["status"] != "complete":
            record["status"] = "partial"
        # Only a folder this case owns disappears; exports/ and archives/ belong
        # to the library and stay once they are empty.
        for value in extras:
            path = Path(value)
            if path.is_dir() and path.exists():
                for current, directories, _names in os.walk(path, topdown=False):
                    for name in directories:
                        try:
                            (Path(current) / name).rmdir()
                        except OSError:
                            pass
                try:
                    path.rmdir()
                except OSError:
                    pass
        record["files"] = outside + record["files"]
    record["outside"] = len(outside)
    record["bytes"] = sum(item["size"] for item in record["files"])
    progress("Procès-verbal : " + str(certificate_path))
    if on_progress:
        on_progress("Writing destruction certificate", percent=95.0)
    document = build_certificate(
        record,
        case_name=case_name,
        case_id=case_id,
        case_folder=None if record["folder_removed"] else root,
        images=images,
    )
    write_certificate(certificate_path, document, pdf=certificate_path.suffix.casefold() == ".pdf")
    record["certificate"] = str(certificate_path)
    if on_certificate is not None:
        if on_progress:
            on_progress("Writing Word certificate", percent=97.0)
        on_certificate(record, images)
    return record
