"""Case-owned memory images and symbol files, acquired and verified by Host."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Iterable, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path
from unicodedata import category

from fireblade.core.errors import OperationCancelled, job_cancelled

BLOCK_BYTES = 1024**2
MAX_SOURCE_BYTES = 4 * 1024**4
MAX_SYMBOL_BYTES = 256 * 1024**2
MAX_RECORD_BYTES = 4096
MAX_SOURCE_RECEIPT_BYTES = 24 * 1024
MAX_SOURCE_LABEL_CHARS = 160
MAX_UPLOAD_CHUNK_BYTES = 64 * 1024**2
UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
HEX = re.compile(r"[0-9a-f]{64}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
REMOTE_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
REMOTE_ETAG = re.compile(r'"[!#-~]+"')
SYMBOL_SUFFIXES = (".json", ".json.xz", ".json.gz", ".json.bz2")
PUBLIC_FIELDS = ("id", "name", "size", "sha256", "os")
RECEIPT_STATES = ("active", "removing", "removing-external", "removed")


class UploadOffsetConflict(ValueError):
    def __init__(self, expected_offset: int):
        super().__init__(f"Resume the memory upload at byte {expected_offset}.")
        self.expected_offset = expected_offset


class UploadInProgress(ValueError):
    """A memory upload is currently being written or verified."""


@contextmanager
def _directory(path: Path, *, create: bool = False):
    """Walk directories relative to open handles, refusing links at each level."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("An absolute path within the case or an allowed mount is required.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
                else:
                    os.fsync(descriptor)
            try:
                child = os.open(part, flags, dir_fd=descriptor)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise ValueError("A memory storage directory is a link or is invalid.") from exc
                raise
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def _open_file(path: Path, *, writable: bool = False):
    with _directory(path.parent) as directory:
        access = os.O_RDWR if writable else os.O_RDONLY
        try:
            descriptor = os.open(
                path.name, access | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
            )
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError("A memory file cannot be a symbolic link.") from exc
            raise
    with os.fdopen(descriptor, "r+b" if writable else "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("A regular memory file is required.")
        yield stream


@contextmanager
def _staged_file(directory: int, *, readable: bool = False):
    name = f"{uuid.uuid4().hex}.partial"
    access = os.O_RDWR if readable else os.O_WRONLY
    descriptor = os.open(name, access | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(descriptor, "w+b" if readable else "wb") as stream:
            yield name, stream
    finally:
        with suppress(FileNotFoundError):
            os.unlink(name, dir_fd=directory)


def _publish_file(staging: int, name: str, final: int, filename: str) -> bool:
    """Make a complete file visible without replacing a concurrent publication."""
    try:
        os.link(name, filename, src_dir_fd=staging, dst_dir_fd=final, follow_symlinks=False)
    except FileExistsError:
        return False
    os.fsync(final)
    return True


def _verified_digest(stream, check):
    if check is None:
        return hashlib.file_digest(stream, "sha256").hexdigest()
    digest = hashlib.sha256()
    while True:
        check()
        block = stream.read(BLOCK_BYTES)
        if not block:
            return digest.hexdigest()
        digest.update(block)


def _fingerprint(stream):
    info = os.fstat(stream.fileno())
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _blocks(stream):
    return iter(lambda: stream.read(BLOCK_BYTES), b"")


def _validate_name(name: str, os_family: str) -> None:
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name.encode("utf-8", errors="surrogatepass")) > 255
        or name in (".", "..")
        or any(ord(char) < 32 or ord(char) == 127 or char in "/\\" for char in name)
    ):
        raise ValueError("A valid memory file name is required.")
    if os_family not in ("linux", "windows"):
        raise ValueError("Choose a Windows or Linux memory source.")


def _source_label(label: str | None) -> str | None:
    if label is None:
        return None
    if isinstance(label, str):
        trimmed = label.strip()
        if 1 <= len(trimmed) <= MAX_SOURCE_LABEL_CHARS and not any(
            category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in label
        ):
            return trimmed
    raise ValueError("A memory source label must contain 1–160 characters on one line.")


