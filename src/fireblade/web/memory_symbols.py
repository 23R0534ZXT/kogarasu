"""Resolve exact kernel symbols through approved providers outside the worker."""

from __future__ import annotations

import base64
import binascii
import gzip
import io
import json
import lzma
import re
import time
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from fireblade.core.external_archives import ExternalArchive
from fireblade.web import offline

LINUX_REPO = "Abyss-W4tcher/volatility3-symbols"
LINUX_COMMIT = "2b52778571c2adde5b53fcfcd8af1cbeb2a29f17"
LINUX_BASE = f"https://raw.githubusercontent.com/{LINUX_REPO}/{LINUX_COMMIT}/"
LINUX_INDEX = LINUX_BASE + "banners/banners_plain.json"
WINDOWS_BASE = "https://msdl.microsoft.com/download/symbols/"
LINUX_HOSTS = frozenset(
    {
        "github.com",
        "raw.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
    }
)
WINDOWS_HOSTS = frozenset({"msdl.microsoft.com", "download.microsoft.com"})
KERNEL_PDBS = frozenset({"ntkrnlmp.pdb", "ntoskrnl.pdb", "ntkrnlpa.pdb", "ntkrpamp.pdb"})
MAX_INDEX = 16 * 1024**2
MAX_LINUX_PROBE_HINTS = 16
MAX_LINUX_PROBE_BANNER = 4096
MAX_ISF_WIRE = 48 * 1024**2
MAX_ISF_JSON = 200 * 1024**2
MAX_PDB = 96 * 1024**2
CHUNK = 256 * 1024
PDB_MAGIC = b"Microsoft C/C++ MSF 7.00"


class SymbolLookupError(ValueError):
    """The provider could not supply a verified matching symbol table."""


class SymbolFileMissing(SymbolLookupError):
    """The provider responded that this exact filename is absent."""


def _approved(url, hosts):
    try:
        split = urlsplit(url)
        valid = (
            split.scheme == "https"
            and (
                split.hostname in hosts
                or (
                    hosts == WINDOWS_HOSTS
                    and re.fullmatch(
                        r"vsblobprod[a-z0-9]+\.blob\.core\.windows\.net", split.hostname or ""
                    )
                )
            )
            and split.port in (None, 443)
            and split.username is None
            and split.password is None
            and not split.fragment
        )
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise SymbolLookupError(
            "The kernel symbol provider returned an unapproved HTTPS destination."
        )
    return split


def _banner_bytes(hint):
    token = hint.get("banner_b64")
    if not isinstance(token, str) or not 1 <= len(token) <= 8192:
        raise SymbolLookupError("The image has no usable exact Linux kernel banner.")
    try:
        banner = base64.b64decode(token, validate=True)
        banner.decode("utf-8")
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise SymbolLookupError("The image has no usable exact Linux kernel banner.") from exc
    if not banner.startswith(b"Linux version ") or b"\x00" in banner.rstrip(b"\x00"):
        raise SymbolLookupError("The image has no usable exact Linux kernel banner.")
    return banner


def _exact_index_key(banner):
    # The index omits the terminal NUL and line ending. Keep the rest, including console text.
    line = banner.removesuffix(b"\x00")
    ending = b"\r\n" if line.endswith(b"\r\n") else b"\n"
    return line.removesuffix(ending).decode("utf-8")


def _windows_hint(hint):
    database, guid, age = hint.get("database"), hint.get("guid"), hint.get("age")
    if (
        not isinstance(database, str)
        or database.lower() not in KERNEL_PDBS
        or not isinstance(guid, str)
        or not re.fullmatch(r"[a-fA-F0-9]{32}", guid)
        or type(age) is not int
        or not 1 <= age < 2**32
    ):
        raise SymbolLookupError("The image has no usable Windows kernel PDB identity.")
    return database.lower(), guid.upper(), age


def windows_pdb_hint(probe):
    """Return the sole Windows PDB candidate from a complete probe, if available."""
    hints = probe.get("hints")
    if (
        probe.get("version") != 1
        or probe.get("os") != "windows"
        or probe.get("status") != "identified"
        or probe.get("scan_complete") is not True
        or not isinstance(hints, list)
        or len(hints) != 1
        or not isinstance(hints[0], dict)
        or hints[0].get("kind") != "windows-pdb"
    ):
        return None
    try:
        database, guid, age = _windows_hint(hints[0])
    except SymbolLookupError:
        return None
    return {"kind": "windows-pdb", "database": database, "guid": guid, "age": age}


def _asset_url(candidate):
    if not isinstance(candidate, str) or not 1 <= len(candidate) <= 2048:
        raise SymbolLookupError("Invalid kernel symbol index entry.")
    if "://" in candidate:
        split = _approved(candidate, {"github.com", "raw.githubusercontent.com"})
        if not (
            split.geturl().startswith(f"https://github.com/{LINUX_REPO}/releases/download/")
            or split.geturl().startswith(LINUX_BASE)
        ):
            raise SymbolLookupError("The kernel index points outside its approved repository.")
        url = candidate
        try:
            path = unquote(split.path, errors="strict")
        except UnicodeError as exc:
            raise SymbolLookupError("Invalid kernel symbol file path.") from exc
    else:
        path = candidate
        url = LINUX_BASE + candidate
    if (
        any(part in {"", ".", ".."} for part in path.strip("/").split("/"))
        or not re.fullmatch(r"[A-Za-z0-9._/+@-]+", path)
        or not path.endswith((".json", ".json.xz", ".json.gz"))
    ):
        raise SymbolLookupError("Invalid kernel symbol file path.")
    return url, PurePosixPath(path).name


