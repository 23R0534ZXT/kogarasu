"""Lay out the artifact readers the way ToolPack expects them.

The desktop edition ships a Windows pack (dotnet.exe, <Tool>/<Tool>.dll,
manifest.json). This script builds the same layout from the .NET 10 builds, so
the container runs exactly the same tools with the distribution runtime.

    python scripts/fetch_readers.py --dest /opt/fireblade/tools

Downloads are verified against the release's Linux distribution manifest.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

DEFAULT_TOOLS = (
    "EvtxECmd",
    "AmcacheParser",
    "AppCompatCacheParser",
    "PECmd",
    "MFTECmd",
    "RECmd",
    "LECmd",
    "JLECmd",
    "SrumECmd",
    "WxTCmd",
    "RBCmd",
    "RecentFileCacheParser",
    "SQLECmd",
)


def _publish(staging: Path, destination: Path, names):
    """Promote fully validated files on the same filesystem, retaining the old pack on failure."""
    destination.mkdir(parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix=".reader-backup-", dir=destination))
    moved, installed = [], []
    try:
        for name in names:
            target = destination / name
            if target.exists() or target.is_symlink():
                target.replace(backup / name)
                moved.append(name)
            (staging / name).replace(target)
            installed.append(name)
    except BaseException:
        try:
            for name in reversed(installed):
                (destination / name).replace(staging / name)
            for name in reversed(moved):
                (backup / name).replace(destination / name)
        except OSError as recovery:
            # Do not delete the old install if even the rollback failed.
            raise RuntimeError(
                f"Reader update recovery required; previous files are in {backup}"
            ) from recovery
        shutil.rmtree(backup)
        raise
    shutil.rmtree(backup)


def _transient(error):
    if isinstance(error, urllib.error.HTTPError):
        return error.code in {408, 429, 500, 502, 503, 504}
    if isinstance(error, urllib.error.URLError):
        error = error.reason
    return isinstance(error, (TimeoutError, ConnectionError, http.client.IncompleteRead)) or (
        isinstance(error, socket.gaierror) and error.errno == socket.EAI_AGAIN
    )


def fetch(entry: dict, timeout: int = 120) -> bytes:
    size, digest = entry["bytes"], entry["sha256"]
    if (
        type(size) is not int
        or size < 0
        or not isinstance(digest, str)
        or not re.fullmatch(r"[a-f0-9]{64}", digest)
    ):
        raise ValueError("Invalid reader size or SHA-256 in the release manifest.")
    cache = os.environ.get("KOGARASU_READER_CACHE")
    cached = Path(cache) / digest if cache else None
    if cached is not None:
        try:
            with cached.open("rb") as stream:
                payload = stream.read(size + 1)
            if len(payload) == size and hashlib.sha256(payload).hexdigest() == digest:
                return payload
        except FileNotFoundError:
            pass

    url = entry["url"]
    name = Path(urllib.parse.urlsplit(url).path).name
    request = urllib.request.Request(url, headers={"User-Agent": "kogarasu-readers"})
    attempts = 3
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = response.read(size + 1)
            if len(payload) < size:
                raise http.client.IncompleteRead(payload, size - len(payload))
            break
        except (OSError, http.client.HTTPException) as error:
            if not _transient(error):
                raise
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            if attempt == attempts:
                raise OSError(f"{name}: download failed after {attempts} attempts") from error
            print(
                f"{name}: interrupted transfer, retrying ({attempt + 1}/{attempts})",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(2 ** (attempt - 1))
    if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError(f"Archive differs from the release manifest: {name}")
    if cached is not None:
        cached.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cached.parent) as work:
            staged = Path(work) / "download"
            staged.write_bytes(payload)
            staged.replace(cached)
    return payload


def install(tool: str, dest: Path, entry: dict) -> Path:
    """Extract one verified archive and keep the folder that holds its DLL."""
    payload = fetch(entry)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".reader-stage-", dir=dest) as temporary:
        root = Path(temporary)
        extracted = root / "extracted"
        extracted.mkdir()
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            archive.extractall(extracted)
        matches = list(extracted.rglob(f"{tool}.dll"))
        if not matches:
            raise SystemExit(f"{tool}: {tool}.dll not found in the published archive")
        source = matches[0].parent
        target = root / tool
        shutil.copytree(source, target)
        # Validate the replacement before touching an existing reader.
        dll = target / f"{tool}.dll"
        if not dll.is_file() or dll.stat().st_size < 1024:
            raise SystemExit(f"{tool}: {dll} is missing or empty after extraction")
        _publish(root, dest, [tool])
    return dest / tool


def install_hayabusa(dest: Path, entry: dict) -> Path:
    """The Linux detection engine, with its rules, in the layout ToolPack expects."""
    payload = fetch(entry, timeout=600)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".reader-stage-", dir=dest) as temporary:
        root = Path(temporary)
        extracted = root / "extracted"
        extracted.mkdir()
        target = root / "Hayabusa"
        target.mkdir()
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            archive.extractall(extracted)
        binary = next(
            (
                path
                for path in extracted.iterdir()
                if path.is_file() and path.name.startswith("hayabusa-")
            ),
            None,
        )
        if binary is None:
            raise SystemExit("Hayabusa: the release archive holds no binary")
        shutil.copyfile(binary, target / "hayabusa")
        (target / "hayabusa").chmod(0o755)
        for folder in ("rules", "config"):
            source = extracted / folder
            if source.is_dir():
                shutil.copytree(source, target / folder)
        _publish(root, dest, ["Hayabusa"])
    return dest / "Hayabusa"


def install_chainsaw(dest: Path, entries: dict) -> Path:
    """Ship upstream's Linux executable, native EVTX rules, licence and corresponding source."""
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".reader-stage-", dir=dest) as temporary:
        root = Path(temporary)
        target = root / "Chainsaw"
        target.mkdir()
        with zipfile.ZipFile(io.BytesIO(fetch(entries["Chainsaw"], timeout=600))) as archive:
            files = {
                "chainsaw/chainsaw_x86_64-unknown-linux-gnu": "chainsaw",
                "chainsaw/LICENCE": "LICENCE",
            }
            for path in archive.namelist():
                if path.startswith("chainsaw/rules/evtx/") and path.endswith((".yml", ".yaml")):
                    files[path] = path.removeprefix("chainsaw/")
            for source, name in files.items():
                output = target / name
                if not output.resolve().is_relative_to(target.resolve()):
                    raise ValueError("Invalid archive member")
                output.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(source) as incoming, output.open("wb") as stream:
                    shutil.copyfileobj(incoming, stream)
        (target / "chainsaw").chmod(0o755)
        (target / "source.tar.gz").write_bytes(fetch(entries["Chainsaw source"], timeout=600))
        _publish(root, dest, ["Chainsaw"])
    return dest / "Chainsaw"