def _ensure_space(directory: int, size: int) -> None:
    space = os.fstatvfs(directory)
    if size > space.f_bavail * space.f_frsize:
        raise ValueError("The memory destination lacks space for this file.")


def _read_record(path: Path, *, max_bytes: int = MAX_RECORD_BYTES) -> dict:
    with _open_file(path) as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("The memory record exceeds its size limit.")
    record = json.loads(data)
    if not isinstance(record, dict):
        raise ValueError("Invalid memory record.")
    return record


def _validate_size(value: int | None, limit: int) -> None:
    if value is not None and (type(value) is not int or not 1 <= value <= limit):
        raise ValueError(f"Memory file size must be between 1 and {limit:,} bytes.")


def _validate_hash(value: str) -> None:
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise ValueError("A SHA-256 fingerprint is required.")


def _transfer(directory, stream, chunks, limit, expected_size, expected_sha256):
    if expected_size:
        _ensure_space(directory, expected_size)
    size = 0
    digest = hashlib.sha256()
    for block in chunks:
        size += len(block)
        if size > limit or (expected_size is not None and size > expected_size):
            raise ValueError("The memory file exceeds its declared size or storage limit.")
        if expected_size is None:
            _ensure_space(directory, len(block))
        digest.update(block)
        stream.write(block)
    sha256 = digest.hexdigest()
    _validate_size(size, limit)
    if expected_size is not None and size != expected_size:
        raise ValueError("The memory transfer did not match its declared size.")
    if expected_sha256 is not None and sha256 != expected_sha256:
        raise ValueError("The memory file did not match its declared SHA-256.")
    return size, sha256


def _archive_provenance(value) -> dict:
    if not isinstance(value, dict) or set(value) != {"id", "sha256", "member", "index", "format"}:
        raise ValueError("Invalid memory archive provenance.")
    _validate_hash(value["id"])
    _validate_hash(value["sha256"])
    member = value["member"]
    if (
        not isinstance(member, str)
        or not 1 <= len(member.encode("utf-8", errors="surrogatepass")) <= 768
        or type(value["index"]) is not int
        or value["index"] < 0
        or value["format"] not in ("zip", "tar", "tar.gz", "gzip")
    ):
        raise ValueError("Invalid memory archive provenance.")
    return dict(value)


def _object_key(key):
    if (
        not isinstance(key, str)
        or not 1 <= len(key.encode("utf-8", errors="surrogatepass")) <= 1024
        or any(part in ("", ".", "..") for part in key.split("/"))
        or any(ord(char) < 32 or ord(char) == 127 or char == "\\" for char in key)
    ):
        raise ValueError("An object key without relative path segments is required.")
    return key