def _parse_linux_isf(name, payload):
    try:
        if name.endswith(".xz"):
            decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=128 * 1024**2)
            decoded = decoder.decompress(payload, max_length=MAX_ISF_JSON + 1)
            if not decoder.eof or decoder.unused_data:
                raise ValueError("Incomplete or oversized XZ symbol file")
        elif name.endswith(".gz"):
            with gzip.GzipFile(fileobj=io.BytesIO(payload)) as stream:
                decoded = stream.read(MAX_ISF_JSON + 1)
        else:
            decoded = payload
        if len(decoded) > MAX_ISF_JSON:
            raise ValueError("Oversized symbol table")
        document = json.loads(decoded)
        encoded = document["symbols"]["linux_banner"]["constant_data"]
        return base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError, KeyError, OSError, EOFError, lzma.LZMAError) as exc:
        raise SymbolLookupError(
            "The provider returned an invalid Linux kernel symbol file."
        ) from exc


def _validate_windows_isf(path, database, guid, age):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ISF_JSON:
            raise ValueError("Invalid converted PDB")
        metadata = json.loads(path.read_bytes())["metadata"]["windows"]["pdb"]
        if (
            metadata["database"].lower() != database
            or metadata["GUID"].upper() != guid
            or metadata["age"] != age
        ):
            raise ValueError("Mismatched PDB")
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        raise SymbolLookupError(
            "The symbol table did not match the exact Windows kernel PDB."
        ) from exc


def _unpack_windows_pdb(source, destination, check):
    try:
        cabinet = ExternalArchive(source, "Windows kernel symbol", None, check, 1, kind="cab")
        members = cabinet.members()
        if len(members) != 1:
            raise ValueError("The cabinet must contain exactly one PDB.")
        [member] = members
        if (
            not member.regular
            or member.encrypted
            or not 1 <= member.size <= MAX_PDB
            or member.name.casefold() != destination.name.casefold()
        ):
            raise ValueError("Unexpected cabinet member.")
        with cabinet.open(member) as incoming, destination.open("xb") as output:
            while block := incoming.read(CHUNK):
                check()
                output.write(block)
    except (OSError, ValueError) as exc:
        raise SymbolLookupError(
            "The Microsoft symbol cabinet could not be decoded safely."
        ) from exc


