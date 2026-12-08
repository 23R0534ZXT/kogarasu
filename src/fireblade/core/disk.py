"""Read-only disk triage with progressive, closed analysis databases.

Only supported artifact candidates are copied. This is not disk acquisition or
carving. Every copied artifact retains its disk/partition path and SHA-256.
"""

import copy
import hashlib
import os
import re
import tempfile
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from fireblade.core.collection import Collection, atomic_json, check_cancel
from fireblade.core.errors import OperationCancelled


def candidate(path):
    name = path.name.casefold()
    parts = [str(p).casefold() for p in path.parts]
    if name.endswith((".log1", ".log2")):
        return False  # Copied once alongside the owning registry hive.
    return (
        name
        in {
            "$mft",
            "$j",
            "$boot",
            "$usnjrnl",
            "$logfile",
            "$i30",
            "$sds",
            "$secure_$sds",
            "system",
            "software",
            "sam",
            "security",
            "default",
            "srudb.dat",
            "activitiescache.db",
            "recentfilecache.bcf",
            "history",
            "places.sqlite",
            "cookies",
            "web data",
            "login data",
        }
        or "$extend" in parts[:-1]
        or name.startswith(("ntuser.dat", "usrclass.dat", "amcache", "webcache"))
        or name.endswith(
            (".evtx", ".pf", ".lnk", ".automaticdestinations-ms", ".customdestinations-ms")
        )
        or name.startswith("$i")
        and "$recycle.bin" in parts
        or any(parts[i : i + 2] == ["var", "log"] for i in range(len(parts) - 1))
    )


def image_segments(path):
    """Every member of a split EWF or numbered raw image, refusing a hole.

    ``.E01`` is not a single file when the acquisition was split: ``.E02``, ``.E03``…
    continue it. Reading only the first segment would silently truncate the disk, so a
    gap is an error rather than a shorter image. A numbered raw set may start at
    zero or one; without an acquisition manifest its final segment cannot be inferred.
    """
    path = Path(path)
    if re.fullmatch(r"[0-9]+", path.suffix[1:]) and path.is_file():
        numbered = {}
        for item in path.parent.iterdir():
            if (
                item.stem != path.stem
                or not re.fullmatch(r"[0-9]+", item.suffix[1:])
                or not item.is_file()
            ):
                continue
            index = int(item.suffix[1:])
            if index in numbered:
                raise ValueError("Duplicate disk image segment: " + item.name)
            numbered[index] = item
        if path not in numbered.values():
            raise ValueError("Selected numbered image segment is missing: " + path.name)
        ordered = sorted(numbered)
        if ordered[0] not in (0, 1):
            raise ValueError("Incomplete raw image: first numbered segment is missing.")
        for expected, index in enumerate(ordered, ordered[0]):
            if expected != index:
                raise ValueError(f"Incomplete raw image: numbered segment {expected} is missing.")
            if numbered[index].stat().st_size == 0:
                raise ValueError(f"Incomplete raw image: numbered segment {index} is empty.")
        return [numbered[index] for index in ordered]
    match = re.fullmatch(r"(?i)(.*)\.(e[0-9]{2}|[e-z][a-z]{2})", path.name)
    if not match or not path.is_file():
        return [path]
    if match.group(2)[1:].isalpha():
        # A rollover segment (EAA and following) may itself have been
        # selected. Distinguish it from ordinary .raw/.img filenames.
        with path.open("rb") as stream:
            if stream.read(8) != b"EVF\x09\x0d\x0a\xff\x00":
                return [path]
    base = match.group(1)

    def segment_number(extension):
        first, second, third = extension.upper()
        if second.isdigit() and third.isdigit():
            return int(second + third) if first == "E" else 0
        return 100 + (ord(first) - ord("E")) * 676 + (ord(second) - 65) * 26 + ord(third) - 65

    files = {}
    for item in path.parent.iterdir():
        found = re.fullmatch(
            r"(?i)" + re.escape(base) + r"\.([e-z](?:[a-z]{2}|[0-9]{2}))", item.name
        )
        if not found or not item.is_file():
            continue
        extension = found.group(1)
        if extension[1:].isalpha():
            # Ordinary files sharing the base name (e.g. image.raw) also fit
            # the rollover naming pattern. Only EWF headers qualify.
            with item.open("rb") as stream:
                if stream.read(8) != b"EVF\x09\x0d\x0a\xff\x00":
                    continue
        index = segment_number(extension)
        if index:
            if index in files:
                raise ValueError("Duplicate disk image segment: " + item.name)
            files[index] = item
    first = segment_number(match.group(2))
    if first and 1 not in files and first != 1:
        raise ValueError(f"Jeu EWF incomplet : le segment {base}.E01 est absent.")
    if 1 not in files:
        return [path]
    for expected, index in enumerate(sorted(files), 1):
        if index != expected:
            missing = f"{base}.E{expected:02d}" if expected <= 99 else f"{base} (#{expected})"
            raise ValueError(
                f"Jeu EWF incomplet : le segment {missing} est absent. "
                "Fournissez tous les segments de l’acquisition."
            )
    return [files[index] for index in sorted(files)]


