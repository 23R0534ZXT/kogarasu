"""Destroying a whole case: the evidence, the analyses, the register, and the folder.

Destroying one evidence file and destroying a case are different decisions. A case is
closed when the incident is over: what must go is everything the case holds — the copies of
evidence, the analyses built from them, the tracking, the sessions, the history of the
register — and then the folder itself, so nothing is left to reopen by mistake.

The certificate cannot live inside the case it describes, since that folder is what
disappears: the caller gives a destination outside. A durable operation journal and a
certificate rendering preflight are made there before any file action. A failure on one file does not stop the others; the record says which
files were overwritten, verified and removed, and which were not, and the case folder is only
removed when nothing is left inside it.

A case also leaves things outside its folder: the portable packages it exported, its archive,
the annex of a certificate. `outside_entries` names them, and `destroy_case(..., extras=...)`
applies the selected method to them as well.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from fireblade.core import destruction as basis
from fireblade.core import destruction_certificate as certificates
from fireblade.core.destruction_certificate import build as build_certificate
from fireblade.core.destruction_certificate import write as write_certificate
from fireblade.core.paths import protected_destination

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


def _case_root(folder):
    root = Path(folder)
    if root.is_symlink() or (hasattr(root, "is_junction") and root.is_junction()):
        raise ValueError("Le dossier du case est un lien ; il n’est jamais suivi")
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("Le dossier du case n’existe pas")
    return root


def collect(folder, *, limit=MAX_CASE_FILES):
    """Every regular file under the case folder, in a stable order, with its size."""
    root = _case_root(folder)
    return _collect(root, limit)


def _collect(root, limit):
    if not looks_like_case(root):
        raise ValueError("Ce dossier ne ressemble pas à un case Fireblade ; destruction refusée")
    files, folders, links = [], [], []
    for current, directories, names in os.walk(root, followlinks=False):
        current_path = Path(current)
        folders.append(current_path)
        for name in list(directories):
            candidate = current_path / name
            if candidate.is_symlink() or (
                hasattr(candidate, "is_junction") and candidate.is_junction()
            ):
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
    """Validate and read certificate annexes before they can become unavailable."""
    if len(attachments or ()) > certificates.MAX_ATTACHMENTS:
        raise ValueError("Too many certificate attachments")
    images = {}
    encoded_bytes = 0
    for item in attachments or []:
        digest = item.get("sha256") or ""
        candidates = []
        if item.get("path"):
            candidates.append(Path(item["path"]))
        if case_folder and item.get("relative"):
            candidates.append(Path(case_folder) / item["relative"])
        data = None
        for source in candidates:
            try:
                with source.open("rb") as stream:
                    current = stream.read(certificates.MAX_ATTACHMENT_BYTES + 1)
            except OSError:
                continue
            if (
                len(current) <= certificates.MAX_ATTACHMENT_BYTES
                and hashlib.sha256(current).hexdigest() == digest
            ):
                data = current
                break
        if data is None:
            raise ValueError(
                "Certificate attachment is unavailable or changed: " + str(item.get("name"))
            )
        encoded_bytes += 4 * ((len(data) + 2) // 3)
        if encoded_bytes > certificates.MAX_TOTAL_BYTES:
            raise ValueError("The certificate attachments exceed its rendering budget")
        images[digest] = data
    return images


JOURNAL_FORMAT = "fireblade-case-destruction-journal"
MAX_JOURNAL_BYTES = 512 * 1024**2


def _journal_line(stream, value):
    data = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if stream.tell() + len(data) > MAX_JOURNAL_BYTES:
        raise ValueError("The operation journal is too large")
    stream.write(data)
    stream.flush()
    os.fsync(stream.fileno())


def _file_identity(item):
    return bool(item.get("outside")), item["path"]


def _pending_file(entry, *, outside=False):
    item = dict(
        entry,
        passes_done=0,
        sha256_after=None,
        verified=False,
        deleted=False,
        state="unknown",
        error="No completed outcome recorded",
        started=None,
        finished=None,
    )
    if outside:
        item["outside"] = True
    return item


def read_journal(path):
    """Recover the recorded outcomes without accessing or changing any evidence."""
    path = Path(path)
    if path.stat().st_size > MAX_JOURNAL_BYTES:
        raise ValueError("The operation journal is too large")
    with path.open("rb") as stream:
        header = json.loads(stream.readline())
        if (
            not isinstance(header, dict)
            or header.get("format") != JOURNAL_FORMAT
            or header.get("version") != 1
        ):
            raise ValueError("Unknown operation journal")
        record = header["record"]
        positions = {_file_identity(item): i for i, item in enumerate(record["files"])}
        if len(positions) != len(record["files"]):
            raise ValueError("Duplicate operation journal file identities")
        for line in stream:
            try:
                value = json.loads(line)
            except ValueError:
                # A partial final write never invalidates the preceding receipts.
                continue
            if not isinstance(value, dict):
                raise ValueError("Invalid operation journal entry")
            if value.get("type") == "file":
                item = value["file"]
                key = _file_identity(item)
                if key not in positions:
                    raise ValueError("Unknown file in operation journal")
                record["files"][positions[key]] = item
            elif value.get("type") == "summary":
                record.update(
                    {key: item for key, item in value["record"].items() if key != "files"}
                )
        images = {}
        for digest, encoded in header.get("images", {}).items():
            data = base64.b64decode(encoded, validate=True)
            if (
                len(data) > certificates.MAX_ATTACHMENT_BYTES
                or hashlib.sha256(data).hexdigest() != digest
            ):
                raise ValueError("Invalid operation journal attachment")
            images[digest] = data
    return record, images


def certificate_from_journal(journal, target):
    """Retry certificate rendering; the journal itself is not modified."""
    record, images = read_journal(journal)
    target = Path(target).resolve()
    root = record.get("source_case_folder")
    if (root and target.is_relative_to(Path(root))) or protected_destination(
        target, [journal, *(item["path"] for item in record["files"])]
    ):
        raise ValueError("Choose a certificate destination distinct from the journal and evidence")
    document = build_certificate(
        record,
        case_name=record.get("case_name", ""),
        case_id=record.get("case_id", ""),
        images=images,
    )
    return write_certificate(target, document, pdf=Path(target).suffix.casefold() == ".pdf")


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
    finalize_record=None,
):
    """Erase the files of a case, remove the folders, and write the certificate outside.

    Returns the certificate record. The victim folder is removed only when it is empty, so an
    incomplete destruction keeps what is left and says so instead of pretending.
    """
    progress = progress or (lambda _message: None)
    certificate_path = Path(certificate_path).resolve()
    root = _case_root(folder)
    if certificate_path == root or root in certificate_path.parents:
        raise ValueError("Le procès-verbal doit être écrit hors du case, puisque le case disparaît")
    if on_progress:
        on_progress("Inventorying case files and outside copies", percent=3.0)
    files, folders, links = _collect(root, MAX_CASE_FILES)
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
    by_drive = {}
    for path in paths:
        resolved = Path(path).resolve()
        by_drive.setdefault(resolved.anchor, []).append(path)
    for group in by_drive.values():
        plan_root = Path(os.path.commonpath([str(Path(path).resolve()) for path in group]))
        if not plan_root.is_dir():
            plan_root = plan_root.parent
        remaining = MAX_CASE_FILES - len(extra_entries)
        if not remaining:
            raise ValueError(f"At most {MAX_CASE_FILES} outside files can be destroyed")
        extra_entries.extend(basis.plan(group, plan_root, limit=remaining, method=method))

    if certificate_path.exists() and not certificate_path.is_file():
        raise ValueError("The certificate destination is not a regular file")
    for value in extras:
        extra = Path(value).resolve()
        if certificate_path == extra or extra in certificate_path.parents:
            raise ValueError("The certificate must be kept outside the operation scope")
    if protected_destination(
        certificate_path, [entry["path"] for entry in (*entries, *extra_entries)]
    ):
        raise ValueError("The certificate cannot replace evidence in the operation")

    quick = method == basis.QUICK
    passes = 1 if quick else len(basis.METHODS[method]["passes"]) + 1
    case_work = len(entries) if quick else passes * sum(entry["size"] for entry in entries)
    outside_work = (
        len(extra_entries) if quick else passes * sum(entry["size"] for entry in extra_entries)
    )
    work_total = case_work + outside_work
    offset = 0
    location = "case files"
    record = basis.operation_record(
        [*entries, *extra_entries], method, operator=operator, witness=witness, reason=reason
    )
    journal = certificate_path.with_name(certificate_path.name + f".{record['id']}.journal.jsonl")
    planned = [_pending_file(entry, outside=True) for entry in extra_entries] + [
        _pending_file(entry) for entry in entries
    ]
    record.update(
        scope="case",
        case_name=case_name,
        case_id=case_id,
        source_case_folder=str(root),
        files=planned,
        status="partial",
        folder_removed=False,
        removed_folders=0,
        remaining_folders=[str(root)],
        outside=len(extra_entries),
        attachments=list(attachments or []),
        journal=str(journal),
    )
    if links:
        record["skipped_links"] = links[:200]
        record["skipped_links_total"] = len(links)
    # Exercise the selected output format and size limits before making any
    # irreversible decision. Preserve an existing destination throughout.
    preview = build_certificate(record, case_name=case_name, case_id=case_id, images=images)
    with tempfile.TemporaryDirectory(
        dir=certificate_path.parent, prefix=".certificate-check-"
    ) as scratch:
        write_certificate(
            Path(scratch) / certificate_path.name,
            preview,
            pdf=certificate_path.suffix.casefold() == ".pdf",
        )

    def report(done, total, path=None):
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

    # Receipts are written outside the operation scope, before and during the
    # work. A failed receipt stops additional actions. An interrupted process
    # leaves explicit unknown outcomes rather than claiming success.
    with journal.open("xb") as stream:
        _journal_line(
            stream,
            {
                "format": JOURNAL_FORMAT,
                "version": 1,
                "record": record,
                "images": {
                    digest: base64.b64encode(data).decode("ascii")
                    for digest, data in images.items()
                },
            },
        )
        if os.name != "nt":
            directory = os.open(journal.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        positions = {_file_identity(item): i for i, item in enumerate(planned)}

        def outcome(item, *, outside=False):
            item = dict(item)
            if outside:
                item["outside"] = True
            try:
                _journal_line(stream, {"type": "file", "file": item})
            except Exception as exc:
                record["journal_error"] = str(exc)
                raise
            record["files"][positions[_file_identity(item)]] = item

        def summarize():
            # Once a write failed, retain the known prefix. A partially written
            # final line must not be joined to a later summary or receipt.
            if record.get("journal_error"):
                return False
            try:
                _journal_line(
                    stream,
                    {
                        "type": "summary",
                        "record": {key: value for key, value in record.items() if key != "files"},
                    },
                )
                return True
            except Exception as exc:
                record.update(status="partial", journal_error=str(exc))
                return False

        folder_errors = {}
        try:
            case_result = basis.destroy(
                entries,
                method,
                operator=operator,
                witness=witness,
                reason=reason,
                progress=report,
                cancel=cancel,
                on_result=outcome,
            )
            if all(item.get("deleted") for item in case_result["files"]):
                for path in sorted(folders, key=lambda item: len(item.parts), reverse=True):
                    try:
                        path.rmdir()
                        record["removed_folders"] += 1
                    except OSError as exc:
                        folder_errors[str(path)] = str(exc)
            if extra_entries:
                offset = case_work
                location = "outside copies"
                progress(f"Résidus du case : {len(paths)} fichier(s) hors du dossier")
                basis.destroy(
                    extra_entries,
                    method,
                    operator=operator,
                    witness=witness,
                    reason=reason,
                    progress=report,
                    cancel=cancel,
                    on_result=lambda item: outcome(item, outside=True),
                )
                # Keep existing cleanup scope; do not remove any directory that
                # still holds a file or another residual entry.
                for value in extras:
                    path = Path(value)
                    if path.is_dir() and path.exists():
                        for current, directories, _names in os.walk(path, topdown=False):
                            for name in directories:
                                candidate = Path(current) / name
                                try:
                                    candidate.rmdir()
                                except OSError as exc:
                                    folder_errors[str(candidate)] = str(exc)
                        try:
                            path.rmdir()
                        except OSError as exc:
                            folder_errors[str(path)] = str(exc)
        except Exception as exc:
            record["operation_error"] = str(exc)

        record["folder_removed"] = not root.exists()
        remaining_folders = {path for path in folder_errors if Path(path).exists()}
        if not record["folder_removed"]:
            remaining_folders.add(str(root))
        remaining_folders.update(str(Path(path)) for path in extras if Path(path).is_dir())
        record["remaining_folders"] = sorted(remaining_folders)
        if folder_errors:
            record["folder_errors"] = folder_errors
        record["finished"] = basis.stamp()
        record["status"] = (
            "complete"
            if all(item.get("deleted") for item in record["files"])
            and record["folder_removed"]
            and not record["remaining_folders"]
            and not any(Path(path).exists() or Path(path).is_symlink() for path in extras)
            and not record.get("operation_error")
            else "partial"
        )
        # The complete outcome is already recoverable before any renderer or
        # external volume-finalization callback is entered.
        journal_ok = summarize()
        if finalize_record is not None and journal_ok:
            try:
                finalize_record(record)
            except Exception as exc:
                record.update(status="partial", operation_error=str(exc))
            summarize()
        try:
            progress("Procès-verbal : " + str(certificate_path))
            if on_progress:
                on_progress("Writing destruction certificate", percent=95.0)
            document = build_certificate(
                record,
                case_name=case_name,
                case_id=case_id,
                images=images,
            )
            write_certificate(
                certificate_path, document, pdf=certificate_path.suffix.casefold() == ".pdf"
            )
            record["certificate"] = str(certificate_path)
        except Exception as exc:
            record.update(status="partial", certificate_error=str(exc))
        if on_certificate is not None and record.get("certificate"):
            try:
                if on_progress:
                    on_progress("Writing Word certificate", percent=97.0)
                on_certificate(record, images)
            except Exception as exc:
                record["certificate_word_error"] = str(exc)
        summarize()
    return record