class MemorySymbolResolver:
    def __init__(self, client_factory=None):
        self._client = client_factory or (
            lambda: httpx.Client(timeout=httpx.Timeout(30, connect=8), follow_redirects=False)
        )
        self._index = None

    @staticmethod
    def _fetch(client, url, hosts, limit, sink, check):
        deadline = time.monotonic() + 180
        for _ in range(5):
            _approved(url, hosts)
            check()
            try:
                with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise SymbolLookupError(
                                "The kernel symbol provider returned an empty redirect."
                            )
                        url = urljoin(url, location)
                        continue
                    if response.status_code in {404, 410}:
                        raise SymbolFileMissing(
                            "The approved symbol provider does not have this kernel file."
                        )
                    if response.status_code != 200:
                        raise SymbolLookupError(
                            f"The approved symbol provider refused the download (HTTP {response.status_code})."
                        )
                    length = response.headers.get("content-length")
                    if length and (not length.isdecimal() or int(length) > limit):
                        raise SymbolLookupError(
                            "The downloaded kernel symbol file exceeds its limit."
                        )
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise SymbolLookupError(
                            "Unexpected HTTP encoding for a kernel symbol file."
                        )
                    size = 0
                    for block in response.iter_bytes(CHUNK):
                        check()
                        size += len(block)
                        if size > limit or time.monotonic() > deadline:
                            raise SymbolLookupError(
                                "The downloaded kernel symbol file exceeded its budget."
                            )
                        sink.write(block)
                    if not size or (length and size != int(length)):
                        raise SymbolLookupError(
                            "The kernel symbol download ended before its expected size."
                        )
                    return size
            except httpx.HTTPError as exc:
                raise SymbolLookupError(
                    "The approved symbol provider could not be reached."
                ) from exc
        raise SymbolLookupError("Too many redirects from the kernel symbol provider.")

    def _linux_index(self, client, check):
        if self._index is None:
            data = io.BytesIO()
            self._fetch(client, LINUX_INDEX, LINUX_HOSTS, MAX_INDEX, data, check)
            try:
                index = json.loads(data.getvalue())
            except ValueError as exc:
                raise SymbolLookupError(
                    "The approved Linux kernel symbol index is invalid."
                ) from exc
            if not isinstance(index, dict):
                raise SymbolLookupError("The approved Linux kernel symbol index is invalid.")
            self._index = index
        return self._index

    @staticmethod
    def _linux_assets(candidates):
        assets = {}
        if isinstance(candidates, list):
            for candidate in candidates[:4]:
                try:
                    asset = _asset_url(candidate)
                except SymbolLookupError:
                    continue
                assets[asset] = None
        return tuple(assets)

    def _download_linux(self, client, banner, assets, store, check):
        for url, name in assets:
            check()
            try:
                data = io.BytesIO()
                self._fetch(client, url, LINUX_HOSTS, MAX_ISF_WIRE, data, check)
                payload = data.getvalue()
                if _parse_linux_isf(name, payload) != banner:
                    continue
            except SymbolLookupError:
                continue
            return store.add_symbols(name, "linux", (payload,), expected_size=len(payload))
        raise SymbolLookupError("No downloaded Linux symbol table matched the exact memory banner.")

    def _linux(self, client, hint, store, check):
        banner = _banner_bytes(hint)
        candidates = self._linux_index(client, check).get(banner.decode().rstrip("\x00\n\r"))
        if not isinstance(candidates, list):
            raise SymbolLookupError(
                "The approved index has no exact match for this Linux kernel banner."
            )
        return self._download_linux(client, banner, self._linux_assets(candidates), store, check)

    def resolve_ambiguous_linux(self, probe, store, *, check=lambda: None):
        """Resolve one indexed identity from a bounded, complete Linux probe."""
        if offline.enabled():
            raise SymbolLookupError(
                "Automatic downloads are offline. Import the exact kernel symbols locally."
            )
        hints = probe.get("hints")
        if (
            probe.get("version") != 1
            or probe.get("os") != "linux"
            or probe.get("status") != "ambiguous"
            or probe.get("scan_complete") is not True
            or not isinstance(hints, list)
            or not 2 <= len(hints) <= MAX_LINUX_PROBE_HINTS
            or any(
                not isinstance(hint, dict) or hint.get("kind") != "linux-banner" for hint in hints
            )
        ):
            raise SymbolLookupError(
                "Resolving ambiguous Linux symbols requires a complete, bounded probe."
            )
        banners = dict.fromkeys(_banner_bytes(hint) for hint in hints)
        if any(
            len(banner) > MAX_LINUX_PROBE_BANNER
            or not banner.endswith(b"\x00")
            or banner.endswith(b"\x00\x00")
            for banner in banners
        ):
            raise SymbolLookupError("The Linux probe contains an invalid kernel banner candidate.")

        with self._client() as client:
            index = self._linux_index(client, check)
            indexed = [
                (banner, assets)
                for banner in banners
                if (assets := self._linux_assets(index.get(_exact_index_key(banner))))
            ]
            if len(indexed) != 1:
                raise SymbolLookupError(
                    "The approved index does not identify one exact Linux kernel banner from the complete probe."
                )
            [(banner, assets)] = indexed
            return self._download_linux(client, banner, assets, store, check)

    def _windows(self, client, hint, store, scratch, convert, check):
        database, guid, age = _windows_hint(hint)
        if convert is None:
            raise SymbolLookupError("The local Windows PDB converter is unavailable.")
        pdb = scratch / database
        incoming = scratch / "kernel.download"
        url = f"{WINDOWS_BASE}{database}/{guid}{age:X}/{database}"
        try:
            with incoming.open("xb") as stream:
                self._fetch(client, url, WINDOWS_HOSTS, MAX_PDB, stream, check)
        except SymbolFileMissing:
            with incoming.open("wb") as stream:
                self._fetch(client, url[:-1] + "_", WINDOWS_HOSTS, MAX_PDB, stream, check)
        with incoming.open("rb") as stream:
            compressed = stream.read(4) == b"MSCF"
        if compressed:
            _unpack_windows_pdb(incoming, pdb, check)
        else:
            incoming.replace(pdb)
        with pdb.open("rb") as stream:
            if not stream.read(32).startswith(PDB_MAGIC):
                raise SymbolLookupError("The approved provider did not return a Windows MSF PDB.")
        path = Path(convert(pdb, hint))
        _validate_windows_isf(path, database, guid, age)
        name = f"{Path(database).stem}-{guid}-{age}.json"
        with path.open("rb") as stream:
            return store.add_symbols(
                name,
                "windows",
                iter(lambda: stream.read(CHUNK), b""),
                expected_size=path.stat().st_size,
            )

    def resolve(self, hints, store, scratch, *, convert_pdb=None, check=lambda: None):
        if offline.enabled():
            raise SymbolLookupError(
                "Automatic downloads are offline. Import the exact kernel symbols locally."
            )
        if not isinstance(hints, list) or len(hints) != 1 or not isinstance(hints[0], dict):
            raise SymbolLookupError(
                "Automatic resolution requires one unambiguous kernel identity."
            )
        hint = hints[0]
        with self._client() as client:
            if hint.get("kind") == "linux-banner":
                return self._linux(client, hint, store, check)
            if hint.get("kind") == "windows-pdb":
                return self._windows(client, hint, store, Path(scratch), convert_pdb, check)
        raise SymbolLookupError("This kernel identity has no approved automatic symbol provider.")
