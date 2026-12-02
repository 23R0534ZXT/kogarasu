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
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            archive.extractall(root)
        matches = list(root.rglob(f"{tool}.dll"))
        if not matches:
            raise SystemExit(f"{tool}: {tool}.dll not found in the published archive")
        source = matches[0].parent
        target = dest / tool
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target)
    # A download that stopped half-way leaves an empty folder, and an empty folder
    # makes the pack look complete to everyone except the tool that fails at run
    # time. The dll is the contract: no dll, no tool.
    dll = target / f"{tool}.dll"
    if not dll.is_file() or dll.stat().st_size < 1024:
        raise SystemExit(f"{tool}: {dll} is missing or empty after extraction")
    return target


def install_hayabusa(dest: Path, entry: dict) -> Path:
    """The Linux detection engine, with its rules, in the layout ToolPack expects."""
    payload = fetch(entry, timeout=600)
    target = dest / "Hayabusa"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            archive.extractall(root)
        binary = next(
            (
                path
                for path in root.iterdir()
                if path.is_file() and path.name.startswith("hayabusa-")
            ),
            None,
        )
        if binary is None:
            raise SystemExit("Hayabusa: the release archive holds no binary")
        shutil.copyfile(binary, target / "hayabusa")
        (target / "hayabusa").chmod(0o755)
        for folder in ("rules", "config"):
            source = root / folder
            if source.is_dir():
                shutil.copytree(source, target / folder)
    return target


def install_chainsaw(dest: Path, entries: dict) -> Path:
    """Ship upstream's Linux executable, native EVTX rules, licence and corresponding source."""
    target = dest / "Chainsaw"
    target.mkdir(parents=True, exist_ok=True)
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
    return target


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
    entries = json.loads(args.manifest.read_text(encoding="utf-8"))["linux_distribution"]

    args.dest.mkdir(parents=True, exist_ok=True)
    for tool in args.tools:
        target = install(tool, args.dest, entries[tool])
        print(f"{tool}: {len(list(target.glob('*')))} file(s) in {target}", flush=True)

    batch = args.dest / "RECmd" / "BatchExamples"
    batch.mkdir(parents=True, exist_ok=True)
    (batch / "Kroll_Batch.reb").write_bytes(fetch(entries["Kroll_Batch.reb"]))
    print(f"RECmd batch: {(batch / 'Kroll_Batch.reb').stat().st_size} bytes", flush=True)

    missing = [tool for tool in args.tools if not (args.dest / tool / f"{tool}.dll").is_file()]
    if missing:
        raise SystemExit("incomplete pack, dll missing for: " + ", ".join(missing))

    if args.hayabusa:
        target = install_hayabusa(args.dest, entries["Hayabusa"])
        print(
            f"Hayabusa: {target} ({len(list((target / 'rules').rglob('*.yml')))} rule file(s))",
            flush=True,
        )

    if args.chainsaw:
        print(f"Chainsaw: {install_chainsaw(args.dest, entries)}", flush=True)

    if args.manifest.is_file():
        shutil.copyfile(args.manifest, args.dest / "manifest.json")
        print(f"manifest: {args.manifest} -> {args.dest / 'manifest.json'}", flush=True)
    else:
        print(
            f"manifest: {args.manifest} not found, the pack will not record its toolchain",
            file=sys.stderr,
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