def _version_id(value):
    if value is not None and (
        not isinstance(value, str)
        or not 1 <= len(value) <= 1024
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError("The object version identifier is invalid.")
    return value


def _remote_provenance(value) -> dict:
    if not isinstance(value, dict) or set(value) != {
        "connector_id",
        "bucket",
        "key",
        "version_id",
        "etag",
    }:
        raise ValueError("Invalid remote memory source provenance.")
    connector, bucket, etag = value["connector_id"], value["bucket"], value["etag"]
    if (
        not isinstance(connector, str)
        or not LABEL.fullmatch(connector)
        or not isinstance(bucket, str)
        or not REMOTE_BUCKET.fullmatch(bucket)
        or not isinstance(etag, str)
        or len(etag) > 1024
        or not REMOTE_ETAG.fullmatch(etag)
    ):
        raise ValueError("Invalid remote memory source provenance.")
    _object_key(value["key"])
    _version_id(value["version_id"])
    return dict(value)


def _record_id(
    kind: str,
    name: str,
    os_family: str,
    digest: str,
    destination: str,
    archive: dict | None = None,
    remote: dict | None = None,
) -> str:
    fields = [kind, name, os_family, digest, destination]
    if archive is not None:
        fields.append(archive)
    if remote is not None:
        fields.append(remote)
    identity = json.dumps(fields, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(identity.encode("ascii")).hexdigest()


def _symbol_suffix(name: str) -> str:
    for suffix in SYMBOL_SUFFIXES:
        if name.lower().endswith(suffix):
            return suffix
    raise ValueError(
        "Use a Volatility JSON symbol file, optionally compressed with XZ, gzip or bzip2."
    )


def _payload_name(kind: str, record: dict) -> str:
    if kind == "symbols":
        return record["id"] + ".isf" + _symbol_suffix(record["name"])
    return record["id"] + ".data"


def _receipt_name(identifier: str, state: str) -> str:
    return identifier + (".json" if state == "active" else f".{state}.json")


class MemorySources:
    def __init__(
        self,
        case_folder: Path,
        *,
        allowed_roots: Iterable[Path] = (),
        destinations: Mapping[str, Path] | None = None,
    ):
        self.case_folder = Path(case_folder).absolute()
        self.allowed_roots = (
            self.case_folder / "evidence",
            *(Path(path) for path in allowed_roots),
        )
        mounted_evidence = Path(os.environ.get("FIREBLADE_MEMORY_EVIDENCE_ROOT", ""))
        if (
            mounted_evidence.is_absolute()
            and mounted_evidence != Path(mounted_evidence.anchor)
            and ".." not in mounted_evidence.parts
        ):
            self.allowed_roots += (mounted_evidence,)
        self.destinations = {key: Path(path) for key, path in (destinations or {}).items()}

    def _destination(self, label: str) -> Path:
        if label == "":
            return self.case_folder
        if not isinstance(label, str) or not LABEL.fullmatch(label):
            raise ValueError("Choose a configured memory destination.")
        if label not in self.destinations:
            raise ValueError("The memory destination is unavailable. Reconnect its drive.")
        with _directory(self.destinations[label]):
            return self.destinations[label]

    @staticmethod
    def _staging(base: Path) -> Path:
        return base / ".upload-staging" / "memory"

    @staticmethod
    def _receipts(base: Path, kind: str) -> Path:
        return base / "memory" / kind

    @staticmethod
    def _payloads(base: Path, kind: str) -> Path:
        if kind == "symbols":
            return base / "memory" / "symbols"
        return base / "evidence" / "memory"

    def _roots(self):
        """Case packages preserve auxiliary paths under a case-extra directory."""
        base = self.case_folder
        while True:
            try:
                with _directory(base):
                    pass
            except FileNotFoundError:
                return
            yield base
            base /= "case-extra"

    @staticmethod
    def _public(record: dict, *, include_label: bool = True) -> dict:
        public = {key: record[key] for key in PUBLIC_FIELDS}
        for field in ("archive", "remote"):
            if field in record:
                public[field] = record[field]
        if include_label and "label" in record:
            public["label"] = record["label"]
        return public

    def _read_receipt(self, base: Path, kind: str, identifier: str, state: str) -> dict:
        record = _read_record(
            self._receipts(base, kind) / _receipt_name(identifier, state),
            max_bytes=MAX_SOURCE_RECEIPT_BYTES,
        )
        if (
            type(record.get("version")) is not int
            or record["version"] != 1
            or record.get("id") != identifier
            or not {*PUBLIC_FIELDS, "destination"} <= record.keys()
        ):
            raise ValueError("Invalid memory source receipt.")
        name, os_family = record["name"], record["os"]
        digest, destination = record["sha256"], record["destination"]
        _validate_name(name, os_family)
        if type(record["size"]) is not int:
            raise ValueError("Invalid memory source receipt size.")
        _validate_size(record["size"], MAX_SYMBOL_BYTES if kind == "symbols" else MAX_SOURCE_BYTES)
        _validate_hash(digest)
        archive = _archive_provenance(record["archive"]) if "archive" in record else None
        remote = _remote_provenance(record["remote"]) if "remote" in record else None
        if "label" in record and (
            kind != "sources"
            or not isinstance(record["label"], str)
            or _source_label(record["label"]) != record["label"]
        ):
            raise ValueError("Invalid memory source label in the receipt.")
        if (
            not isinstance(destination, str)
            or (destination and (kind == "symbols" or not LABEL.fullmatch(destination)))
            or (remote is not None and kind != "sources")
            or (archive is not None and kind == "symbols" and archive["format"] != "zip")
            or _record_id(kind, name, os_family, digest, destination, archive, remote) != identifier
        ):
            raise ValueError("Invalid memory source receipt identity.")
        return record

    def _receipt_at(self, base: Path, kind: str, identifier: str) -> tuple[dict, str]:
        for state in RECEIPT_STATES:
            try:
                return self._read_receipt(base, kind, identifier, state), state
            except FileNotFoundError:
                continue
        raise FileNotFoundError("The memory source is unavailable.")

    def _find(
        self, kind: str, identifier: str, *, include_removed: bool = False
    ) -> tuple[Path, dict, str]:
        _validate_hash(identifier)
        for base in self._roots():
            try:
                record, state = self._receipt_at(base, kind, identifier)
            except FileNotFoundError:
                continue
            if include_removed or state == "active":
                return base, record, state
            break
        raise FileNotFoundError("The memory source is unavailable.")

    def _list(self, kind: str) -> list[dict]:
        records = {}
        for base in self._roots():
            try:
                with _directory(self._receipts(base, kind)) as directory:
                    names = os.listdir(directory)
            except FileNotFoundError:
                continue
            for name in sorted(names):
                identifier, _, state = name.removesuffix(".json").partition(".")
                if (
                    name.endswith(".json")
                    and HEX.fullmatch(identifier)
                    and state in ("", *RECEIPT_STATES[1:])
                    and identifier not in records
                ):
                    receipt, state = self._receipt_at(base, kind, identifier)
                    records[identifier] = self._public(receipt) if state == "active" else None
        return [record for record in records.values() if record is not None]

    def _record_path(self, base: Path, kind: str, record: dict) -> Path:
        local = self._payloads(base, kind) / _payload_name(kind, record)
        if not record["destination"] or local.exists() or local.is_symlink():
            return local
        return self._external_payload_path(base, kind, record)

    def _external_payload_path(self, base: Path, kind: str, record: dict) -> Path:
        destination = record["destination"]
        name = _payload_name(kind, record)
        if base == self.case_folder:
            return self._payloads(self._destination(destination), kind) / name
        return base / "evidence" / ".destinations" / destination / "memory" / name

    @staticmethod
    def _verify_open_file(stream, record: dict, verify: bool = True, *, check=None) -> tuple:
        before = _fingerprint(stream)
        if (
            before[2] == record["size"]
            and (not verify or _verified_digest(stream, check) == record["sha256"])
            and _fingerprint(stream) == before
        ):
            return before
        raise ValueError("The memory file changed after it was acquired.")

    def _verify(self, path: Path, record: dict, verify: bool = True) -> None:
        with _open_file(path) as stream:
            self._verify_open_file(stream, record, verify)

    def _write_receipt(self, kind: str, record: dict) -> dict:
        with (
            _directory(self._staging(self.case_folder), create=True) as staging,
            _staged_file(staging) as (filename, stream),
            _directory(self._receipts(self.case_folder, kind), create=True) as final,
        ):
            stream.write(json.dumps(record, ensure_ascii=True).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
            if not _publish_file(staging, filename, final, record["id"] + ".json"):
                existing = self._read_receipt(self.case_folder, kind, record["id"], "active")
                if {key: value for key, value in existing.items() if key != "label"} != record:
                    raise ValueError(
                        "The memory source receipt conflicts with its existing identity."
                    )
                return existing
        return record

    def _publish(
        self,
        kind: str,
        area: Path,
        record: dict,
        staging: int,
        filename: str,
    ) -> dict:
        folder = self._payloads(area, kind)
        name = _payload_name(kind, record)
        with _directory(folder, create=True) as final:
            if not _publish_file(staging, filename, final, name):
                self._verify(folder / name, record)
        return self._public(self._write_receipt(kind, record))

    def _add(
        self,
        kind: str,
        name: str,
        os_family: str,
        chunks: Iterable[bytes],
        *,
        expected_size: int | None,
        expected_sha256: str | None,
        destination: str = "",
        archive: dict | None = None,
        remote: dict | None = None,
    ) -> dict:
        if archive is not None:
            archive = _archive_provenance(archive)
            if kind == "symbols" and archive["format"] != "zip":
                raise ValueError("A symbol package must be a ZIP archive.")
        if remote is not None:
            remote = _remote_provenance(remote)
        _validate_name(name, os_family)
        if kind == "symbols":
            _symbol_suffix(name)
        limit = MAX_SYMBOL_BYTES if kind == "symbols" else MAX_SOURCE_BYTES
        _validate_size(expected_size, limit)
        if expected_sha256 is not None:
            _validate_hash(expected_sha256)
        area = self._destination(destination)
        with (
            _directory(self._staging(area), create=True) as staging,
            _staged_file(staging) as (filename, stream),
        ):
            size, sha256 = _transfer(staging, stream, chunks, limit, expected_size, expected_sha256)
            stream.flush()
            os.fchmod(stream.fileno(), 0o400)
            os.fsync(stream.fileno())
            record = {
                "version": 1,
                "id": _record_id(kind, name, os_family, sha256, destination, archive, remote),
                "name": name,
                "size": size,
                "sha256": sha256,
                "os": os_family,
                "destination": destination,
            }
            if archive is not None:
                record["archive"] = archive
            if remote is not None:
                record["remote"] = remote
            if archive is not None and job_cancelled():
                raise OperationCancelled()
            return self._publish(kind, area, record, staging, filename)

    def add_source(
        self,
        name: str,
        os_family: str,
        chunks: Iterable[bytes],
        *,
        expected_size: int | None = None,
        expected_sha256: str | None = None,
        destination: str = "",
        archive: dict | None = None,
        remote: dict | None = None,
    ) -> dict:
        with self._locked_inventory("sources", shared=True):
            return self._add(
                "sources",
                name,
                os_family,
                chunks,
                expected_size=expected_size,
                expected_sha256=expected_sha256,
                destination=destination,
                archive=archive,
                remote=remote,
            )

    def add_path(
        self,
        path: str | Path,
        os_family: str,
        *,
        expected_sha256: str | None = None,
        destination: str = "",
    ) -> dict:
        path = Path(path)
        if (
            not path.is_absolute()
            or ".." in path.parts
            or not any(
                root.is_absolute() and path.is_relative_to(root) for root in self.allowed_roots
            )
        ):
            raise ValueError("Choose a memory source within an allowed mount.")
        with _open_file(path) as incoming:
            before = _fingerprint(incoming)

            def verified_blocks():
                yield from _blocks(incoming)
                if _fingerprint(incoming) != before:
                    raise ValueError("The memory source changed during acquisition.")

            return self.add_source(
                path.name,
                os_family,
                verified_blocks(),
                expected_size=before[2],
                expected_sha256=expected_sha256,
                destination=destination,
            )

    def add_symbols(
        self,
        name: str,
        os_family: str,
        chunks: Iterable[bytes],
        *,
        expected_size: int | None = None,
        expected_sha256: str | None = None,
        archive: dict | None = None,
    ) -> dict:
        with self._locked_inventory("symbols", shared=True):
            return self._add(
                "symbols",
                name,
                os_family,
                chunks,
                expected_size=expected_size,
                expected_sha256=expected_sha256,
                archive=archive,
            )

    @contextmanager
    def open_symbol_package(self, chunks, *, expected_size, expected_sha256):
        _validate_hash(expected_sha256)
        _validate_size(expected_size, MAX_SYMBOL_BYTES)
        with (
            _directory(self._staging(self.case_folder), create=True) as staging,
            _staged_file(staging, readable=True) as (_, stream),
        ):
            _transfer(staging, stream, chunks, MAX_SYMBOL_BYTES, expected_size, expected_sha256)
            stream.seek(0)
            yield stream

    @contextmanager
    def _locked_inventory(self, kind: str, *, shared: bool = False):
        import fcntl

        with _directory(self._staging(self.case_folder), create=True) as directory:
            lock = os.open(
                kind + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=directory
            )
            with os.fdopen(lock, "rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
                yield directory

    def remove_source(self, identifier: str) -> dict:
        """Withdraw the verified case copy. The caller must protect dependent evidence and runs."""
        return self._remove("sources", identifier)

    def remove_symbol(self, identifier: str) -> dict:
        """Retain the validated acquisition receipt while withdrawing its symbol bytes."""
        return self._remove("symbols", identifier)

    @staticmethod
    def _move_receipt(directory: int, identifier: str, old: str, new: str) -> None:
        os.replace(
            _receipt_name(identifier, old),
            _receipt_name(identifier, new),
            src_dir_fd=directory,
            dst_dir_fd=directory,
        )
        os.fsync(directory)

    def _remove(self, kind: str, identifier: str) -> dict:
        _validate_hash(identifier)
        with self._locked_inventory(kind):
            base, record, state = self._find(kind, identifier, include_removed=True)
            if state == "removed":
                return self._public(record)

            local = self._payloads(base, kind) / _payload_name(kind, record)
            if state == "active":
                path = self._record_path(base, kind, record)
            elif state == "removing-external":
                # Resume on the original destination even if a local copy now exists.
                path = self._external_payload_path(base, kind, record)
            else:
                path = local

            with (
                _directory(self._receipts(base, kind)) as receipts,
                _directory(path.parent) as directory,
            ):
                try:
                    with _open_file(path) as stream:
                        fingerprint = self._verify_open_file(stream, record)
                except FileNotFoundError:
                    if state == "active":
                        raise
                else:
                    info = os.stat(path.name, follow_symlinks=False, dir_fd=directory)
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_uid != os.geteuid()
                        or info.st_nlink != 1
                        or (
                            info.st_dev,
                            info.st_ino,
                            info.st_size,
                            info.st_mtime_ns,
                            info.st_ctime_ns,
                        )
                        != fingerprint
                    ):
                        raise ValueError("The memory payload is not an intact case-owned file.")
                    if state == "active":
                        # Restored data can be local while preserving its original destination label.
                        pending = "removing" if path == local else "removing-external"
                        self._move_receipt(receipts, identifier, state, pending)
                        state = pending
                    os.unlink(path.name, dir_fd=directory)
                os.fsync(directory)
                self._move_receipt(receipts, identifier, state, "removed")
            return self._public(record)

    def list_sources(self) -> list[dict]:
        return self._list("sources")

    def list_symbols(self) -> list[dict]:
        return self._list("symbols")

    def set_source_label(self, identifier: str, label: str | None) -> dict:
        _validate_hash(identifier)
        label = _source_label(label)
        with self._locked_inventory("sources") as staging:
            base, record, _ = self._find("sources", identifier)
            if record.get("label") == label:
                return self._public(record)
            if label is None:
                record.pop("label", None)
            else:
                record["label"] = label
            data = json.dumps(record, ensure_ascii=True).encode("ascii")
            if len(data) > MAX_SOURCE_RECEIPT_BYTES:
                raise ValueError("The memory source receipt exceeds its size limit.")
            with (
                _staged_file(staging) as (filename, stream),
                _directory(self._receipts(base, "sources")) as directory,
            ):
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(
                    filename,
                    _receipt_name(identifier, "active"),
                    src_dir_fd=staging,
                    dst_dir_fd=directory,
                )
                os.fsync(directory)
        return self._public(record)

    def get_source(self, identifier: str) -> dict:
        """Return the immutable public fields used by run and archive receipts."""
        return self._public(self._find("sources", identifier)[1], include_label=False)

    def get_symbols(self, identifier: str) -> dict:
        return self._public(self._find("symbols", identifier)[1])

    @contextmanager
    def open_source(self, identifier: str, *, verify: bool = True, check=None):
        """Use a single verified file handle for archive inspection and member extraction."""
        base, record, _ = self._find("sources", identifier)
        with _open_file(self._record_path(base, "sources", record)) as stream:
            fingerprint = self._verify_open_file(stream, record, verify, check=check)
            stream.seek(0)
            yield stream, fingerprint

    def source_path(self, identifier: str, *, verify: bool = True) -> Path:
        base, record, _ = self._find("sources", identifier)
        path = self._record_path(base, "sources", record)
        self._verify(path, record, verify)
        return path

    def analysis_source(self, source, *, previous=None, check=None):
        """Pin the receipt and verify a capture, then compare its identity within one run."""
        base, record, _ = self._find("sources", source["id"])
        if self._public(record, include_label=False) != {
            key: value for key, value in source.items() if key != "label"
        }:
            raise ValueError("The memory source receipt changed after analysis was requested.")
        path = self._record_path(base, "sources", record)
        with _open_file(path) as stream:
            if check:
                check()
            fingerprint = self._verify_open_file(stream, record, previous is None, check=check)
            identity = path, fingerprint
            if previous is not None and identity != previous:
                raise ValueError("The memory file changed after it was acquired.")
        return identity

    def symbol_path(self, identifier: str, *, verify: bool = True) -> Path:
        base, record, _ = self._find("symbols", identifier)
        path = self._record_path(base, "symbols", record)
        self._verify(path, record, verify)
        return path

    def _uploads(self) -> Path:
        return self._staging(self.case_folder) / "sessions"

    def _read_upload(self, upload_id: str) -> dict:
        if not isinstance(upload_id, str) or not UPLOAD_ID.fullmatch(upload_id):
            raise ValueError("Invalid memory upload ID.")
        record = _read_record(self._uploads() / (upload_id + ".json"))
        if (
            record.get("version") != 1
            or record.get("id") != upload_id
            or type(record.get("size")) is not int
            or type(record.get("offset")) is not int
            or not 0 <= record["offset"] <= record["size"]
        ):
            raise ValueError("Invalid memory upload receipt.")
        return record

    @contextmanager
    def _locked_upload(self, upload_id: str, *, wait: bool = True):
        import fcntl

        if not isinstance(upload_id, str) or not UPLOAD_ID.fullmatch(upload_id):
            raise ValueError("Invalid memory upload ID.")
        with _directory(self._uploads()) as directory:
            lock = os.open(
                upload_id + ".lock",
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                0o600,
                dir_fd=directory,
            )
            with os.fdopen(lock, "rb") as stream:
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise UploadInProgress(
                        "This memory upload is busy. Try again shortly."
                    ) from exc
                yield directory, self._read_upload(upload_id)

    @staticmethod
    def _save_upload(directory: int, upload: dict) -> None:
        with _staged_file(directory) as (filename, stream):
            stream.write(json.dumps(upload, ensure_ascii=True).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
            # Keep the stage name attached until the context manager removes it.
            pending = upload["id"] + ".pending"
            recipient = upload["id"] + ".json"
            try:
                os.unlink(pending, dir_fd=directory)
            except FileNotFoundError:
                pass
            os.link(filename, pending, src_dir_fd=directory, dst_dir_fd=directory)
            os.replace(pending, recipient, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)

    @staticmethod
    def _public_upload(upload: dict) -> dict:
        fields = ("id", "name", "os", "size", "offset", "source")
        return {key: upload[key] for key in fields if key in upload}

    def begin_upload(
        self,
        name: str,
        os_family: str,
        size: int,
        *,
        expected_sha256: str | None = None,
        destination: str = "",
    ) -> dict:
        _validate_name(name, os_family)
        if size is None:
            raise ValueError("Declare the size of the memory image before starting the upload.")
        _validate_size(size, MAX_SOURCE_BYTES)
        if expected_sha256 is not None:
            _validate_hash(expected_sha256)
        area = self._destination(destination)
        upload_id = uuid.uuid4().hex
        upload = {
            "version": 1,
            "id": upload_id,
            "name": name,
            "os": os_family,
            "size": size,
            "offset": 0,
            "destination": destination,
            "expected_sha256": expected_sha256,
        }
        with (
            _directory(self._uploads(), create=True) as sessions,
            _directory(self._staging(area), create=True) as staging,
        ):
            _ensure_space(staging, size)
            filename = upload_id + ".upload"
            descriptor = os.open(
                filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=staging
            )
            os.close(descriptor)
            os.fsync(staging)
            self._save_upload(sessions, upload)
        return self._public_upload(upload)

    def get_upload(self, upload_id: str) -> dict:
        # Writers replace the receipt atomically, so readers see the last confirmed offset.
        return self._public_upload(self._read_upload(upload_id))

    def write_upload(self, upload_id: str, offset: int, chunks: Iterable[bytes]) -> dict:
        current = self._read_upload(upload_id)
        if current["offset"] == current["size"]:
            if offset != current["offset"]:
                raise UploadOffsetConflict(current["offset"])
            raise ValueError("The memory upload has received all of its bytes.")
        with self._locked_upload(upload_id) as (directory, upload):
            if type(offset) is not int or offset != upload["offset"]:
                raise UploadOffsetConflict(upload["offset"])
            if "source" in upload or offset == upload["size"]:
                raise ValueError("The memory upload has received all of its bytes.")
            area = self._destination(upload["destination"])
            limit = min(upload["size"] - offset, MAX_UPLOAD_CHUNK_BYTES)
            received = 0
            with _open_file(self._staging(area) / (upload_id + ".upload"), writable=True) as stream:
                if os.fstat(stream.fileno()).st_size < offset:
                    raise ValueError("The uploaded image is shorter than its recorded offset.")
                stream.truncate(offset)
                stream.seek(offset)
                for block in chunks:
                    received += len(block)
                    if received > limit:
                        raise ValueError(
                            "The upload chunk exceeds its size limit or the declared image size."
                        )
                    stream.write(block)
                if not received:
                    raise ValueError("The memory upload chunk is empty.")
                stream.flush()
                os.fsync(stream.fileno())
            upload["offset"] += received
            self._save_upload(directory, upload)
            return self._public_upload(upload)

    def complete_upload(self, upload_id: str) -> dict:
        with self._locked_upload(upload_id) as (directory, upload):
            filename = upload_id + ".upload"
            if "source" in upload:
                # The receipt is saved before removing the staging file. A retry
                # after an interrupted unlink must complete that cleanup.
                source = upload["source"]
                destination = self._staging(self._destination(upload["destination"]))
                with suppress(FileNotFoundError), _directory(destination) as staging:
                    with _open_file(destination / filename) as stream:
                        expected = self._verify_open_file(stream, source)
                        info = os.stat(filename, dir_fd=staging, follow_symlinks=False)
                        actual = (
                            info.st_dev,
                            info.st_ino,
                            info.st_size,
                            info.st_mtime_ns,
                            info.st_ctime_ns,
                        )
                        if actual != expected:
                            raise ValueError("The staged memory file changed before cleanup.")
                        os.unlink(filename, dir_fd=staging)
                    os.fsync(staging)
                return source
            if upload["offset"] != upload["size"]:
                raise ValueError("The memory upload is incomplete.")
            area = self._destination(upload["destination"])
            with _open_file(self._staging(area) / filename) as stream:
                before = _fingerprint(stream)
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if before[2] != upload["size"] or _fingerprint(stream) != before:
                    raise ValueError("The uploaded image changed before completion.")
                if upload["expected_sha256"] is not None and digest != upload["expected_sha256"]:
                    raise ValueError("The uploaded image did not match its declared SHA-256.")
                os.fchmod(stream.fileno(), 0o400)
                os.fsync(stream.fileno())
            record = {
                "version": 1,
                "id": _record_id(
                    "sources", upload["name"], upload["os"], digest, upload["destination"]
                ),
                "name": upload["name"],
                "size": upload["size"],
                "sha256": digest,
                "os": upload["os"],
                "destination": upload["destination"],
            }
            with (
                self._locked_inventory("sources", shared=True),
                _directory(self._staging(area)) as staging,
            ):
                source = self._publish("sources", area, record, staging, filename)
                upload["source"] = source
                self._save_upload(directory, upload)
                os.unlink(filename, dir_fd=staging)
                os.fsync(staging)
            return source

    def abort_upload(self, upload_id: str) -> None:
        with self._locked_upload(upload_id, wait=False) as (directory, upload):
            if "source" in upload:
                raise ValueError("This memory upload has already been published as a source.")
            area = self._destination(upload["destination"])
            with _directory(self._staging(area)) as staging:
                os.unlink(upload_id + ".upload", dir_fd=staging)
                os.fsync(staging)
            os.unlink(upload_id + ".json", dir_fd=directory)
            os.fsync(directory)
