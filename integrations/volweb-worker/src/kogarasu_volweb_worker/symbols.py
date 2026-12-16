"""Offline recovery of kernel symbol identifiers through pinned Volatility scanners."""

import base64
import logging
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

MAX_HINTS = 16
PDB_NAMES = ("ntkrnlmp.pdb", "ntkrnlpa.pdb", "ntkrpamp.pdb", "ntoskrnl.pdb")
GUID_PATTERN = re.compile(r"[0-9A-Fa-f]{32}")


@contextmanager
def report_netstat_symbol_errors(plugin_id):
    logger_name = "volatility3.plugins.windows.netstat"
    if plugin_id != f"{logger_name}.NetStat":
        yield
        return

    class MissingSymbolsHandler(logging.Handler):
        def emit(self, record):
            # The pinned NetStat generator logs this error and can return no rows.
            if (
                record.getMessage()
                == "Unable to locate symbols for the memory image's tcpip module"
            ):
                raise ValueError(
                    "NetStat requires a readable tcpip.sys module and its matching tcpip.pdb ISF. "
                    "Import that Windows ISF alongside the kernel symbols, or run NetScan."
                )

    logger = logging.getLogger(logger_name)
    handler = MissingSymbolsHandler(level=logging.ERROR)
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        handler.close()


def prefer_symbol_in_automagics(context, automagics, reference, request, progress):
    from volatility3.framework import constants
    from volatility3.framework.automagic.symbol_cache import SymbolCacheMagic

    cache_magic = next((magic for magic in automagics if isinstance(magic, SymbolCacheMagic)), None)
    if cache_magic is None:
        raise ValueError("The pinned Volatility runtime has no symbol cache automagic")
    cache_magic(context, "plugins", reference, progress)

    # Native Windows and Linux lookups keep the last matching entry. Initial
    # indexing uses a set of locations, so path order cannot select a duplicate.
    # Use the pinned cache schema in this worker's private writable cache only.
    cache = Path(constants.CACHE_PATH) / constants.IDENTIFIERS_FILENAME
    location = request.preferred_symbol.as_uri()
    operating_system = request.operating_system
    with closing(sqlite3.connect(cache.as_uri() + "?mode=rw", uri=True)) as database, database:
        if database.execute("SELECT schema_version FROM database_info").fetchone() != (1,):
            raise ValueError("Unsupported Volatility symbol cache schema for preferred_symbol")
        row = database.execute(
            "SELECT identifier FROM cache WHERE location = ? AND operating_system = ? AND local = 1",
            (location, operating_system),
        ).fetchone()
        if not row or not row[0]:
            raise ValueError("preferred_symbol has no usable identifier for the selected OS")
        database.execute(
            "DELETE FROM cache WHERE identifier = ? AND operating_system = ? AND location != ?",
            (row[0], operating_system, location),
        )
    return [magic for magic in automagics if not isinstance(magic, SymbolCacheMagic)]


def pdb_hint(value):
    if not isinstance(value, dict) or value.get("kind") != "windows-pdb":
        raise ValueError("A Windows PDB hint is required")
    database, guid, age = value.get("database"), value.get("guid"), value.get("age")
    if database not in PDB_NAMES:
        raise ValueError("Unknown Windows kernel PDB database")
    if not isinstance(guid, str) or not GUID_PATTERN.fullmatch(guid):
        raise ValueError("Windows PDB GUID must contain 32 hexadecimal characters")
    if type(age) is not int or not 1 <= age < 2**32:
        raise ValueError("Windows PDB age must be a positive unsigned 32-bit integer")
    return {"kind": "windows-pdb", "database": database, "guid": guid.upper(), "age": age}


def physical_probe_layer(context, source, os_name):
    from volatility3.framework.automagic.stacker import LayerStacker
    from volatility3.framework.layers import avml, crash, elf, lime, physical, qemu, vmware, xen

    context.config["probe.location"] = source.as_uri()
    layer = physical.FileLayer(context, "probe", "capture")
    context.layers.add_layer(layer)
    formats = [qemu.QemuStacker, vmware.VmwareStacker]
    if os_name == "linux":
        formats.extend(
            [avml.AVMLStacker, lime.LimeStacker, elf.Elf64Stacker, xen.XenCoreDumpStacker]
        )
    else:
        formats.append(crash.WindowsCrashDumpStacker)
    names = LayerStacker.stack_layer(
        context, layer.name, sorted(formats, key=lambda x: x.stack_order)
    )
    return context.layers[names[0]], layer


