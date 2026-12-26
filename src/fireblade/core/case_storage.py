"""Verified cold storage: retain a small catalogue entry and remove generated work."""

import hashlib
import json
import shutil
import uuid
from pathlib import Path, PurePosixPath

from fireblade.core.case_package import (
    _collection_inputs,
    _upload_member,
    export_package,
    import_package,
)
from fireblade.core.investigations import now, session_counts_match
from fireblade.core.layout import write_json
from fireblade.core.sessions import read_session


def _local_collections(folder):
    """Durable Host/Desktop imports can precede their case-session commit."""
    for directory, pattern, prefix in (
        ("collections", "*", ""),
        ("Collectes", "*", "desktop-collection-"),
        ("Disks", "*/collection", "disk-"),
        ("Disques", "*/collection", "desktop-disk-"),
    ):
        for path in sorted((folder / directory).glob(pattern)):
            if (path / "collection.json").is_file():
                name = path.parent.name if directory in ("Disks", "Disques") else path.name
                yield {"path": str(path), "name": prefix + name}


def archive_and_release(
    library, identifier, target, settings=None, *, external_folders=(), extra_collections=()
):
    folder = library.folder(identifier).resolve()
    local_folders = (folder, *(path for _label, path in external_folders))
    target = Path(target).resolve()
    if any(target.is_relative_to(path) for path in local_folders):
        raise ValueError("Choisissez une archive hors du dossier du case.")
    from fireblade.core.paths import same_file

    records, _ = library.list()
    if any(
        item.get("storage_archive") and same_file(target, item["storage_archive"]["path"])
        for item in records
    ):
        raise ValueError("Cette destination contient déjà une archive de case à conserver.")
    # The active-case lease and catalogue writes use separate OS locks.
    # Keep both until the archived record and local cleanup are complete.
    with library.lease(identifier), library.lock(identifier):
        data = library.read(identifier)
        if data.get("storage_archive"):
            raise ValueError("Ce case est déjà conservé en archive.")
        # A parsed import has its own committed receipt before the case session
        # is published. Archive those local receipts too: otherwise their grids
        # are omitted from the package and then removed with the case folder.
        registered = {Path(entry["path"]).resolve() for entry in data["collections"]}
        for entry in (*_local_collections(folder), *extra_collections):
            path = Path(entry["path"]).resolve()
            if path not in registered:
                registered.add(path)
                data["collections"].append(entry)
        library.validate(data)
        # Original acquisitions outside a case are left alone. Only the
        # explicitly managed evidence directory is eligible for local source
        # release, and its recorded files must all travel in the verified archive.
        required_sources = {}
        provenance = folder / "package-provenance.json"
        verified_members = {}
        portable_directories = set()
        if provenance.is_file():
            from fireblade.core.case_package import MAX_MANIFEST, safe_member

            if provenance.stat().st_size > MAX_MANIFEST:
                raise ValueError("Manifeste portable trop volumineux")
            manifest = json.loads(provenance.read_text(encoding="utf-8"))
            if manifest.get("format") == "fireblade-case-package":
                verified_members = {
                    safe_member(item["path"]): item["sha256"]
                    for item in manifest.get("files", [])
                    if item["path"].startswith(("sources/", "working/"))
                }
                parents = {
                    parent.as_posix()
                    for member in verified_members
                    for parent in PurePosixPath(member).parents
                }
                portable_directories = {
                    safe_member(member)
                    for member in manifest.get("relocation", {}).values()
                    if member in parents
                }

        def local_source(value, generated=(), expected=None):
            if not isinstance(value, str) or not value:
                return
            path = Path(value)
            resolved = path.resolve()
            if not any(
                path.is_relative_to(local) or resolved.is_relative_to(local)
                for local in local_folders
            ):
                return
            member = (
                resolved.relative_to(folder).as_posix() if resolved.is_relative_to(folder) else ""
            )
            portable_hash = verified_members.get(member)
            managed = _upload_member(path, folder, external_folders) or (
                (portable_hash or (member in portable_directories and path.is_dir()))
                and path == resolved
                and not path.is_symlink()
            )
            if not (managed or any(resolved.is_relative_to(root) for root in generated)):
                raise ValueError(
                    "Une source originale est dans le case. Conservez-la hors du dossier de travail."
                )
            if not resolved.exists():
                raise ValueError(
                    "Une source locale ou son fichier compagnon est manquant : " + value
                )
            if resolved.is_file():
                if portable_hash and expected and portable_hash != expected:
                    raise ValueError("Empreintes incohérentes pour une source portable : " + value)
                digest = expected or portable_hash or required_sources.get(str(resolved))
                if digest and required_sources.get(str(resolved)) not in (None, digest):
                    raise ValueError("Empreintes incohérentes pour une source locale : " + value)
                required_sources[str(resolved)] = digest

        for entry in data["collections"]:
            report = Path(entry["path"]) / "collection.json"
            if report.is_file():
                info = json.loads(report.read_text(encoding="utf-8"))
                for value, expected in _collection_inputs(info):
                    local_source(value, expected=expected)
        session = library.session_path(data)
        documents, active, closed = (
            read_session(session, with_closed=True) if session else ([], -1, [])
        )
        if not session_counts_match(data, documents, closed):
            raise ValueError("Nombre d’analyses incohérent dans la session. Espace conservé.")
        collections = [Path(entry["path"]).resolve() for entry in data["collections"]]
        for document in (*documents, *closed):
            local_source(
                document.source_info["path"], collections, document.source_info.get("sha256")
            )
            for companion, expected in (document.source_info.get("companions") or {}).items():
                local_source(companion, collections, expected)
            local_source(document.source_info.get("working_path"), collections)
        result = export_package(
            library,
            data,
            documents,
            active,
            target,
            include_sources=True,
            settings=settings,
            include_case_files=True,
            closed_documents=closed,
            include_unregistered_evidence=True,
            required_sources=required_sources,
            required_folders=local_folders,
            max_bytes=4 * 1024**4,
            external_folders=external_folders,
        )
        # export_package reads back every SHA-256 and ZIP CRC before publishing.
        with target.open("rb") as stream:
            archive_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        removed = 0
        stub = dict(
            data,
            status="archived",
            session=None,
            analysis_count=0,
            closed_analysis_count=0,
            collections=[],
            active_collection=None,
            revision=uuid.uuid4().hex,
            updated=now(),
            storage_archive=dict(
                path=str(target),
                sha256=archive_hash,
                bytes=target.stat().st_size,
                analyses=len(documents) + len(closed),
            ),
        )
        from fireblade.core.case_package import check_cancelled

        check_cancelled()
        library.validate(stub)
        write_json(folder / "case.json", stub)
        for _label, storage in external_folders:
            removed += sum(
                p.stat().st_size for p in storage.rglob("*") if p.is_file() and not p.is_symlink()
            )
            shutil.rmtree(storage)
        for path in folder.iterdir():
            if path.name in ("case.json", "case.lock", "case.active.lock"):
                continue
            if path.is_symlink():
                path.unlink()
                continue
            if path.is_dir():
                removed += sum(
                    p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink()
                )
                shutil.rmtree(path)
            else:
                removed += path.stat().st_size
                path.unlink()
        return dict(result, removed_bytes=removed, archive_bytes=target.stat().st_size)


def restore_archive(library, identifier):
    data = library.read(identifier)
    archive = data["storage_archive"]
    path = Path(archive["path"])
    if not path.is_file() or path.stat().st_size != archive["bytes"]:
        raise ValueError("Archive absente ou taille modifiée.")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != archive["sha256"]:
            raise ValueError("L’empreinte de l’archive ne correspond plus.")
    result = import_package(library, path, max_bytes=4 * 1024**4)
    result["case"] = library.update(result["case"]["id"], status="open")
    return result