def _image_segment_metadata(source):
    result = []
    for path in image_segments(source):
        info = path.stat()
        result.append(
            dict(
                name=path.name,
                size=info.st_size,
                modified_ns=info.st_mtime_ns,
                changed_ns=info.st_ctime_ns,
                device=info.st_dev,
                inode=info.st_ino,
            )
        )
    return result


def open_device(path):
    """Open a physical device read-only, with an explicit Windows disk length."""
    handle = open(path, "rb", buffering=0)
    try:
        if os.name == "nt":
            import ctypes
            import msvcrt
            from ctypes import wintypes

            ioctl = ctypes.WinDLL("kernel32", use_last_error=True).DeviceIoControl
            ioctl.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
                wintypes.LPVOID,
                wintypes.DWORD,
                wintypes.LPVOID,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
                wintypes.LPVOID,
            ]
            ioctl.restype = wintypes.BOOL
            length = ctypes.c_longlong()
            returned = wintypes.DWORD()
            if not ioctl(
                msvcrt.get_osfhandle(handle.fileno()),
                0x7405C,
                None,
                0,
                ctypes.byref(length),
                ctypes.sizeof(length),
                ctypes.byref(returned),
                None,
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            handle.size = length.value
        else:
            handle.seek(0, os.SEEK_END)
            handle.size = handle.tell()
            handle.seek(0)
        if handle.size <= 0:
            raise ValueError("Taille du périphérique indisponible")
        return handle
    except BaseException:
        handle.close()
        raise


class DiskCollection(Collection):
    # Same bytes on two partitions is two artifacts, not one read twice.
    deduplicate_content = False

    def __init__(
        self,
        source,
        workspace,
        pack,
        settings=None,
        progress=lambda _: None,
        ready=lambda _: None,
        source_kind="mounted",
        *,
        recovery_key="",
        prepare_publication=None,
    ):
        from fireblade.core.disk_browser import recovery_password

        self._recovery_key = recovery_password(recovery_key)
        if self._recovery_key and source_kind == "mounted":
            raise ValueError(
                "Use the raw device or image for a locked BitLocker volume. Mounted folders use the filesystem already exposed by the operating system."
            )
        if source_kind not in ("mounted", "image", "physical"):
            raise ValueError("Type de source disque inconnu")
        self.disk_source = str(source)
        self.workspace = Path(workspace).resolve()
        if source_kind == "mounted":
            root = Path(source).resolve()
            if not root.is_dir():
                raise ValueError("Volume ou dossier source introuvable")
            if root == self.workspace or root in self.workspace.parents:
                raise ValueError("Le case doit être stocké hors du volume analysé")
        if source_kind == "physical":
            from fireblade.core.disk_destination import check_physical_destination

            check_physical_destination(source, self.workspace)
        self.workspace.mkdir(parents=True, exist_ok=False)
        staging = self.workspace / "collection" / "artifacts"
        staging.mkdir(parents=True, exist_ok=False)
        super().__init__(
            staging, self.workspace / "collection", pack, settings, progress, organization="files"
        )
        self.ready = ready
        self._prepare_publication = prepare_publication
        self.report["disk"] = dict(
            source=self.disk_source,
            kind=source_kind,
            visited=0,
            extracted=0,
            artifacts=[],
            errors=[],
        )
        self.source_kind = source_kind
        # Report traversal problems separately without manufacturing parsed files.
        self.disk = self.report["disk"]
        self._probed_stats = {}
        self._captures = {}
        self._capture_companions = {}
        self._archive_parents = {}

    def prepare_output(self):
        # This new, private directory was created with the artifact staging area.
        pass

    def _verify_image_segments(self):
        try:
            current = _image_segment_metadata(self.disk_source)
        except (OSError, ValueError):
            current = None
        if current == self.disk["segments_at_open"]:
            self.disk["segment_metadata_check"] = "unchanged"
            return
        reason = "The disk image or its segments changed."
        self.disk["segment_metadata_check"] = "changed"
        self.disk["errors"].append(dict(partition="", path=self.disk_source, reason=reason))
        for entry in self.report["files"]:
            if entry["status"] == "pending":
                entry.update(status="error", error=reason)
        raise ValueError(reason)

    def _finish_import(self, **fields):
        try:
            if self._prepare_publication is not None and self.report["status"] in (
                "complete",
                "cancelled",
            ):
                if "segments_at_open" in self.disk:
                    try:
                        self._verify_image_segments()
                    finally:
                        atomic_json(self.output / "disk-source.json", self.disk)
                self._prepare_publication(self.report)
        except BaseException as exc:
            self.report.pop("host_publication", None)
            self.report.update(status="error", error=str(exc))
            raise
        finally:
            super()._finish_import(**fields)

    def _capture_metadata(self, entry):
        capture = self._captures.get(entry["path"])
        if capture:
            entry.update(
                (key, capture.get(key))
                for key in (
                    "size",
                    "sha256",
                    "collected",
                    "modified",
                    "created",
                    "accessed",
                    "changed",
                )
            )

    def open_archives(self, pending):
        # A staging file is a copy of an already acquired artifact, not a new
        # source. Seed its receipt before the ordinary readers (including archive
        # expansion) can examine it. A change between copying and parsing must
        # not silently replace the acquisition fingerprint.
        from fireblade.core.external_archives import volume_paths

        self._captures = {record["extracted"]: record for record in self.disk["artifacts"]}
        archive_groups = {}
        for source, entry in pending:
            self._capture_metadata(entry)
            if entry["path"] in self._capture_companions:
                entry["companions"] = dict(self._capture_companions[entry["path"]])
            volumes = volume_paths(source)
            if volumes:
                # The ordinary archive reader records its primary and every
                # adjacent volume. Compare those hashes to the acquisition,
                # not to a new snapshot taken only when decoding begins.
                group = archive_groups.setdefault(str(volumes[0]), {})
                for part in (*volumes, source):
                    capture = self._captures.get(str(part))
                    if capture:
                        group[str(part)] = capture["sha256"]
        for _source, entry in pending:
            if entry["path"] in archive_groups:
                entry["companions"] = archive_groups[entry["path"]]
        try:
            kept = super().open_archives(pending)
        finally:
            for _source, entry in pending:
                # Secondary volumes are marked as companion rows by
                # Collection; their receipt still describes the acquisition.
                self._capture_metadata(entry)
        self._archive_parents = {
            entry["path"]: entry["container"]
            for entry in self.report["files"]
            if entry.get("container")
        }
        return kept

    def _read_entry(self, source, entry):
        try:
            return super()._read_entry(source, entry)
        finally:
            # Collection timestamps describe the original evidence, not the
            # later time at which the local staging file was opened.
            self._capture_metadata(entry)

    def _capture_origin(self, entry):
        original = entry["path"]
        while original not in self._captures:
            original = self._archive_parents.get(original)
            if original is None:
                return None
        origin = dict(self._captures[original])
        if original != entry["path"]:
            label = self.label_for(Path(original))
            member = entry.get("label", "")
            if member.startswith(label + "!/"):
                # Retain the original archive's extraction receipt and use
                # its full in-image member path for the navigation tree.
                origin["relative"] += member[len(label) :]
        return origin

    def publish_results(self, start, entry):
        if entry["status"] not in ("complete", "attention"):
            # Keep diagnostic files, but never load unchecked outputs from a failed source.
            del self.report["documents"][start:]
            return
        # Parser errors may coexist with successful independent outputs.
        documents = self.report["documents"][start:]
        origin = self._capture_origin(entry)
        from fireblade.core.collection_organization import artifact_name

        for document in documents:
            artifact = ""
            for run in entry.get("runs", []):
                for output in run.get("outputs", []):
                    if output["analysis"] == document["path"]:
                        artifact = artifact_name(run["tool"], output["csv"])
            document["navigation"] = dict(origin or {}, disk=self.disk_source, artifact=artifact)
        if documents:
            self.ready(copy.deepcopy(documents))

    def copy_artifact(self, source, partition, relative, *, original=None, before=None):
        from fireblade.core.disk_browser import disk_entry_times

        check_cancel()
        path = relative.as_posix() if hasattr(relative, "as_posix") else str(relative)
        parts = PurePosixPath(path).parts
        if not parts or any(p in ("..", "/", "") or ":" in p or "\\" in p for p in parts):
            raise ValueError("Chemin source non sûr")
        target = self.root / partition / Path(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        digest = hashlib.sha256()
        if before is None:
            before = source.stat()
        times = disk_entry_times(source, before)
        copied_bytes = 0
        try:
            with (
                source.open("rb") as reader,
                tempfile.NamedTemporaryFile(
                    dir=target.parent, suffix=".partial", delete=False
                ) as writer,
            ):
                temporary = Path(writer.name)
                while block := reader.read(1024 * 1024):
                    check_cancel()
                    writer.write(block)
                    copied_bytes += len(block)
                    digest.update(block)
            after = source.stat()
            if copied_bytes != before.st_size:
                raise ValueError("Copie tronquée : taille différente de la source")
            if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
                raise ValueError("Source modifiée pendant la copie")
            check_cancel()
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        self.disk["extracted"] += 1
        self.disk["artifacts"].append(
            dict(
                source=str(source),
                partition=partition,
                relative=original or PurePosixPath(*parts).as_posix(),
                extracted=str(target),
                sha256=digest.hexdigest(),
                size=after.st_size,
                collected=datetime.now(UTC).isoformat(),
                **times,
            )
        )
        return target

    @staticmethod
    def companion_sources(source):
        with source.open("rb") as stream:
            magic = stream.read(16)
        suffixes = (
            (".log1", ".log2")
            if magic.startswith(b"regf")
            else (("-wal", "-shm", "-journal") if magic == b"SQLite format 3\0" else ())
        )
        from fireblade.core.generic_files import companion_paths

        companions = companion_paths(source, suffixes) if suffixes else []
        for path in companions:
            if path.is_symlink() or not path.is_file():
                raise ValueError("Compagnon inaccessible ou lien non suivi : " + str(path))
        return sorted(companions, key=lambda p: p.name.casefold()), bool(suffixes)

    def copy_artifact_group(self, source, partition, root):
        """Copy SQLite/hive companions together and reject a changing group."""
        # A header read can advance a mounted file's access time.
        snapshot = self._probed_stats.pop(source, None) or source.stat()
        companions, has_companions = self.companion_sources(source)
        originals = [source] + companions
        before = [snapshot, *(p.stat() for p in companions)]
        start = len(self.disk["artifacts"])
        try:
            copied = [
                self.copy_artifact(p, partition, p.relative_to(root), before=state)
                for p, state in zip(originals, before, strict=True)
            ]
            current, current_has_companions = self.companion_sources(source)
            if current_has_companions != has_companions or [p.name for p in current] != [
                p.name for p in companions
            ]:
                raise ValueError("Compagnons modifiés pendant la copie")
            for original, state, record in zip(originals, before, self.disk["artifacts"][start:]):
                check_cancel()
                digest = hashlib.sha256()
                with original.open("rb") as incoming:
                    while block := incoming.read(1024 * 1024):
                        check_cancel()
                        digest.update(block)
                after = original.stat()
                if (after.st_size, after.st_mtime_ns) != (
                    state.st_size,
                    state.st_mtime_ns,
                ) or digest.hexdigest() != record["sha256"]:
                    raise ValueError("Source ou compagnon modifié pendant la copie")
            if has_companions:
                self._capture_companions[str(copied[0])] = {
                    record["extracted"]: record["sha256"]
                    for record in self.disk["artifacts"][start + 1 :]
                }
            return copied[0]
        except BaseException:
            for record in self.disk["artifacts"][start:]:
                Path(record["extracted"]).unlink(missing_ok=True)
            del self.disk["artifacts"][start:]
            self.disk["extracted"] = len(self.disk["artifacts"])
            raise

    def walk_roots(self, on_error):
        """One walker, and it is the volume: artifacts are copied as it goes.

        The folder import walks one root per selection; a disk has a single source
        whose walker performs the extraction, so it is handed over unchanged.
        """
        return [self.walk_sources(on_error)]

    def walk_sources(self, on_error):
        from fireblade.core.disk_browser import is_volume_label, ntfs_artifact_stream

        target = None
        resources = ExitStack()
        try:
            if self.source_kind == "mounted":
                root = Path(self.disk_source).resolve()
                if not root.is_dir():
                    raise ValueError("Volume ou dossier source introuvable")
                if root == self.workspace or root in self.workspace.parents:
                    raise ValueError("Le case doit être stocké hors du volume analysé")
                roots = [("volume", root)]
            else:
                from fireblade.core.disk_browser import BITLOCKER_LOCKED, image_root, open_image

                self.progress("Ouverture du disque et détection des partitions…")
                if self.source_kind == "image":
                    self.disk["segments_at_open"] = _image_segment_metadata(self.disk_source)
                    self.disk["segment_metadata_check"] = "incomplete"
                target = resources.enter_context(
                    open_image(
                        self.disk_source,
                        recovery_key=self._recovery_key,
                        physical=self.source_kind == "physical",
                        empty_error="Aucun système de fichiers lisible : image sans partition exploitable.",
                    )
                )
                roots = []
                for index, fs in target.by_partition.items():
                    partition = f"partition-{index}"
                    if index in target.incomplete:
                        self.disk["errors"].append(
                            dict(partition=partition, path="/", reason=target.incomplete[index])
                        )
                    if fs is None and index in target.bitlocker:
                        self.disk["errors"].append(
                            dict(partition=partition, path="/", reason=BITLOCKER_LOCKED)
                        )
                    elif fs is not None:
                        roots.append((partition, image_root(fs)))
            for partition, root in roots:

                def failed(error, partition=partition):
                    self.disk["errors"].append(
                        dict(
                            partition=partition,
                            path=str(getattr(error, "filename", None) or ""),
                            reason=str(error),
                        )
                    )
                    on_error(error)

                if self.source_kind == "mounted":
                    walker = os.walk(root, followlinks=False, onerror=failed)
                else:
                    walker = root.walk(on_error=failed, follow_symlinks=False)
                for directory, dirs, names in walker:
                    check_cancel()
                    # Dissect paths are POSIX even on Windows; joining another
                    # TargetPath can mix pathlib flavours on Python 3.11.
                    directory = (
                        root / directory.relative_to(root).as_posix()
                        if hasattr(directory, "relative_to")
                        else Path(directory)
                    )
                    for name in list(dirs):
                        child = directory / name
                        # Dissect's NTFS is_symlink includes mount-point reparse
                        # tags. Its pathlib is_junction adapter is broken in 3.25.1.
                        if child.is_symlink() or (
                            self.source_kind == "mounted"
                            and hasattr(child, "is_junction")
                            and child.is_junction()
                        ):
                            dirs.remove(name)
                    self._probed_stats.clear()
                    for name in names:
                        check_cancel()
                        source = directory / name
                        try:
                            if directory == root and is_volume_label(source):
                                continue
                            self.disk["visited"] += 1
                            if self.disk["visited"] % 100 == 0:
                                self.progress(
                                    f"Découverte : {self.disk['visited']} fichiers · {self.disk['extracted']} artefacts copiés · {source}"
                                )
                            wanted = candidate(source)
                            named = ntfs_artifact_stream(source)
                            if named:
                                from dissect.target.exceptions import (
                                    FileNotFoundError as NtfsMissing,
                                )

                                stream, stream_directory, attribute = named
                                try:
                                    stream.stat()
                                except NtfsMissing:
                                    pass
                                else:
                                    relative = source.relative_to(root)
                                    original = f"{relative.as_posix()}:{attribute}"
                                    staged = relative.parent / stream_directory / attribute
                                    self.progress("Extraction en lecture seule : " + str(stream))
                                    copied = self.copy_artifact(
                                        stream, partition, staged, original=original
                                    )
                                    yield copied.parent, [], [copied.name]
                            # A genuine $Secure (and some $UsnJrnl files) can
                            # have a named stream without any unnamed $DATA.
                            if not wanted:
                                continue
                            if source.is_symlink() or not source.is_file():
                                continue
                            # Do not parse a SQLite sidecar independently when
                            # it is already transported with its owning database.
                            suffix = next(
                                (
                                    s
                                    for s in ("-wal", "-shm", "-journal")
                                    if name.casefold().endswith(s)
                                ),
                                None,
                            )
                            if suffix:
                                owner = source.with_name(name[: -len(suffix)])
                                if owner.is_file() and not owner.is_symlink() and candidate(owner):
                                    if owner not in self._probed_stats:
                                        self._probed_stats[owner] = owner.stat()
                                    with owner.open("rb") as stream:
                                        if stream.read(16) == b"SQLite format 3\0":
                                            continue
                            self.progress("Extraction en lecture seule : " + str(source))
                            copied = self.copy_artifact_group(source, partition, root)
                            yield copied.parent, [], [copied.name]
                        except Exception as exc:
                            if isinstance(exc, OperationCancelled):
                                raise
                            self.disk["errors"].append(
                                dict(partition=partition, path=str(source), reason=str(exc))
                            )
                            self.report["files"].append(
                                dict(
                                    path=str(source),
                                    partition=partition,
                                    status="error",
                                    tools=[],
                                    error=str(exc),
                                )
                            )
            if self.source_kind == "image":
                self._verify_image_segments()
        finally:
            self._recovery_key = ""
            resources.close()
            atomic_json(self.output / "disk-source.json", self.disk)
