"""Fetch and verify the exact upstream sources used by the Host memory worker."""

import argparse
import hashlib
import hmac
import json
import re
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.request import urlopen

_COMMIT = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_MAX_DOWNLOAD = 128 * 1024**2


@dataclass(frozen=True)
class SourceArchive:
    repository: str
    version: str
    commit: str
    sha256: str
    license_path: str

    @property
    def url(self) -> str:
        return f"https://codeload.github.com/{self.repository}/tar.gz/{self.commit}"


@dataclass(frozen=True)
class MemoryToolchain:
    platform: str
    worker_protocol: int
    symbols: str
    requirements_sha256: str
    volweb_stable: SourceArchive
    volweb_main: SourceArchive
    volatility: SourceArchive


def load_memory_toolchain(path: Path) -> MemoryToolchain:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.pop("schema", None) != 1 or data.get("worker_protocol") != 1:
        raise ValueError("Unsupported memory toolchain manifest or worker protocol")
    if not _SHA256.fullmatch(data.get("requirements_sha256", "")):
        raise ValueError("Missing SHA-256 for the memory worker dependency list")
    for key in ("volweb_stable", "volweb_main", "volatility"):
        source = SourceArchive(**data[key])
        license_parts = PurePosixPath(source.license_path)
        if (
            not _REPOSITORY.fullmatch(source.repository)
            or not _COMMIT.fullmatch(source.commit)
            or not _SHA256.fullmatch(source.sha256)
            or not source.version
            or license_parts.is_absolute()
            or not license_parts.parts
            or ".." in license_parts.parts
        ):
            raise ValueError(f"Invalid pinned source in memory toolchain: {key}")
        data[key] = source
    return MemoryToolchain(**data)


def verify_fixture(path: Path, expected_sha256: str) -> None:
    if not _SHA256.fullmatch(expected_sha256):
        raise ValueError("Expected a lowercase SHA-256 digest")
    with path.open("rb") as handle:
        actual = hashlib.file_digest(handle, "sha256").hexdigest()
    if not hmac.compare_digest(actual, expected_sha256):
        raise ValueError(
            f"SHA-256 mismatch for {path.name}: expected {expected_sha256}, got {actual}"
        )


def fetch_archive(source: SourceArchive, destination: Path, *, packed: Path | None = None) -> None:
    """Publish the verified source tree and optionally preserve the matching compressed source."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as stage:
        staging = Path(stage)
        compressed = staging / "source.tar.gz"
        with urlopen(source.url, timeout=60) as response, compressed.open("wb") as handle:
            remaining = _MAX_DOWNLOAD
            while block := response.read(1024 * 1024):
                remaining -= len(block)
                if remaining < 0:
                    raise ValueError(
                        f"Pinned source exceeds the download limit: {source.repository}"
                    )
                handle.write(block)
        verify_fixture(compressed, source.sha256)
        extracted = staging / "extracted"
        with tarfile.open(compressed, "r:gz") as package:
            package.extractall(extracted, filter="data")
        entries = list(extracted.iterdir())
        if len(entries) != 1 or not entries[0].is_dir():
            raise ValueError("Pinned source must have exactly one top-level directory")
        license_file = entries[0] / source.license_path
        if not license_file.is_file() or license_file.is_symlink():
            raise ValueError(f"Missing source license: {source.license_path}")
        entries[0].rename(destination)
        if packed is not None:
            compressed.replace(packed)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--requirements", type=Path)
    args = parser.parse_args(argv)
    toolchain = load_memory_toolchain(args.manifest)
    if args.requirements is not None:
        verify_fixture(args.requirements, toolchain.requirements_sha256)
    source_dir = args.dest / "sources"
    source_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(args.manifest, source_dir / "memory-toolchain.json")
    for key in ("volweb_stable", "volweb_main", "volatility"):
        source = getattr(toolchain, key)
        fetch_archive(source, args.dest / key, packed=source_dir / f"{key}-{source.commit}.tar.gz")
        shutil.copyfile(args.dest / key / source.license_path, source_dir / f"{key}-LICENSE.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