def _installed_entry(root, name):
    relative = {
        "Kroll_Batch.reb": "RECmd/BatchExamples/Kroll_Batch.reb",
        "Hayabusa": "Hayabusa/hayabusa",
        "Chainsaw": "Chainsaw/chainsaw",
        "Chainsaw source": "Chainsaw/source.tar.gz",
    }.get(name, f"{name}/{name}.dll")
    return (root / relative).is_file()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=Path("config/forensic-toolchain.json"))
    parser.add_argument("--tools", nargs="*", default=list(DEFAULT_TOOLS))
    parser.add_argument(
        "--hayabusa", action="store_true", help="also fetch the Hayabusa Linux build and its rules"
    )
    parser.add_argument(
        "--chainsaw", action="store_true", help="include Chainsaw and its native EVTX rules"
    )
    args = parser.parse_args(argv)
    manifest_bytes = args.manifest.read_bytes()
    distribution = json.loads(manifest_bytes)
    entries = distribution["linux_distribution"]
    args.dest.mkdir(parents=True, exist_ok=True)
    manifest_path = args.dest / "manifest.json"
    previous = json.loads(manifest_path.read_bytes()) if manifest_path.is_file() else {}
    installed = {
        name: pin
        for name, pin in previous.get("linux_distribution", {}).items()
        if _installed_entry(args.dest, name)
    }
    tools = list(dict.fromkeys(args.tools))
    with tempfile.TemporaryDirectory(prefix=".pack-stage-", dir=args.dest) as temporary:
        staging = Path(temporary)
        names = []
        # Prepare and verify the complete selected update before publishing any
        # of it. Unselected readers retain their previous pins.
        for tool in tools:
            target = install(tool, staging, entries[tool])
            print(f"{tool}: {len(list(target.glob('*')))} staged file(s)", flush=True)
            names.append(tool)
            installed[tool] = entries[tool]

        if "RECmd" not in names:
            if (args.dest / "RECmd").is_dir():
                shutil.copytree(args.dest / "RECmd", staging / "RECmd")
            names.append("RECmd")
        batch = staging / "RECmd" / "BatchExamples"
        batch.mkdir(parents=True, exist_ok=True)
        (batch / "Kroll_Batch.reb").write_bytes(fetch(entries["Kroll_Batch.reb"]))
        installed["Kroll_Batch.reb"] = entries["Kroll_Batch.reb"]
        print(f"RECmd batch: {(batch / 'Kroll_Batch.reb').stat().st_size} bytes", flush=True)

        if args.hayabusa:
            target = install_hayabusa(staging, entries["Hayabusa"])
            names.append("Hayabusa")
            installed["Hayabusa"] = entries["Hayabusa"]
            print(
                f"Hayabusa: {len(list((target / 'rules').rglob('*.yml')))} rule file(s)", flush=True
            )

        if args.chainsaw:
            install_chainsaw(staging, entries)
            names.append("Chainsaw")
            for name in ("Chainsaw", "Chainsaw source"):
                installed[name] = entries[name]

        effective = {**distribution, "linux_distribution": installed}
        if installed != entries and previous:
            # The optional source descriptors must also not claim an updated
            # revision for a reader which was left untouched.
            if "parsers" in effective:
                descriptors = {item["name"]: item for item in previous.get("parsers", [])}
                effective["parsers"] = [
                    descriptors.get(item["name"], item) if item["name"] not in tools else item
                    for item in effective["parsers"]
                ]
            if not args.hayabusa and "hayabusa" in previous:
                effective["hayabusa"] = previous["hayabusa"]
        (staging / "manifest.json").write_bytes(
            manifest_bytes
            if effective == distribution
            else (json.dumps(effective, indent=2) + "\n").encode("utf-8")
        )
        _publish(staging, args.dest, list(dict.fromkeys([*names, "manifest.json"])))
    print(f"manifest: installed readers -> {manifest_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
