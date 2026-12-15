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
from contextlib import contextmanager
from pathlib import Path

BLOCK_BYTES = 1024**2
MAX_SOURCE_BYTES = 4 * 1024**4
MAX_SYMBOL_BYTES = 256 * 1024**2
MAX_RECORD_BYTES = 4096
MAX_UPLOAD_CHUNK_BYTES = 64 * 1024**2
UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
HEX = re.compile(r"[0-9a-f]{64}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
SYMBOL_SUFFIXES = (".json", ".json.xz", ".json.gz", ".json.bz2")
PUBLIC_FIELDS = ("id", "name", "size", "sha256", "os")


class UploadOffsetConflict(ValueError):
    def __init__(self, expected_offset: int):
        super().__init__(f"Resume the memory upload at byte {expected_offset}.")
        self.expected_offset = expected_offset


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
def _staged_file(directory: int):
    name = f"{uuid.uuid4().hex}.partial"
    descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            yield name, stream
    finally:
        os.unlink(name, dir_fd=directory)


def _publish_file(staging: int, name: str, final: int, filename: str) -> bool:
    """Make a complete file visible without replacing a concurrent publication."""
    try:
        os.link(name, filename, src_dir_fd=staging, dst_dir_fd=final, follow_symlinks=False)
    except FileExistsError:
        return False
    os.fsync(final)
    return True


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


def _ensure_space(directory: int, size: int) -> None:
    space = os.fstatvfs(directory)
    if size > space.f_bavail * space.f_frsize:
        raise ValueError("The memory destination lacks space for this file.")


def _read_record(path: Path) -> dict:
    with _open_file(path) as stream:
        data = stream.read(MAX_RECORD_BYTES + 1)
    if len(data) > MAX_RECORD_BYTES:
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


def _record_id(
    kind: str, name: str, os_family: str, digest: str, destination: str, archive: dict | None = None
) -> str:
    fields = [kind, name, os_family, digest, destination]
    if archive is not None:
        fields.append(archive)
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
    def _public(record: dict) -> dict:
        public = {key: record[key] for key in PUBLIC_FIELDS}
        if "archive" in record:
            public["archive"] = record["archive"]
        return public

    def _read_receipt(self, base: Path, kind: str, identifier: str) -> dict:
        record = _read_record(self._receipts(base, kind) / (identifier + ".json"))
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
        if (
            not isinstance(destination, str)
            or (destination and (kind == "symbols" or not LABEL.fullmatch(destination)))
            or (archive is not None and kind != "sources")
            or _record_id(kind, name, os_family, digest, destination, archive) != identifier
        ):
            raise ValueError("Invalid memory source receipt identity.")
        return record

    def _find(self, kind: str, identifier: str) -> tuple[Path, dict]:
        _validate_hash(identifier)
        for base in self._roots():
            try:
                return base, self._read_receipt(base, kind, identifier)
            except FileNotFoundError:
                continue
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
                identifier = name.removesuffix(".json")
                if (
                    name.endswith(".json")
                    and HEX.fullmatch(identifier)
                    and identifier not in records
                ):
                    records[identifier] = self._public(self._read_receipt(base, kind, identifier))
        return list(records.values())

    def _record_path(self, base: Path, kind: str, record: dict) -> Path:
        destination = record["destination"]
        name = _payload_name(kind, record)
        local = self._payloads(base, kind) / name
        if not destination or local.exists() or local.is_symlink():
            return local
        if base == self.case_folder:
            return self._payloads(self._destination(destination), kind) / name
        return base / "evidence" / ".destinations" / destination / "memory" / name

    @staticmethod
    def _verify_open_file(stream, record: dict, verify: bool = True) -> tuple:
        before = _fingerprint(stream)
        if (
            before[2] == record["size"]
            and (
                not verify or hashlib.file_digest(stream, "sha256").hexdigest() == record["sha256"]
            )
            and _fingerprint(stream) == before
        ):
            return before
        raise ValueError("The memory file changed after it was acquired.")

    def _verify(self, path: Path, record: dict, verify: bool = True) -> None:
        with _open_file(path) as stream:
            self._verify_open_file(stream, record, verify)

    def _write_receipt(self, kind: str, record: dict) -> None:
        with (
            _directory(self._staging(self.case_folder), create=True) as staging,
            _staged_file(staging) as (filename, stream),
            _directory(self._receipts(self.case_folder, kind), create=True) as final,
        ):
            stream.write(json.dumps(record, ensure_ascii=True).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
            if not _publish_file(staging, filename, final, record["id"] + ".json"):
                existing = self._read_receipt(self.case_folder, kind, record["id"])
                if existing != record:
                    raise ValueError(
                        "The memory source receipt conflicts with its existing identity."
                    )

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
        self._write_receipt(kind, record)
        return self._public(record)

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
    ) -> dict:
        if archive is not None:
            archive = _archive_provenance(archive)
        _validate_name(name, os_family)
        if kind == "symbols":
            _symbol_suffix(name)
        limit = MAX_SYMBOL_BYTES if kind == "symbols" else MAX_SOURCE_BYTES
        _validate_size(expected_size, limit)
        if expected_sha256 is not None:
            _validate_hash(expected_sha256)
        area = self._destination(destination)
        size = 0
        digest = hashlib.sha256()
        with (
            _directory(self._staging(area), create=True) as staging,
            _staged_file(staging) as (filename, stream),
        ):
            if expected_size:
                _ensure_space(staging, expected_size)
            for block in chunks:
                size += len(block)
                if size > limit or (expected_size is not None and size > expected_size):
                    raise ValueError("The memory file exceeds its declared size or storage limit.")
                digest.update(block)
                stream.write(block)
            sha256 = digest.hexdigest()
            _validate_size(size, limit)
            if expected_size is not None and size != expected_size:
                raise ValueError("The memory transfer did not match its declared size.")
            if expected_sha256 is not None and sha256 != expected_sha256:
                raise ValueError("The memory file did not match its declared SHA-256.")
            stream.flush()
            os.fchmod(stream.fileno(), 0o400)
            os.fsync(stream.fileno())
            record = {
                "version": 1,
                "id": _record_id(kind, name, os_family, sha256, destination, archive),
                "name": name,
                "size": size,
                "sha256": sha256,
                "os": os_family,
                "destination": destination,
            }
            if archive is not None:
                record["archive"] = archive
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
    ) -> dict:
        return self._add(
            "sources",
            name,
            os_family,
            chunks,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
            destination=destination,
            archive=archive,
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
    ) -> dict:
        return self._add(
            "symbols",
            name,
            os_family,
            chunks,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
        )

    def list_sources(self) -> list[dict]:
        return self._list("sources")

    def list_symbols(self) -> list[dict]:
        return self._list("symbols")

    def get_source(self, identifier: str) -> dict:
        return self._public(self._find("sources", identifier)[1])

    def get_symbols(self, identifier: str) -> dict:
        return self._public(self._find("symbols", identifier)[1])

    @contextmanager
    def open_source(self, identifier: str, *, verify: bool = True):
        """Use a single verified file handle for archive inspection and member extraction."""
        base, record = self._find("sources", identifier)
        with _open_file(self._record_path(base, "sources", record)) as stream:
            fingerprint = self._verify_open_file(stream, record, verify)
            stream.seek(0)
            yield stream, fingerprint

    def source_path(self, identifier: str, *, verify: bool = True) -> Path:
        base, record = self._find("sources", identifier)
        path = self._record_path(base, "sources", record)
        self._verify(path, record, verify)
        return path

    def symbol_path(self, identifier: str, *, verify: bool = True) -> Path:
        base, record = self._find("symbols", identifier)
        path = self._record_path(base, "symbols", record)
        self._verify(path, record, verify)
        return path

    def _uploads(self) -> Path:
        return self._staging(self.case_folder) / "sessions"

    @contextmanager
    def _locked_upload(self, upload_id: str):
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
                fcntl.flock(stream, fcntl.LOCK_EX)
                record = _read_record(self._uploads() / (upload_id + ".json"))
                if (
                    record.get("version") != 1
                    or record.get("id") != upload_id
                    or type(record.get("size")) is not int
                    or type(record.get("offset")) is not int
                    or not 0 <= record["offset"] <= record["size"]
                ):
                    raise ValueError("Invalid memory upload receipt.")
                yield directory, record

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
        with self._locked_upload(upload_id) as (_, upload):
            return self._public_upload(upload)

    def write_upload(self, upload_id: str, offset: int, chunks: Iterable[bytes]) -> dict:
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
            if "source" in upload:
                return upload["source"]
            if upload["offset"] != upload["size"]:
                raise ValueError("The memory upload is incomplete.")
            area = self._destination(upload["destination"])
            filename = upload_id + ".upload"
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
            with _directory(self._staging(area)) as staging:
                source = self._publish("sources", area, record, staging, filename)
                upload["source"] = source
                self._save_upload(directory, upload)
                os.unlink(filename, dir_fd=staging)
                os.fsync(staging)
            return source

    def abort_upload(self, upload_id: str) -> None:
        with self._locked_upload(upload_id) as (directory, upload):
            if "source" in upload:
                raise ValueError("This memory upload has already been published as a source.")
            area = self._destination(upload["destination"])
            with _directory(self._staging(area)) as staging:
                os.unlink(upload_id + ".upload", dir_fd=staging)
                os.fsync(staging)
            os.unlink(upload_id + ".json", dir_fd=directory)
            os.fsync(directory)