def linux_candidates(context, layer, sections):
    from volatility3.framework import exceptions
    from volatility3.framework.layers.scanners import RegExScanner

    end = sections[0][0] + sections[0][1]
    scanner = RegExScanner(rb"Linux version [0-9]+\.[0-9]+\.[0-9]+")
    for offset in layer.scan(context, scanner, sections=sections):
        try:
            candidate = layer.read(offset, min(4096, end - offset))
        except exceptions.InvalidAddressException:
            continue
        banner, terminator, _ = candidate.partition(b"\0")
        if (
            not terminator
            or not banner
            or any(byte < 32 and byte not in b"\t\n\r" for byte in banner)
        ):
            continue
        if banner.startswith(b"Linux version "):
            yield {
                "kind": "linux-banner",
                "banner": banner.decode("utf-8", errors="replace").strip(),
                "banner_b64": base64.b64encode(banner + terminator).decode("ascii"),
            }


def windows_candidates(context, layer, sections):
    from volatility3.framework.symbols.windows.pdbutil import PdbSignatureScanner

    scanner = PdbSignatureScanner([name.encode("ascii") for name in PDB_NAMES])
    for guid, age, database, _ in layer.scan(context, scanner, sections=sections):
        if age:
            yield pdb_hint(
                {
                    "kind": "windows-pdb",
                    "database": database.decode("ascii"),
                    "guid": guid,
                    "age": age,
                }
            )


def probe_symbols(source, os_name, max_scan_bytes):
    from volatility3.framework import contexts

    context = contexts.Context()
    layer, physical_layer = physical_probe_layer(context, source, os_name)
    try:
        start = layer.minimum_address
        capture_span = max(0, layer.maximum_address - start + 1)
        size = min(max_scan_bytes, capture_span)
        complete = size == capture_span
        hints = []
        seen = set()
        if size:
            candidates = linux_candidates if os_name == "linux" else windows_candidates
            for hint in candidates(context, layer, [(start, size)]):
                identity = tuple(hint.values())
                if identity in seen:
                    continue
                if len(hints) == MAX_HINTS:
                    complete = False
                    break
                seen.add(identity)
                hints.append(hint)
    finally:
        physical_layer.destroy()
    if not hints:
        status = "not_found"
        diagnostic = "No matching kernel symbol marker was observed in the scanned memory."
    elif len(hints) == 1:
        status = "identified"
        diagnostic = "One kernel symbol candidate was observed. Analysis must verify the ISF."
    else:
        status = "ambiguous"
        diagnostic = "Several distinct kernel symbol candidates were observed."
    if not complete:
        diagnostic += " The probe reached its scan or candidate limit."
    return {
        "version": 1,
        "os": os_name,
        "status": status,
        "hints": hints,
        "diagnostic": diagnostic,
        "scan_complete": complete,
    }


def verify_pdb_identity(data, expected):
    info = data.get("metadata", {}).get("windows", {}).get("pdb", {})
    age = info.get("age")
    if (
        info.get("GUID") != expected["guid"]
        or not isinstance(age, int)
        or isinstance(age, bool)
        or age != expected["age"]
        or info.get("database") != expected["database"]
    ):
        raise ValueError("PDB GUID, age or database does not match the capture hint")


def convert_pdb(source, expected, output):
    from volatility3.framework import contexts, exceptions
    from volatility3.framework.symbols.windows.pdbconv import PdbReader

    from .render import sha256_file, write_manifest

    if not 0 < source.stat().st_size <= 512 * 1024**2:
        raise ValueError("PDB file size must be between 1 byte and 512 MiB")
    try:
        reader = PdbReader(contexts.Context(), source.as_uri(), database_name=expected["database"])
        data = reader.get_json()
    except (exceptions.VolatilityException, TypeError, ValueError) as exc:
        detail = str(exc)[:200] or type(exc).__name__
        raise ValueError(f"Unable to convert local PDB: {detail}") from exc
    verify_pdb_identity(data, expected)
    path = output / "symbols.json"
    write_manifest(path, data)
    return {
        "version": 1,
        "file": path.name,
        "sha256": sha256_file(path),
        "size": path.stat().st_size,
        "hint": expected,
    }
